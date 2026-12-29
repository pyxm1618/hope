from __future__ import annotations

import psycopg

import hashlib
import json
import secrets
import unicodedata
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from .clock import BJ_TZ, Clock, is_unlocked, is_within_write_window, remaining_days_to_unlock
from .ai_capacity import current_setting, lock_capacity
from .config import MAX_GUIDE_ATTEMPTS
from .crypto import FieldCipher
from .pair_state import UNAVAILABLE_PAIRS_SQL
from .pg import PgDatabase

OUTCOME_STATUSES = {"ACHIEVED", "PARTIAL", "IN_PROGRESS", "LET_GO"}
# Each reportable object must be one the reporter actually receives. General
# complaints go through support rather than accepting arbitrary object IDs.
REPORT_TARGETS = {
    "FREE_BLESSING": ("free_blessings", "r.recipient_user_id", "TRUE"),
    "SEALED_NOTE": ("sealed_notes", "r.recipient_user_id", "r.status='BOUND'"),
    "GIFTED_WISH": ("gifted_wishes", "r.recipient_user_id", "TRUE"),
    "SHARED_SENTENCE": ("shared_sentences", "r.target_user_id", "r.status='LOCKED'"),
    "INVITE_CARD": ("seat_invites", "r.claimed_by_user_id", "FALSE"),
    "SHARED_RESPONSE": ("shared_responses", "r.author_user_id", "r.status='LOCKED'"),
}


def _serialize_submission(conn: Any, operation: str, user_id: int) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"hope:submission:{operation}:{user_id}",))



def _acquire_user_privacy_barrier(conn: Any, user_id: int) -> None:
    """
    Fixes C06 & C07:
    Transaction-level advisory lock keyed by user_id.
    Serializes ALL owner-private writes (draft, seal, opening answer, outcome) against
    delete_own_private_content WITHOUT acquiring a row-level FOR UPDATE lock on `users`
    (so it NEVER conflicts with PostgreSQL FK `FOR KEY SHARE` locks on `users`!).
    """
    digest = hashlib.sha256(f"hope:user_privacy_barrier:{int(user_id)}".encode("utf-8")).digest()
    lock_id = int.from_bytes(digest[:8], "big", signed=True)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))


def _draft_aad(seat_id: int, field: str) -> str:
    """Fix I02: distinct per-field AAD prevents cross-field ciphertext swapping."""
    return f"wish_drafts:{seat_id}:{field}"


def _seal_aad(seat_id: int, owner_user_id: int, field: str) -> str:
    return f"sealed_wishes:{seat_id}:{owner_user_id}:{field}"


def _require_experience(conn: Any, experience_id: int) -> dict[str, Any]:
    exp = conn.execute("SELECT e.*,o.product_version FROM experiences e JOIN orders o ON o.id=e.order_id WHERE e.id = %s", (experience_id,)).fetchone()
    if exp is None:
        raise HTTPException(404, "体验不存在")
    return dict(exp)


def _check_write_window(exp: dict[str, Any], now: datetime) -> None:
    if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
        raise HTTPException(403, "填写期已结束，无法继续修改、领取或新增组内互动")


def _gen_ticket_no(now: datetime) -> str:
    return f"HOPE-{now.astimezone(BJ_TZ).year}-{secrets.token_hex(4).upper()}"


def _gen_verify_code() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


# ---------------- 1. Sent Seats Overview ("我送出的愿望") ----------------


def list_sent_seats(
    pg: PgDatabase,
    clock: Clock,
    *,
    buyer_user_id: int,
    experience_id: int,
    cipher: FieldCipher | None = None,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        exp = _require_experience(conn, experience_id)
        if int(exp["buyer_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅购买人可查看送出的名额")

        write_ended = not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"])
        seats = conn.execute(
            """
            SELECT id, seat_index, role, mode, status, holder_user_id, holder_display_name,
                   buyer_private_memo_encrypted, version, claimed_at,
                   (SELECT i.id FROM seat_invites i WHERE i.seat_id=seats.id
                    AND i.status='CLAIMED' AND i.claimed_by_user_id=seats.holder_user_id
                    ORDER BY i.id DESC LIMIT 1) AS claimed_invite_id
                   , EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=seats.experience_id
                             AND n.sender_user_id=%s AND n.recipient_user_id=seats.holder_user_id
                             AND n.status='BOUND') AS sent_own_note
            FROM seats
            WHERE experience_id = %s AND role = 'COMPANION'
            ORDER BY seat_index ASC
            """,
            (buyer_user_id, experience_id),
        ).fetchall()

        items: list[dict[str, Any]] = []
        for s in seats:
            seat_id = int(s["id"])
            used = s["status"] in ("CLAIMED", "GIFT_SEALED")
            usage_label = "已使用" if used else "未使用"

            if exp["product_version"] == 2:
                usage_label = "已领取" if used else "已过期" if write_ended else "待领取" if s["status"] == "INVITED" else "可邀请"
            active_invite = conn.execute(
                """
                SELECT id, token, recipient_label, sender_display_name, status, created_at,
                       EXISTS (SELECT 1 FROM sealed_notes n WHERE n.attached_invite_id=seat_invites.id
                               AND n.status='PENDING_CLAIM') AS note_attached
                FROM seat_invites
                WHERE seat_id = %s AND status = 'ACTIVE'
                ORDER BY id DESC LIMIT 1
                """,
                (seat_id,),
            ).fetchone()

            gift = conn.execute(
                """
                SELECT id, recipient_label, recipient_user_id, active_card_token,
                       active_card_expires_at, sealed_at, bound_at, body_encrypted = '' AS withdrawn
                FROM gifted_wishes
                WHERE seat_id = %s
                """,
                (seat_id,),
            ).fetchone()

            if gift is not None and gift["withdrawn"]:
                usage_label = "礼物内容已删除"

            pending_claims: list[dict[str, Any]] = []
            if gift is not None and not gift["withdrawn"] and gift["recipient_user_id"] is None:
                claim_rows = conn.execute(
                    """
                    SELECT id, applicant_display_name, status, expires_at, created_at
                    FROM gift_claim_requests
                    WHERE gifted_wish_id = %s AND status = 'PENDING' AND expires_at > %s
                      AND card_token = %s
                    ORDER BY created_at DESC
                    """,
                    (gift["id"], now, gift["active_card_token"] or ""),
                ).fetchall()
                pending_claims = [
                    {
                        "claim_request_id": int(c["id"]),
                        "applicant_display_name": c["applicant_display_name"] or "收礼人",
                        "expires_at": c["expires_at"].isoformat(),
                    }
                    for c in claim_rows
                ]

            display_label = (
                s["holder_display_name"]
                or (active_invite["recipient_label"] if active_invite else "")
                or (gift["recipient_label"] if gift else "")
                or (f"朋友 {s['seat_index'] - 1}" if exp["product_version"] == 2 else f"同伴 {s['seat_index']}")
            )

            memo_plain = (
                cipher.decrypt_text(s["buyer_private_memo_encrypted"], aad=f"seats:{seat_id}:{buyer_user_id}:memo")
                if (cipher is not None and s["buyer_private_memo_encrypted"])
                else ""
            )

            # Buyer NEVER sees companion's writing progress, seal status, or phone!
            items.append(
                {
                    "seat_id": seat_id,
                    **({"seat_version": s["version"],
                        "invite_id": active_invite["id"] if active_invite else s["claimed_invite_id"],
                        "available": s["status"] == "AVAILABLE" and not write_ended}
                       if exp["product_version"] == 2 else {}),
                    "seat_index": int(s["seat_index"]),
                    "display_label": display_label,
                    "buyer_private_memo": memo_plain,
                    "mode": s["mode"],
                    "usage_status": usage_label,
                    "is_used": used,
                    "write_window_ended": write_ended,
                    "unlock_date": exp["unlock_date"].isoformat(),
                    # Only the buyer's own delivery metadata; no note bodies, writing progress or contact data.
                    "invite_has_note": bool(active_invite and active_invite["note_attached"]),
                    "sent_own_note": exp["product_version"] == 1 and bool(s["sent_own_note"]),
                    "active_invite_token": active_invite["token"] if (active_invite and not write_ended) else None,
                    "gift": (
                        {
                            "gift_id": int(gift["id"]),
                            "is_bound": gift["recipient_user_id"] is not None,
                            "active_card_token": gift["active_card_token"],
                            "active_card_expires_at": (
                                gift["active_card_expires_at"].isoformat() if gift["active_card_expires_at"] else None
                            ),
                            "pending_claims": pending_claims,
                        }
                        if gift is not None and not gift["withdrawn"]
                        else None
                    ),
                }
            )

        return {
            "experience_id": experience_id,
            "experience_no": exp["experience_no"],
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "write_window_ended": write_ended,
            "seats": items,
            "product_version": exp["product_version"],
            "available_count": sum(s["status"] == "AVAILABLE" and not write_ended for s in seats),
        }


# ---------------- 2. Self-Write Invites ("请你写") ----------------


def create_self_write_invite(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    buyer_user_id: int,
    seat_id: int,
    sender_display_name: str,
    recipient_label: str = "",
    buyer_private_memo: str = "",
    attached_note_body: str = "",
    expected_seat_version: int | None = None,
    draft_revision: int | None = None,
    confirmed_explicitly: bool = False,
) -> dict[str, Any]:
    sender_display_name = sender_display_name.strip()[:40]
    recipient_label = recipient_label.strip()[:40]
    buyer_private_memo = buyer_private_memo.strip()[:80]
    attached_note_body = attached_note_body.strip()[:1000]

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, buyer_user_id)
        # Lock order: seats -> seat_invites
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        exp = _require_experience(conn, int(seat["experience_id"]))
        if int(exp["buyer_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅购买人可发出席位邀请")
        now = clock.now_utc()
        if exp["product_version"] == 2:
            if not confirmed_explicitly or not (1 <= len(sender_display_name) <= 12 and 1 <= len(recipient_label) <= 12):
                raise HTTPException(400, "请核对称呼和署名（各 1–12 字）并确认制卡")
            if not 1 <= len(attached_note_body) <= 120 or len(buyer_private_memo) > 32:
                raise HTTPException(400, "祝愿须为 1–120 字，私人备注最多 32 字")
            if (draft_revision is not None or seat["invitation_draft_encrypted"]) and draft_revision != seat["invitation_draft_revision"]:
                raise HTTPException(409, "邀请草稿已变更，请重新核对")
            if seat["status"] != "AVAILABLE" or expected_seat_version != seat["version"]:
                raise HTTPException(409, "名额已变更，请查看原卡或重新选择空位")
        sender_display_name = sender_display_name or "朋友"
        if seat["role"] != "COMPANION":
            raise HTTPException(400, "购买人本人席位不可送出")
        _check_write_window(exp, now)

        if seat["status"] == "CLAIMED":
            raise HTTPException(409, "该名额已被对方领取，无法撤回或换人")
        if seat["status"] == "GIFT_SEALED":
            raise HTTPException(409, "该名额已封存为代写礼物，无法改为自填邀请")

        old_invites = conn.execute(
            "SELECT id FROM seat_invites WHERE seat_id = %s AND status = 'ACTIVE' FOR UPDATE",
            (seat_id,),
        ).fetchall()
        for old in old_invites:
            conn.execute(
                "UPDATE seat_invites SET status = 'REVOKED', revoked_at = %s, updated_at = %s WHERE id = %s",
                (now, now, old["id"]),
            )
            conn.execute(
                """
                UPDATE sealed_notes
                SET status = 'UNDELIVERED_VOID', void_reason = 'INVITE_REPLACED',
                    body_encrypted = '', updated_at = %s
                WHERE attached_invite_id = %s AND status = 'PENDING_CLAIM'
                """,
                (now, old["id"]),
            )

        new_version = int(seat["version"]) + 1
        memo_enc = cipher.encrypt_text(buyer_private_memo, aad=f"seats:{seat_id}:{buyer_user_id}:memo") if buyer_private_memo else ""
        conn.execute(
            """
            UPDATE seats
            SET mode = 'SELF_WRITE', status = 'INVITED', invitation_draft_encrypted='',
                buyer_private_memo_encrypted = %s, version = %s, updated_at = %s
            WHERE id = %s
            """,
            (memo_enc, new_version, now, seat_id),
        )

        token = "inv_" + secrets.token_urlsafe(20)
        inv = conn.execute(
            """
            INSERT INTO seat_invites (
                seat_id, experience_id, seat_version, token,
                sender_user_id, sender_display_name, recipient_label,
                status, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'ACTIVE', %s, %s)
            RETURNING id, token
            """,
            (seat_id, exp["id"], new_version, token, buyer_user_id, sender_display_name, recipient_label, now, now),
        ).fetchone()
        assert inv is not None

        has_note = False
        if attached_note_body:
            enc_body = cipher.encrypt_text(attached_note_body, aad=f"sealed_notes:inv:{inv['id']}:body")
            conn.execute(
                """
                INSERT INTO sealed_notes (
                    experience_id, sender_user_id, sender_display_name,
                    attached_invite_id, body_encrypted, status, confirmed_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, 'PENDING_CLAIM', %s, %s, %s)
                """,
                (exp["id"], buyer_user_id, sender_display_name, inv["id"], enc_body, now, now, now),
            )
            has_note = True

        return {
            "invite_id": int(inv["id"]),
            "token": inv["token"],
            "seat_id": seat_id,
            "seat_version": new_version,
            "has_attached_note": has_note,
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "notice": "请仅私发给要邀请的人。第一位符合条件且确认领取的人将成为收件人。",
        }


def revoke_self_write_invite(
    pg: PgDatabase,
    clock: Clock,
    *,
    buyer_user_id: int,
    seat_id: int,
    expected_seat_version: int | None = None,
) -> dict[str, Any]:
    with pg.transaction("api") as conn:
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        exp = _require_experience(conn, int(seat["experience_id"]))
        if int(exp["buyer_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅购买人可撤回邀请")
        now = clock.now_utc()
        if exp["product_version"] == 2:
            raise HTTPException(409, "邀请发出后不能撤回或换人")
        _check_write_window(exp, now)

        if seat["status"] == "CLAIMED":
            raise HTTPException(409, "对方已领取，不能撤回或换人")
        if seat["status"] != "INVITED":
            raise HTTPException(400, "该席位当前没有进行中的邀请")

        old_invites = conn.execute(
            "SELECT id FROM seat_invites WHERE seat_id = %s AND status = 'ACTIVE' FOR UPDATE",
            (seat_id,),
        ).fetchall()
        for old in old_invites:
            conn.execute(
                "UPDATE seat_invites SET status = 'REVOKED', revoked_at = %s, updated_at = %s WHERE id = %s",
                (now, now, old["id"]),
            )
            conn.execute(
                """
                UPDATE sealed_notes
                SET status = 'UNDELIVERED_VOID', void_reason = 'INVITE_REVOKED',
                    body_encrypted = '', updated_at = %s
                WHERE attached_invite_id = %s AND status = 'PENDING_CLAIM'
                """,
                (now, old["id"]),
            )

        conn.execute(
            """
            UPDATE seats
            SET mode = 'UNASSIGNED', status = 'AVAILABLE', version = version + 1, updated_at = %s
            WHERE id = %s
            """,
            (now, seat_id),
        )
        return {"seat_id": seat_id, "status": "AVAILABLE", "old_note_voided": True}


def preview_self_write_invite(
    pg: PgDatabase,
    clock: Clock,
    *,
    token: str,
    viewer_user_id: int,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        inv = conn.execute("SELECT * FROM seat_invites WHERE token = %s", (token.strip(),)).fetchone()
        if inv is None:
            return {"status": "INVALID", "reason": "邀请卡不存在或链接无效（不会产生任何费用）"}
        exp = _require_experience(conn, int(inv["experience_id"]))
        has_note = (
            conn.execute(
                "SELECT 1 FROM sealed_notes WHERE attached_invite_id = %s AND status IN ('PENDING_CLAIM', 'BOUND')",
                (inv["id"],),
            ).fetchone()
            is not None
        )
        base = {
            "product_version": exp["product_version"],
            "invite_id": inv["id"],
            "sender_display_name": inv["sender_display_name"],
            "recipient_label": inv["recipient_label"],
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "already_paid_notice": "这份我已经付好了，领取无须付款",
            "has_attached_note": has_note,
        }
        safe = base if inv["sender_user_id"] == viewer_user_id else {}
        if inv["status"] == "CLAIMED":
            if inv["claimed_by_user_id"] == viewer_user_id:
                if exp["product_version"]==2 and _deleted_pair_note(conn,inv["seat_id"],viewer_user_id):
                    return {"product_version":2,"status":"PAIR_UNAVAILABLE","experience_id":exp["id"],"seat_id":inv["seat_id"],"reason":JOINT_WISH_UNAVAILABLE}
                return {**base, "status": "ALREADY_MINE", "seat_id": int(inv["seat_id"]), "experience_id": int(exp["id"])}
            return {**safe, "status": "ALREADY_CLAIMED", "reason": "这份邀请已被领取（不会扣费）"}
        if inv["status"] == "REVOKED":
            return {**safe, "status": "REVOKED", "reason": "发送人已撤回或更换此邀请（不会扣费）"}
        if inv["status"] == "EXPIRED" or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            return {**safe, "status": "EXPIRED", "reason": "已超过填写期，该邀请已失效（不会扣费）"}
        if exp["product_version"]==2 and not has_note:
            return {"product_version":2,"status":"REVOKED","reason":"这张邀请已不可领取，请联系赠礼人。"}
        if int(inv["sender_user_id"]) == int(viewer_user_id):
            return {**base, "status": "SELF_SENDER", "reason": "这是你自己发出的邀请卡，请转发给朋友领取"}
        return {**base, "status": "CLAIMABLE"}


def confirm_claim_invite(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    token: str,
    claimer_user_id: int,
    claimer_display_name: str = "",
) -> dict[str, Any]:
    """Global lock order: seats -> seat_invites (matches cleanup_expired_experience!)."""
    claimer_display_name = claimer_display_name.strip()[:40]

    with pg.transaction("api") as conn:
        inv_meta = conn.execute(
            "SELECT id, seat_id, experience_id FROM seat_invites WHERE token = %s",
            (token.strip(),),
        ).fetchone()
        if inv_meta is None:
            raise HTTPException(404, "邀请卡不存在或已失效（未扣费）")

        _serialize_submission(conn, f"experience_seat:{inv_meta['experience_id']}", claimer_user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (inv_meta["seat_id"],)).fetchone()
        inv = conn.execute("SELECT * FROM seat_invites WHERE id = %s FOR UPDATE", (inv_meta["id"],)).fetchone()
        assert seat is not None and inv is not None
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()
        if exp["product_version"] == 2 and len(claimer_display_name) > 12:
            raise HTTPException(400, "称呼最多 12 字")

        if inv["status"] == "CLAIMED" and inv["claimed_by_user_id"] == claimer_user_id:
            if exp["product_version"] == 2:
                _require_joint_wish_possible(conn, seat["id"], claimer_user_id)
            return {
                "seat_id": int(seat["id"]),
                "experience_id": int(exp["id"]),
                "unlock_date": exp["unlock_date"].isoformat(),
                "write_deadline_at": exp["write_deadline_at"].isoformat(),
                "idempotent": True,
            }

        if inv["status"] == "REVOKED":
            raise HTTPException(409, "邀请已撤回或更换，旧卡已作废（未扣费）")
        if inv["status"] == "CLAIMED":
            raise HTTPException(409, "该名额已被他人领取（未扣费）")
        if inv["status"] == "EXPIRED" or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            raise HTTPException(410, "已超过填写截止时间，无法领取（未扣费）")

        if seat["status"] != "INVITED" or int(seat["version"]) != int(inv["seat_version"]):
            raise HTTPException(409, "该席位状态已变化，无法领取（未扣费）")

        existing_seat = conn.execute(
            "SELECT id FROM seats WHERE experience_id = %s AND holder_user_id = %s",
            (exp["id"], claimer_user_id),
        ).fetchone()
        if existing_seat is not None:
            raise HTTPException(409, "你在本单中已拥有一个席位，每人每单只能占一份")

        if exp["product_version"]==2 and not conn.execute("""SELECT 1 FROM sealed_notes WHERE attached_invite_id=%s AND status='PENDING_CLAIM'
                AND sender_user_id=%s AND body_encrypted<>''""",(inv["id"],inv["sender_user_id"])).fetchone():
            raise HTTPException(409,"这张邀请已不可领取，请联系赠礼人。")
        final_name = claimer_display_name or inv["recipient_label"] or f"同伴 {seat['seat_index']}"
        conn.execute(
            """
            UPDATE seats
            SET status = 'CLAIMED',
                holder_user_id = %s,
                holder_display_name = %s,
                version = version + 1,
                claimed_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (claimer_user_id, final_name, now, now, seat["id"]),
        )
        conn.execute(
            """
            UPDATE seat_invites
            SET status = 'CLAIMED', claimed_by_user_id = %s, claimed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (claimer_user_id, now, now, inv["id"]),
        )

        pending_note = conn.execute(
            "SELECT id, sender_user_id, body_encrypted FROM sealed_notes WHERE attached_invite_id = %s AND status = 'PENDING_CLAIM' FOR UPDATE",
            (inv["id"],),
        ).fetchone()
        attached_note_bound = False
        if pending_note is not None and exp["product_version"] == 1:
            plain = cipher.decrypt_text(pending_note["body_encrypted"], aad=f"sealed_notes:inv:{inv['id']}:body")
            re_enc = cipher.encrypt_text(
                plain,
                aad=f"sealed_notes:{exp['id']}:{pending_note['sender_user_id']}:{claimer_user_id}:body",
            )
            conn.execute(
                """
                UPDATE sealed_notes
                SET recipient_user_id = %s, status = 'BOUND', body_encrypted = %s, updated_at = %s
                WHERE id = %s
                """,
                (claimer_user_id, re_enc, now, pending_note["id"]),
            )
            attached_note_bound = True

        return {
            "seat_id": int(seat["id"]),
            "experience_id": int(exp["id"]),
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "attached_note_bound": attached_note_bound,
            "idempotent": False,
        }


# ---------------- 3. Mutual Sealed Notes ("密封便笺") ----------------


def send_sealed_note(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    experience_id: int,
    sender_user_id: int,
    recipient_user_id: int,
    sender_display_name: str,
    body: str,
) -> dict[str, Any]:
    body = body.strip()
    if not body or len(body) > 1000:
        raise HTTPException(400, "便笺内容不能为空且不超过 1000 字")
    if int(sender_user_id) == int(recipient_user_id):
        raise HTTPException(400, "不能给自己寄密封便笺")

    with pg.transaction("api") as conn:
        _serialize_submission(conn, f"sealed_note:{experience_id}:{recipient_user_id}",sender_user_id)
        exp = _require_experience(conn, experience_id)
        now = clock.now_utc()
        if exp["product_version"] == 2:
            raise HTTPException(403, "本单仅支持本人许愿和邀请双方互赠祝愿")
        _check_write_window(exp, now)

        members = conn.execute(
            """
            SELECT holder_user_id FROM seats
            WHERE experience_id = %s AND mode = 'SELF_WRITE' AND status = 'CLAIMED'
              AND holder_user_id IN (%s, %s)
            """,
            (experience_id, sender_user_id, recipient_user_id),
        ).fetchall()
        member_ids = {int(r["holder_user_id"]) for r in members}
        if int(sender_user_id) not in member_ids or int(recipient_user_id) not in member_ids:
            raise HTTPException(403, "仅本单已领取的自填成员之间可互留密封便笺")

        existing = conn.execute(
            """
            SELECT id FROM sealed_notes
            WHERE experience_id = %s AND sender_user_id = %s AND recipient_user_id = %s AND status = 'BOUND'
            """,
            (experience_id, sender_user_id, recipient_user_id),
        ).fetchone()
        if existing is not None:
            raise HTTPException(409, "你已给这位同伴留过密封便笺，确认寄出后不可修改或重复寄送")

        enc = cipher.encrypt_text(body, aad=f"sealed_notes:{experience_id}:{sender_user_id}:{recipient_user_id}:body")
        row = conn.execute(
            """
            INSERT INTO sealed_notes (
                experience_id, sender_user_id, sender_display_name, recipient_user_id,
                body_encrypted, status, confirmed_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, 'BOUND', %s, %s, %s)
            RETURNING id
            """,
            (
                experience_id,
                sender_user_id,
                sender_display_name.strip()[:40] or "同伴",
                recipient_user_id,
                enc,
                now,
                now,
                now,
            ),
        ).fetchone()
        assert row is not None
        return {
            "note_id": int(row["id"]),
            "status": "BOUND",
            "unlock_date": exp["unlock_date"].isoformat(),
        }


# ---------------- 4. Gifted Wishes ("我替你许愿") ----------------


def seal_gifted_wish(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    buyer_user_id: int,
    seat_id: int,
    author_display_name: str,
    recipient_label: str,
    buyer_private_memo: str,
    body: str,
) -> dict[str, Any]:
    body = body.strip()
    if not body or len(body) > 1000:
        raise HTTPException(400, "代写愿望不能为空且不超过 1000 字")

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, buyer_user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()
        if exp["product_version"] == 2:
            raise HTTPException(403, "本单仅支持本人许愿和邀请双方互赠祝愿")
        if int(exp["buyer_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅购买人可替他人许愿")
        if seat["role"] != "COMPANION":
            raise HTTPException(400, "购买人本人席位不能改为代写礼物")
        _check_write_window(exp, now)

        if seat["status"] == "CLAIMED":
            raise HTTPException(409, "该名额已被对方领取，不能改为代写")
        if seat["status"] == "GIFT_SEALED":
            raise HTTPException(409, "该名额已封存代写礼物，封存后不可修改")

        old_invites = conn.execute(
            "SELECT id FROM seat_invites WHERE seat_id = %s AND status = 'ACTIVE' FOR UPDATE",
            (seat_id,),
        ).fetchall()
        for old in old_invites:
            conn.execute(
                "UPDATE seat_invites SET status = 'REVOKED', revoked_at = %s, updated_at = %s WHERE id = %s",
                (now, now, old["id"]),
            )
            conn.execute(
                """
                UPDATE sealed_notes
                SET status = 'UNDELIVERED_VOID', void_reason = 'CONVERTED_TO_GIFT',
                    body_encrypted = '', updated_at = %s
                WHERE attached_invite_id = %s AND status = 'PENDING_CLAIM'
                """,
                (now, old["id"]),
            )

        memo_enc = (
            cipher.encrypt_text(buyer_private_memo.strip()[:80], aad=f"seats:{seat_id}:{buyer_user_id}:memo")
            if buyer_private_memo.strip()
            else ""
        )
        conn.execute(
            """
            UPDATE seats
            SET mode = 'GIFT_BY_BUYER', status = 'GIFT_SEALED',
                buyer_private_memo_encrypted = %s, version = version + 1, updated_at = %s
            WHERE id = %s
            """,
            (memo_enc, now, seat_id),
        )

        card_token = "gft_" + secrets.token_urlsafe(20)
        card_expires = now + timedelta(days=7)
        enc_body = cipher.encrypt_text(body, aad=f"gifted_wishes:{exp['id']}:{seat_id}:body")
        gift = conn.execute(
            """
            INSERT INTO gifted_wishes (
                seat_id, experience_id, author_user_id, author_display_name,
                recipient_label, body_encrypted, active_card_token, active_card_expires_at,
                sealed_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                seat_id,
                exp["id"],
                buyer_user_id,
                author_display_name.strip()[:40] or "朋友",
                recipient_label.strip()[:40],
                enc_body,
                card_token,
                card_expires,
                now,
                now,
                now,
            ),
        ).fetchone()
        assert gift is not None
        return {
            "gift_id": int(gift["id"]),
            "seat_id": seat_id,
            "card_token": card_token,
            "card_expires_at": card_expires.isoformat(),
            "unlock_date": exp["unlock_date"].isoformat(),
            "notice": "礼物已封存，不受 24 小时领取期限限制，你可以立即送出或保密到开封日再送。",
        }


def reissue_gift_card(
    pg: PgDatabase,
    clock: Clock,
    *,
    buyer_user_id: int,
    gift_id: int,
) -> dict[str, Any]:
    """Lock order: seats -> gifted_wishes -> gift_claim_requests."""
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        g_meta = conn.execute("SELECT seat_id FROM gifted_wishes WHERE id = %s", (gift_id,)).fetchone()
        if g_meta is None:
            raise HTTPException(404, "代写礼物不存在")
        conn.execute("SELECT id FROM seats WHERE id = %s FOR UPDATE", (g_meta["seat_id"],))
        gift = conn.execute("SELECT * FROM gifted_wishes WHERE id = %s FOR UPDATE", (gift_id,)).fetchone()
        assert gift is not None
        if int(gift["author_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅赠送人可重发礼物卡")
        if gift["recipient_user_id"] is not None:
            raise HTTPException(409, "该礼物已完成收件人绑定，无需重发")

        if not gift["body_encrypted"]:
            raise HTTPException(410, "该礼物内容已删除，不可重发")

        new_token = "gft_" + secrets.token_urlsafe(20)
        new_exp = now + timedelta(days=7)
        conn.execute(
            """
            UPDATE gift_claim_requests
            SET status = 'INVALIDATED', verify_code='', verify_code_encrypted='', updated_at = %s
            WHERE gifted_wish_id = %s AND status = 'PENDING'
            """,
            (now, gift_id),
        )
        conn.execute(
            """
            UPDATE gifted_wishes
            SET active_card_token = %s, active_card_expires_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (new_token, new_exp, now, gift_id),
        )
        return {"gift_id": gift_id, "card_token": new_token, "card_expires_at": new_exp.isoformat()}


def preview_gift_card(
    pg: PgDatabase,
    clock: Clock,
    *,
    card_token: str,
    viewer_user_id: int,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        gift = conn.execute("SELECT * FROM gifted_wishes WHERE active_card_token = %s", (card_token.strip(),)).fetchone()
        if gift is None:
            return {"status": "INVALID", "reason": "礼物卡已失效或已被使用，请联系赠送人重新发送"}
        exp = _require_experience(conn, int(gift["experience_id"]))
        if exp["product_version"] == 2:
            raise HTTPException(403, "本单仅支持本人许愿和邀请双方互赠祝愿")
        base = {
            "gift_id": int(gift["id"]),
            "author_display_name": gift["author_display_name"],
            "recipient_label": gift["recipient_label"],
            "unlock_date": exp["unlock_date"].isoformat(),
        }
        safe = base if gift["author_user_id"] == viewer_user_id else {}
        if gift["recipient_user_id"] is not None:
            if int(gift["recipient_user_id"]) == int(viewer_user_id):
                return {**base, "status": "BOUND_TO_ME"}
            return {**safe, "status": "BOUND_TO_OTHER", "reason": "该礼物已绑定给收件人"}
        if gift["active_card_expires_at"] and gift["active_card_expires_at"] <= now:
            return {**safe, "status": "EXPIRED", "reason": "礼物卡已过期，请通知赠送人重发一张"}
        if int(gift["author_user_id"]) == int(viewer_user_id):
            return {**base, "status": "SELF_AUTHOR", "reason": "这是你封存的礼物卡，请转发给收件人"}
        return {**base, "status": "APPLICABLE"}


def apply_for_gift_claim(
    pg: PgDatabase,
    clock: Clock,
    *,
    card_token: str,
    applicant_user_id: int,
    applicant_display_name: str = "",
) -> dict[str, Any]:
    cipher = pg.settings.build_cipher()
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        _serialize_submission(conn, "gift_claim", applicant_user_id)
        g_meta = conn.execute("SELECT id, seat_id FROM gifted_wishes WHERE active_card_token = %s", (card_token.strip(),)).fetchone()
        if g_meta is None:
            raise HTTPException(404, "礼物卡不存在或已失效，请联系赠送人重发")
        conn.execute("SELECT id FROM seats WHERE id = %s FOR UPDATE", (g_meta["seat_id"],))
        gift = conn.execute("SELECT * FROM gifted_wishes WHERE id = %s FOR UPDATE", (g_meta["id"],)).fetchone()
        assert gift is not None
        if gift["active_card_token"] != card_token.strip():
            raise HTTPException(404, "礼物卡已更换，请向赠送人索取新卡片")
        if gift["recipient_user_id"] is not None:
            if int(gift["recipient_user_id"]) == int(applicant_user_id):
                return {"gift_id": int(gift["id"]), "status": "ALREADY_BOUND"}
            raise HTTPException(409, "该礼物已被收件人绑定")
        if gift["active_card_expires_at"] and gift["active_card_expires_at"] <= now:
            raise HTTPException(410, "该礼物卡已过期，请联系赠送人重新发送")
        if int(gift["author_user_id"]) == int(applicant_user_id):
            raise HTTPException(400, "赠送人本人不能领取自己送出的礼物")

        # Check one-seat-per-person-per-experience early
        existing = conn.execute(
            "SELECT id FROM seats WHERE experience_id = %s AND holder_user_id = %s",
            (gift["experience_id"], applicant_user_id),
        ).fetchone()
        if existing is not None:
            raise HTTPException(409, "你在本单中已占有一份愿望名额，每人每单只能占一份")

        token = card_token.strip()
        req = conn.execute("""SELECT id, verify_code_encrypted, expires_at FROM gift_claim_requests
            WHERE gifted_wish_id=%s AND card_token=%s AND applicant_user_id=%s
              AND status='PENDING' AND expires_at>%s ORDER BY id LIMIT 1""",
            (gift["id"], token, applicant_user_id, now)).fetchone()
        salt = f"gift-verify:{gift['id']}:{applicant_user_id}:{token}"
        if req is None:
            since = now - timedelta(hours=24)
            recent = conn.execute("""SELECT
                (SELECT count(*) FROM gift_claim_requests WHERE applicant_user_id=%s AND created_at>%s) AS by_user,
                (SELECT count(*) FROM gift_claim_requests WHERE gifted_wish_id=%s AND created_at>%s) AS by_gift""",
                (applicant_user_id, since, gift["id"], since)).fetchone()
            if recent["by_user"] >= 10 or recent["by_gift"] >= 20:
                raise HTTPException(429, "今天的礼物认领申请较多，请稍后再试")
            expires_at = min(now + timedelta(hours=24), gift["active_card_expires_at"] or now + timedelta(hours=24))
            code = _gen_verify_code()
            req = conn.execute("""
                INSERT INTO gift_claim_requests (
                    gifted_wish_id, card_token, applicant_user_id, applicant_display_name,
                    verify_code, verify_code_encrypted, status, expires_at, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'PENDING', %s, %s, %s)
                RETURNING id, verify_code_encrypted, expires_at
                """, (gift["id"], token, applicant_user_id, applicant_display_name.strip()[:40] or "收件人",
                      cipher.hash_code(code,salt), cipher.encrypt_text(code,aad=salt), expires_at, now, now)).fetchone()
        assert req is not None
        return {
            "claim_request_id": int(req["id"]),
            "gift_id": int(gift["id"]),
            "verify_code": cipher.decrypt_text(req["verify_code_encrypted"], aad=salt),
            "expires_at": req["expires_at"].isoformat(),
            "notice": "请将此 6 位核对短码告诉赠送人，赠送人确认后即完成绑定。",
        }


def confirm_gift_claim(
    pg: PgDatabase,
    clock: Clock,
    *,
    buyer_user_id: int,
    claim_request_id: int,
    verify_code: str,
) -> dict[str, Any]:
    result = _confirm_gift_claim(pg, clock, buyer_user_id=buyer_user_id,
                                 claim_request_id=claim_request_id, verify_code=verify_code)
    if isinstance(result, HTTPException):
        raise result
    return result


def _confirm_gift_claim(pg, clock, *, buyer_user_id, claim_request_id, verify_code):
    """
    Fixes B07:
    - Strict lock order: seats -> gifted_wishes -> gift_claim_requests (FOR UPDATE)!
    - Re-reads claim request AFTER acquiring locks and verifies status='PENDING', not expired,
      AND card_token matches gift.active_card_token (invalidated claims can NEVER bind!).
    - Enforces one-person-one-seat-per-experience by checking & binding seats.holder_user_id atomically!
    """
    cipher = pg.settings.build_cipher()
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        meta = conn.execute(
            """
            SELECT r.id AS req_id, r.gifted_wish_id, g.seat_id, g.experience_id, r.applicant_user_id
            FROM gift_claim_requests r
            JOIN gifted_wishes g ON g.id = r.gifted_wish_id
            WHERE r.id = %s
            """,
            (claim_request_id,),
        ).fetchone()
        if meta is None:
            raise HTTPException(404, "领取申请不存在")

        _serialize_submission(conn, f"experience_seat:{meta['experience_id']}", meta["applicant_user_id"])
        # Strict lock order: seats (all seats of this experience or target seat) -> gifted_wishes -> gift_claim_requests
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (meta["seat_id"],)).fetchone()
        gift = conn.execute("SELECT * FROM gifted_wishes WHERE id = %s FOR UPDATE", (meta["gifted_wish_id"],)).fetchone()
        req = conn.execute("SELECT * FROM gift_claim_requests WHERE id = %s FOR UPDATE", (meta["req_id"],)).fetchone()
        assert seat is not None and gift is not None and req is not None

        if int(gift["author_user_id"]) != int(buyer_user_id):
            raise HTTPException(403, "仅赠送人可确认收件人绑定")
        if gift["recipient_user_id"] is not None:
            raise HTTPException(409, "该礼物已完成绑定，不可重复绑定")
        if req["status"] != "PENDING":
            raise HTTPException(409, "该领取申请已作废或失效，请让对方使用最新礼物卡重新申请")
        if not gift["active_card_token"] or req["card_token"] != gift["active_card_token"]:
            conn.execute("UPDATE gift_claim_requests SET status = 'INVALIDATED', verify_code='', verify_code_encrypted='', updated_at = %s WHERE id = %s", (now, req["id"]))
            return HTTPException(409, "该申请对应的旧礼物卡已失效，请让对方用最新卡片重新申请")
        if req["expires_at"] <= now:
            conn.execute("UPDATE gift_claim_requests SET status = 'EXPIRED', verify_code='', verify_code_encrypted='', updated_at = %s WHERE id = %s", (now, req["id"]))
            return HTTPException(410, "该领取申请已过期，请让对方重新申请")
        window = conn.execute(
            """INSERT INTO gift_claim_confirmation_windows (author_user_id, starts_at, used)
            VALUES (%s,%s,1) ON CONFLICT (author_user_id) DO UPDATE
            SET starts_at = CASE WHEN gift_claim_confirmation_windows.starts_at <= EXCLUDED.starts_at - interval '1 hour'
                                 THEN EXCLUDED.starts_at ELSE gift_claim_confirmation_windows.starts_at END,
                used = CASE WHEN gift_claim_confirmation_windows.starts_at <= EXCLUDED.starts_at - interval '1 hour'
                            THEN 1 ELSE gift_claim_confirmation_windows.used+1 END
            WHERE gift_claim_confirmation_windows.used<40 OR
                  gift_claim_confirmation_windows.starts_at<=EXCLUDED.starts_at - interval '1 hour'
            RETURNING used""", (buyer_user_id, now),
        ).fetchone()
        if not window:
            return HTTPException(429, "核对次数较多，请稍后再试")
        salt = f"gift-verify:{gift['id']}:{req['applicant_user_id']}:{req['card_token']}"
        if not cipher.verify_code_hash(verify_code, salt, req["verify_code"]):
            tries = req["failed_attempts"] + 1
            locked = tries >= 5
            conn.execute(
                """UPDATE gift_claim_requests SET failed_attempts=%s, updated_at=%s,
                   status=CASE WHEN %s THEN 'INVALIDATED' ELSE status END,
                   verify_code=CASE WHEN %s THEN '' ELSE verify_code END,
                   verify_code_encrypted=CASE WHEN %s THEN '' ELSE verify_code_encrypted END
                   WHERE id=%s""", (tries, now, locked, locked, locked, req["id"]),
            )
            return HTTPException(429 if locked else 400, "短码已失效，请收件人重新申请" if locked
                                 else "核对短码不匹配，请与收件人重新核对")

        # Enforce one person = at most ONE seat/gift per experience!
        existing_holder = conn.execute(
            "SELECT id FROM seats WHERE experience_id = %s AND holder_user_id = %s",
            (gift["experience_id"], req["applicant_user_id"]),
        ).fetchone()
        if existing_holder is not None:
            raise HTTPException(409, "该收件人在本单中已占有一份愿望名额，每人每单只能占一份")

        exp = _require_experience(conn, int(gift["experience_id"]))
        conn.execute(
            """
            UPDATE seats
            SET holder_user_id = %s,
                holder_display_name = COALESCE(NULLIF(%s, ''), holder_display_name),
                claimed_at = %s,
                version = version + 1,
                updated_at = %s
            WHERE id = %s
            """,
            (req["applicant_user_id"], req["applicant_display_name"], now, now, seat["id"]),
        )
        conn.execute(
            """
            UPDATE gifted_wishes
            SET recipient_user_id = %s,
                bound_at = %s,
                active_card_token = NULL,
                active_card_expires_at = NULL,
                updated_at = %s
            WHERE id = %s
            """,
            (req["applicant_user_id"], now, now, gift["id"]),
        )
        conn.execute(
            "UPDATE gift_claim_requests SET status = 'CONFIRMED', verify_code='', verify_code_encrypted='', confirmed_at = %s, updated_at = %s WHERE id = %s",
            (now, now, req["id"]),
        )
        conn.execute(
            """
            UPDATE gift_claim_requests
            SET status = 'INVALIDATED', verify_code='', verify_code_encrypted='', updated_at = %s
            WHERE gifted_wish_id = %s AND id <> %s AND status = 'PENDING'
            """,
            (now, gift["id"], req["id"]),
        )

        return {
            "gift_id": int(gift["id"]),
            "recipient_user_id": int(req["applicant_user_id"]),
            "unlock_date": exp["unlock_date"].isoformat(),
            "can_open_immediately": is_unlocked(exp["unlock_date"], now),
        }


# ---------------- 5. Wish Draft, Voluntary Share Sentence & Responses ----------------


def guide_turn_role(cipher: FieldCipher, seat_id: int, row: dict[str, Any]) -> str:
    if row["role"] == "USER_ANSWER" and row["metadata_encrypted"]:
        meta = cipher.decrypt_json(row["metadata_encrypted"], default={},
                                   aad=f"ai_turns:{seat_id}:{row['request_id']}:meta")
        if meta.get("editor_feedback") is True:
            return "USER_FEEDBACK"
    return row["role"]


def answered_pairs(turns: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    """Only a reply immediately following an actual question can be replayed next year."""
    return [
        (int(reply["id"]), question["content"], reply["content"])
        for question, reply in zip(turns, turns[1:])
        if question["role"] == "AI_ASK" and reply["role"] == "USER_ANSWER"
        and reply["step_no"] == question["step_no"] + 1
    ]


JOINT_WISH_UNAVAILABLE = "这份邀请的祝愿已不可用，不能一起锁上礼盒。你的草稿仍保留，可从本笔记录求助。"


def _deleted_pair_note(conn, seat_id, user_id):
    return bool(conn.execute(
        f"""SELECT 1 FROM ({UNAVAILABLE_PAIRS_SQL}) p
            WHERE p.seat_id=%s AND p.claimed_by_user_id=%s LIMIT 1""", (seat_id, user_id),
    ).fetchone())


def _require_joint_wish_possible(conn, seat_id, user_id):
    if _deleted_pair_note(conn,seat_id,user_id):
        raise HTTPException(409, JOINT_WISH_UNAVAILABLE, headers={"X-Hope-Error":"PAIR_UNAVAILABLE"})


def _claimed_invite(conn, seat_id, user_id):
    inv = conn.execute("""SELECT id,sender_display_name FROM seat_invites
        WHERE seat_id=%s AND claimed_by_user_id=%s AND status='CLAIMED'""", (seat_id,user_id)).fetchone()
    if not inv:
        raise HTTPException(409, "未找到本人领取的邀请")
    return inv


def _has_guidance(conn, seat_id):
    return bool(conn.execute("""SELECT 1 FROM ai_turns WHERE seat_id=%s
        AND role IN ('AI_ASK','AI_DRAFT') AND content_encrypted<>'' LIMIT 1""", (seat_id,)).fetchone())


def _may_finish_wish(conn, seat_id):
    return _has_guidance(conn, seat_id) or bool(conn.execute(
        "SELECT 1 FROM ai_seat_budgets WHERE seat_id=%s AND guide_attempts>=%s",
        (seat_id, MAX_GUIDE_ATTEMPTS),
    ).fetchone())


def save_reply(pg, cipher, clock, *, seat_id, user_id, invite_id, expected_reply_version,
               expected_draft_version, body, signature, partial=False):
    body, signature = body.strip(), signature.strip()
    if len(body)>120 or len(signature)>12 or (not partial and (not body or not signature)):
        raise HTTPException(400, "回赠须为 1–120 字，署名须为 1–12 字")
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != user_id or seat["role"] != "COMPANION":
            raise HTTPException(403, "只有领取人可以写回赠")
        exp = _require_experience(conn, seat["experience_id"])
        _require_joint_wish_possible(conn,seat_id,user_id)
        inv = _claimed_invite(conn, seat_id, user_id)
        if exp["product_version"] != 2 or inv["id"] != invite_id or not _may_finish_wish(conn, seat_id):
            raise HTTPException(409, "请核对邀请并先梳理本人愿望")
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if not draft or draft["status"] != "EDITING" or not draft["current_wish_encrypted"] or (
                draft["draft_version"], draft["reply_version"]) != (expected_draft_version, expected_reply_version):
            raise HTTPException(409, "请重新核对愿望与回赠")
        enc = cipher.encrypt_json({"body": body, "signature": signature}, aad=_draft_aad(seat_id, "reply"))
        conn.execute("""UPDATE wish_drafts SET reply_encrypted=%s,reply_version=reply_version+1,
            updated_at=%s WHERE id=%s""", (enc, now, draft["id"]))
        return {"reply_version": expected_reply_version + 1}


def _activate_letters(conn, cipher, seat, exp, draft, invite_id, reply_version, now):
    friend, buyer = seat["holder_user_id"], exp["buyer_user_id"]
    inv = _claimed_invite(conn, seat["id"], friend)
    if inv["id"] != invite_id or not draft["reply_encrypted"] or draft["reply_version"] != reply_version:
        raise HTTPException(409, "请重新核对邀请和回赠，再一起封存")
    note = conn.execute("""SELECT id,body_encrypted FROM sealed_notes WHERE attached_invite_id=%s
        AND status='PENDING_CLAIM' AND sender_user_id=%s AND experience_id=%s FOR UPDATE""",
        (invite_id,buyer,exp["id"])).fetchone()
    if not note or not note["body_encrypted"]:
        raise HTTPException(409, "邀请祝愿不可用，请从原单求助")
    reply = cipher.decrypt_json(draft["reply_encrypted"], default={}, aad=_draft_aad(seat["id"], "reply"))
    if not reply.get("body", "").strip() or not reply.get("signature", "").strip():
        raise HTTPException(409, "请写好回赠和落款，再一起封存")
    original = cipher.decrypt_text(note["body_encrypted"], aad=f"sealed_notes:inv:{invite_id}:body")
    outbound = cipher.encrypt_text(original, aad=f"sealed_notes:{exp['id']}:{buyer}:{friend}:body")
    inbound = cipher.encrypt_text(reply["body"], aad=f"sealed_notes:{exp['id']}:{friend}:{buyer}:body")
    conn.execute("""UPDATE sealed_notes SET recipient_user_id=%s,status='BOUND',body_encrypted=%s,
        updated_at=%s WHERE id=%s""", (friend,outbound,now,note["id"]))
    conn.execute("""INSERT INTO sealed_notes (experience_id,sender_user_id,sender_display_name,recipient_user_id,
        attached_invite_id,body_encrypted,status,confirmed_at,created_at,updated_at)
        VALUES (%s,%s,%s,%s,%s,%s,'BOUND',%s,%s,%s)""",
        (exp["id"],friend,reply["signature"],buyer,invite_id,inbound,now,now,now))


def get_or_init_draft(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    seat_id: int,
    guide_day_budget: int | None = None,
) -> dict[str, Any]:
    """
    Fix B09: Consistent locked snapshot on seat -> check sealed_wishes AND draft.status == 'SEALED'
    so a concurrent seal can NEVER return EDITING or leak draft body!
    """
    with pg.transaction("api") as conn:
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR SHARE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        if seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE":
            raise HTTPException(403, "无权访问该席位草稿")
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()

        sealed = conn.execute(
            "SELECT id, ticket_no, unlock_date, remaining_days_at_seal, blessing_card_token, deleted_by_owner FROM sealed_wishes WHERE seat_id = %s",
            (seat_id,),
        ).fetchone()
        if sealed is not None:
            if sealed["deleted_by_owner"]:
                return {"seat_id": seat_id, "experience_id": int(exp["id"]), "status": "DELETED"}
            return {
                "seat_id": seat_id,
                "experience_id": int(exp["id"]),
                "sealed_wish_id": int(sealed["id"]),
                "status": "SEALED",
                "ticket_no": sealed["ticket_no"],
                "unlock_date": sealed["unlock_date"].isoformat(),
                "remaining_days_at_seal": int(sealed["remaining_days_at_seal"]),
                "blessing_card_token": sealed["blessing_card_token"],
            }

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
        if draft is not None and draft["status"] == "SEALED":
            raise HTTPException(409, "愿望已封存，不可预览或修改")
        if draft is not None and draft["status"] == "EXPIRED_PURGED":
            return {
                "seat_id": seat_id,
                "experience_id": int(exp["id"]),
                "status": "EXPIRED",
                "write_deadline_at": exp["write_deadline_at"].isoformat(),
                "unlock_date": exp["unlock_date"].isoformat(),
            }

        if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            return {
                "seat_id": seat_id,
                "experience_id": int(exp["id"]),
                "status": "EXPIRED",
                "write_deadline_at": exp["write_deadline_at"].isoformat(),
                "unlock_date": exp["unlock_date"].isoformat(),
            }

        if exp["product_version"]==2 and seat["role"]=="COMPANION" and _deleted_pair_note(conn,seat_id,user_id):
            return {"seat_id":seat_id,"status":"PAIR_UNAVAILABLE","message":JOINT_WISH_UNAVAILABLE,
                    "current_wish":cipher.decrypt_text(draft["current_wish_encrypted"],aad=_draft_aad(seat_id,"current_wish"))
                    if draft and draft["current_wish_encrypted"] else ""}
        if draft is None:
            draft = conn.execute(
                """
                INSERT INTO wish_drafts (
                    seat_id, experience_id, owner_user_id, draft_version,
                    mode, status, created_at, updated_at
                )
                VALUES (%s, %s, %s, 1, 'HANDWRITTEN', 'EDITING', %s, %s)
                ON CONFLICT (seat_id) DO UPDATE SET updated_at = wish_drafts.updated_at
                RETURNING *
                """,
                (seat_id, exp["id"], user_id, now, now),
            ).fetchone()
            assert draft is not None
            if draft["status"] != "EDITING":
                raise HTTPException(409, "愿望已封存或已过期")

        shares = conn.execute(
            """
            SELECT ss.id, ss.target_user_id, ss.draft_version, ss.status,
                   s.holder_display_name AS target_name
            FROM shared_sentences ss
            LEFT JOIN seats s ON s.experience_id = ss.experience_id AND s.holder_user_id = ss.target_user_id
            WHERE ss.seat_id = %s AND ss.status = 'ACTIVE' AND ss.draft_version = %s
            """,
            (seat_id, draft["draft_version"]),
        ).fetchall()

        last_turn = conn.execute("SELECT * FROM ai_turns WHERE seat_id = %s ORDER BY step_no DESC LIMIT 1", (seat_id,)).fetchone()
        pending = None
        budget = conn.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id = %s", (seat_id,)).fetchone()
        guide_day_budget = current_setting(conn, guide_day_budget)["day_limit"]
        daily = None if guide_day_budget is None else conn.execute(
            "SELECT attempts FROM ai_daily_budgets WHERE budget_date = %s",
            (now.astimezone(BJ_TZ).date(),),
        ).fetchone()
        runtime_available = guide_day_budget is None or (daily["attempts"] if daily else 0) < guide_day_budget
        # This private picker contains only the writer's own words, never a companion's.
        phrases = conn.execute(
            """SELECT step_no, role,request_id,metadata_encrypted,content_encrypted FROM ai_turns
               WHERE seat_id = %s AND role IN ('USER_INITIAL', 'USER_ANSWER')
               ORDER BY step_no DESC LIMIT %s""", (seat_id, MAX_GUIDE_ATTEMPTS),
        ).fetchall()
        exhausted = bool(budget and budget["guide_attempts"] >= MAX_GUIDE_ATTEMPTS)
        if not exhausted and last_turn and last_turn["role"] == "AI_ASK":
            step = last_turn["step_no"]
            pending = {"question": cipher.decrypt_text(last_turn["content_encrypted"], aad=f"ai_turns:{seat_id}:{step}:content"),
                       "options": cipher.decrypt_json(last_turn["options_encrypted"], default=[], aad=f"ai_turns:{seat_id}:{step}:options")}

        history = conn.execute(
            """SELECT step_no, role, request_id, content_encrypted, metadata_encrypted FROM ai_turns
               WHERE seat_id = %s AND role IN ('USER_INITIAL', 'USER_ANSWER', 'AI_ASK')
               ORDER BY step_no DESC LIMIT 8""", (seat_id,),
        ).fetchall()
        companions = conn.execute(
            """
            SELECT holder_user_id, seat_index, role, holder_display_name
            FROM seats
            WHERE experience_id = %s AND mode = 'SELF_WRITE' AND status = 'CLAIMED'
              AND holder_user_id IS NOT NULL AND holder_user_id <> %s
            ORDER BY seat_index ASC
            """,
            (exp["id"], user_id),
        ).fetchall()

        reply = {}
        if exp["product_version"] == 2:
            companions = []
            if seat["role"] == "COMPANION":
                inv = _claimed_invite(conn, seat_id, user_id)
                reply = {"invite_id": inv["id"], "inviter": inv["sender_display_name"],
                         "claim_signature": seat["holder_display_name"],
                         "reply_version": draft["reply_version"], "reply": cipher.decrypt_json(
                             draft["reply_encrypted"], default={}, aad=_draft_aad(seat_id, "reply"))}
        # A nickname is not an identity. Keep the same unambiguous labels
        # in the picker, confirmation and reloaded draft when names collide.
        names = {
            int(c["holder_user_id"]): c["holder_display_name"] or (
                "发起人" if c["role"] == "BUYER" else f"同伴 {c['seat_index']}"
            )
            for c in companions
        }
        if len(set(names.values())) < len(names):
            for c in companions:
                uid = int(c["holder_user_id"])
                names[uid] = f"第{c['seat_index']}席 · {names[uid]}"

        unsent = cipher.decrypt_json(draft["unsent_encrypted"], default={}, aad=_draft_aad(seat_id, "unsent"))
        if unsent.get("version") != draft["draft_version"] or unsent.get("step") != (last_turn["step_no"] if last_turn else 0):
            unsent = {}
        return {
            "seat_id": seat_id,
            "experience_id": int(exp["id"]),
            "status": "EDITING",
            "unsent": unsent, "unsent_revision": draft["unsent_revision"],
            "product_version": exp["product_version"],
            "guide_received": _has_guidance(conn, seat_id),
            **reply,
            "draft_version": int(draft["draft_version"]),
            "mode": draft["mode"],
            "original_input": cipher.decrypt_text(draft["original_input_encrypted"], aad=_draft_aad(seat_id, "original_input")),
            "current_wish": cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")),
            "ai_analysis": cipher.decrypt_text(draft["ai_analysis_encrypted"], aad=_draft_aad(seat_id, "ai_analysis")),
            "ai_candidate": cipher.decrypt_text(draft["ai_candidate_encrypted"], aad=_draft_aad(seat_id, "ai_candidate")),
            "analysis_valid": bool(draft["ai_analysis_encrypted"]),
            "revisit_valid": draft["revisit_question_turn_id"] is not None,
            "followup_count": int(draft["followup_count"]),
            "tone_switch_used": bool(draft["tone_switch_used"]),
            "guide_step": last_turn["step_no"] if last_turn else 0,
            "guide_exhausted": exhausted,
            "guide_available": not exhausted,
            "guide_runtime_available": runtime_available,
            "recent_guide_history": [
                {"role": guide_turn_role(cipher, seat_id, t), "content": cipher.decrypt_text(
                    t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content")}
                for t in reversed(history)
            ],
            "my_phrases": [
                cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content")
                for t in reversed(phrases) if guide_turn_role(cipher,seat_id,t)!="USER_FEEDBACK"
            ],
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "pending_question": pending,
            "shared_targets": [
                {
                    "shared_sentence_id": int(sh["id"]),
                    "target_user_id": int(sh["target_user_id"]),
                    "target_name": names.get(int(sh["target_user_id"]), sh["target_name"] or "同伴"),
                }
                for sh in shares
            ],
            "eligible_companions": [
                {
                    "user_id": int(c["holder_user_id"]),
                    "display_name": names[int(c["holder_user_id"])],
                }
                for c in companions
            ],
        }


def invalidate_active_shares_in_tx(conn: Any, *, seat_id: int, reason: str, now: datetime) -> bool:
    """Shared transactional helper: any draft text modification invalidates active shares & responses."""
    cur = conn.execute(
        """
        UPDATE shared_sentences
        SET status = 'INVALIDATED', invalidated_reason = %s, updated_at = %s
        WHERE seat_id = %s AND status = 'ACTIVE'
        """,
        (reason, now, seat_id),
    )
    if cur.rowcount > 0:
        conn.execute(
            """
            UPDATE shared_responses
            SET status = 'INVALIDATED', updated_at = %s
            WHERE shared_sentence_id IN (
                SELECT id FROM shared_sentences WHERE seat_id = %s AND status = 'INVALIDATED'
            ) AND status = 'ACTIVE'
            """,
            (now, seat_id),
        )
        return True
    return False


def previous_question(pg, cipher, clock, *, seat_id, user_id, expected_step, expected_draft_version, revision):
    """Reopen the preceding question with its answer. Keep all usage and deadline accounting."""
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != user_id or seat["status"] != "CLAIMED" or seat["mode"] != "SELF_WRITE":
            raise HTTPException(403, "请用原微信打开这份愿望")
        exp = _require_experience(conn, seat["experience_id"])
        _require_joint_wish_possible(conn, seat_id, user_id)
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s AND owner_user_id=%s FOR UPDATE",
                             (seat_id, user_id)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if (exp["product_version"] != 2 or not draft or draft["status"] != "EDITING" or
                (draft["draft_version"], draft["unsent_revision"]) != (expected_draft_version, revision)):
            raise HTTPException(409, "草稿已变化，请重新打开")
        if conn.execute("SELECT 1 FROM ai_seat_budgets WHERE seat_id=%s AND (lease_until>%s OR guide_attempts>=%s)",
                        (seat_id, now, MAX_GUIDE_ATTEMPTS)).fetchone():
            raise HTTPException(409, "暂时无法返回上一题")
        recent = conn.execute("""SELECT id,role,step_no,content_encrypted,followup_index FROM ai_turns
            WHERE seat_id=%s AND draft_id=%s ORDER BY step_no DESC LIMIT 3 FOR UPDATE""",
            (seat_id, draft["id"])).fetchall()
        if ([row["role"] for row in recent] != ["AI_ASK", "USER_ANSWER", "AI_ASK"]
                or recent[0]["step_no"] != expected_step):
            raise HTTPException(409, "对话已变化，请重新打开")
        current, answer, previous = recent
        restored = cipher.decrypt_text(answer["content_encrypted"], aad=f"ai_turns:{seat_id}:{answer['step_no']}:content")
        version = expected_draft_version + 1
        unsent = cipher.encrypt_json({"step": previous["step_no"], "version": version, "stage": "questioning",
                                      "text": restored}, aad=_draft_aad(seat_id, "unsent"))
        # Only the verified answer and its dependent follow-up are superseded.
        conn.execute("DELETE FROM ai_turns WHERE seat_id=%s AND draft_id=%s AND id IN (%s,%s)",
                     (seat_id, draft["id"], answer["id"], current["id"]))
        conn.execute("""UPDATE wish_drafts SET draft_version=%s, followup_count=%s, slots_encrypted='',
                     unsent_encrypted=%s, unsent_revision=unsent_revision+1, updated_at=%s WHERE id=%s""",
                     (version, previous["followup_index"], unsent, now, draft["id"]))
        return {"draft_version": version, "guide_step": previous["step_no"]}


def restart_wish_topic(
    pg: PgDatabase, clock: Clock, *, user_id: int, seat_id: int,
    expected_draft_version: int, expected_step: int, confirmed_explicitly: bool, guide_day_budget: int | None = None,
) -> dict[str, Any]:
    """Discard only this unsealed topic. Keep the seat, deadline, tone use and cost ledgers."""
    if not confirmed_explicitly:
        raise HTTPException(400, "请先确认要清空这次的对话和草稿")
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
            raise HTTPException(403, "无权编辑该席位愿望")
        now = clock.now_utc()
        exp = _require_experience(conn, int(seat["experience_id"]))
        _require_joint_wish_possible(conn,seat_id,user_id)
        _check_write_window(exp, now)
        lock_capacity(conn)
        now = clock.now_utc()
        _check_write_window(exp, now)
        guide_day_budget = current_setting(conn, guide_day_budget)["day_limit"]
        if exp["product_version"] == 2 and (guide_day_budget == 0 or conn.execute("""SELECT 1 WHERE EXISTS (
            SELECT 1 FROM ai_seat_budgets WHERE seat_id=%s AND guide_attempts>=%s) OR EXISTS (
            SELECT 1 FROM ai_daily_budgets WHERE budget_date=%s AND attempts>=%s)""",
            (seat_id,MAX_GUIDE_ATTEMPTS,now.astimezone(BJ_TZ).date(),guide_day_budget)).fetchone()):
            raise HTTPException(409, "当前暂无可用梳理次数，已保留原稿")
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if not draft or draft["status"] != "EDITING" or conn.execute(
            "SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)
        ).fetchone():
            raise HTTPException(409, "当前愿望不能重新开始")
        step = conn.execute("SELECT COALESCE(MAX(step_no),0) AS n FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["n"]
        if draft["draft_version"] != expected_draft_version or step != expected_step:
            raise HTTPException(409, "对话或草稿已更新，请重新打开核对")
        invalidate_active_shares_in_tx(conn, seat_id=seat_id, reason="TOPIC_RESTART", now=now)
        conn.execute("DELETE FROM ai_turns WHERE seat_id = %s", (seat_id,))
        conn.execute(
            """UPDATE wish_drafts SET draft_version = draft_version + 1, mode = 'AI_GUIDED', unsent_encrypted='',
                   original_input_encrypted = '', current_wish_encrypted = '', ai_analysis_encrypted = '',
                   ai_candidate_encrypted = '', tone_adopted=FALSE, ai_cited_turn_ids = '[]', revisit_question_turn_id = NULL,
                   slots_encrypted = '', followup_count = 0, ai_finished = FALSE, updated_at = %s
               WHERE id = %s""", (now, draft["id"]),
        )
        return {"draft_version": expected_draft_version + 1}


def _without_punctuation(text):
    return "".join(c for c in text if not c.isspace() and not unicodedata.category(c).startswith("P"))


def save_unsent_input(pg, cipher, clock, seat_id, uid, req):
    """Unsent text is separate from the AI transcript and the wish offered for sealing."""
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, uid)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != uid or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
            raise HTTPException(403, "请用原微信打开这份愿望")
        exp = _require_experience(conn, seat["experience_id"])
        _require_joint_wish_possible(conn, seat_id, uid)
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        step = conn.execute("SELECT coalesce(max(step_no),0) AS n FROM ai_turns WHERE seat_id=%s", (seat_id,)).fetchone()["n"]
        if (exp["product_version"] != 2 or not draft or draft["status"] != "EDITING" or
                (step, draft["draft_version"], draft["unsent_revision"]) !=
                (req.expected_step, req.expected_draft_version, req.revision)):
            raise HTTPException(409, "对话已更新，请重新打开核对")
        value = cipher.encrypt_json({"step": step, "version": draft["draft_version"],
            "stage": req.stage, "text": req.text}, aad=_draft_aad(seat_id, "unsent")) if req.text else ""
        conn.execute("""UPDATE wish_drafts SET unsent_encrypted=%s,unsent_revision=unsent_revision+1,
                     updated_at=%s WHERE id=%s""", (value, now, draft["id"]))
        return {"revision": req.revision + 1}


def edit_invitation_draft(pg, cipher, clock, seat_id, uid, req=None):
    """Keep a buyer's unsealed greeting out of the seat list, claim and AI responses."""
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, uid)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat:
            raise HTTPException(404, "没有这份礼物")
        exp = _require_experience(conn, seat["experience_id"])
        if exp["product_version"] != 2 or exp["buyer_user_id"] != uid or seat["role"] != "COMPANION":
            raise HTTPException(403, "请用购买时的微信编辑邀请")
        now = clock.now_utc()
        _check_write_window(exp, now)
        if seat["status"] != "AVAILABLE":
            raise HTTPException(409, "名额已变更，请查看原邀请")
        revision = seat["invitation_draft_revision"]
        version = seat["version"]
        aad = f"seats:{seat_id}:{uid}:{version}:invitation"
        if req is None:
            draft = cipher.decrypt_json(seat["invitation_draft_encrypted"], default={}, aad=aad)
            return {"revision": revision, "version": version, "draft": draft}
        if (req.version, req.revision) != (version, revision):
            raise HTTPException(409, "邀请草稿已更新，请重新打开核对")
        draft = {"body": req.body, "recipient": req.recipient, "sender": req.sender}
        value = cipher.encrypt_json(draft, aad=aad) if any(draft.values()) else ""
        conn.execute("""UPDATE seats SET invitation_draft_encrypted=%s,
            invitation_draft_revision=invitation_draft_revision+1,updated_at=%s WHERE id=%s""", (value, now, seat_id))
        return {"revision": revision + 1}


def save_wish_draft(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    seat_id: int,
    wish_text: str,
    expected_draft_version: int | None = None,
    original_input: str | None = None,
    mode: str | None = None,
    adopt_tone_step: int | None = None,
) -> dict[str, Any]:
    wish_text = wish_text.strip()
    if len(wish_text) > 500:
        raise HTTPException(400, "愿望正文不超过 500 字")

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        if seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
            raise HTTPException(403, "无权编辑该席位愿望")
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()
        _require_joint_wish_possible(conn,seat_id,user_id)
        _check_write_window(exp, now)

        if exp["product_version"] == 2 and original_input is not None:
            if len(original_input.strip()) > 500:
                raise HTTPException(400, "原话最多 500 字")
            if _has_guidance(conn, seat_id):
                raise HTTPException(400, "已梳理的原话不可覆盖")

        if conn.execute("SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone():
            raise HTTPException(409, "愿望已封存，不可修改")

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if expected_draft_version is not None and expected_draft_version != (int(draft["draft_version"]) if draft else 1):
            raise HTTPException(409, "草稿已在其他页面更新，请重新打开核对；未覆盖新稿")
        if adopt_tone_step is not None:
            turn = conn.execute("SELECT request_id,metadata_encrypted FROM ai_turns WHERE seat_id=%s AND step_no=%s AND role='AI_TONE_REWRITE'",(seat_id,adopt_tone_step)).fetchone()
            proposal = cipher.decrypt_json(turn["metadata_encrypted"],default={},aad=f"ai_turns:{seat_id}:{turn['request_id']}:meta") if turn else {}
            if not draft or expected_draft_version is None or proposal.get("draft_version")!=expected_draft_version or proposal.get("candidate_wish")!=wish_text:
                raise HTTPException(409,"草稿或候选已变化，未覆盖正文")
        if draft is None:
            enc_wish = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "current_wish"))
            orig_val = (original_input if original_input is not None else wish_text).strip()[:1000]
            enc_orig = cipher.encrypt_text(orig_val, aad=_draft_aad(seat_id, "original_input"))
            new_mode = mode if mode in ("HANDWRITTEN", "AI_GUIDED") else "HANDWRITTEN"
            row = conn.execute(
                """
                INSERT INTO wish_drafts (
                    seat_id, experience_id, owner_user_id, draft_version, mode,
                    original_input_encrypted, current_wish_encrypted, status, created_at, updated_at
                )
                VALUES (%s, %s, %s, 1, %s, %s, %s, 'EDITING', %s, %s)
                RETURNING draft_version
                """,
                (seat_id, exp["id"], user_id, new_mode, enc_orig, enc_wish, now, now),
            ).fetchone()
            assert row is not None
            return {"seat_id": seat_id, "draft_version": int(row["draft_version"]), "shares_invalidated": False,"analysis_valid":False,"revisit_valid":False}

        if draft["status"] != "EDITING":
            raise HTTPException(409, "草稿已关闭，不可修改")

        old_wish = cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish"))
        changed = old_wish != wish_text
        changed_meaning = changed and (exp["product_version"] == 1 or
                                        _without_punctuation(old_wish) != _without_punctuation(wish_text))
        new_version = int(draft["draft_version"]) + (1 if changed else 0)
        new_mode = mode if mode in ("HANDWRITTEN", "AI_GUIDED") else draft["mode"]
        enc_wish = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "current_wish"))
        if original_input is not None:
            enc_orig = cipher.encrypt_text(original_input.strip()[:1000], aad=_draft_aad(seat_id, "original_input"))
        elif draft["original_input_encrypted"]:
            enc_orig = draft["original_input_encrypted"]
        else:
            enc_orig = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "original_input"))

        shares_invalidated = invalidate_active_shares_in_tx(conn, seat_id=seat_id, reason="DRAFT_MODIFIED", now=now) if changed else False

        conn.execute(
            """
            UPDATE wish_drafts
            SET draft_version = %s,
                mode = %s,
                original_input_encrypted = %s,
                current_wish_encrypted = %s,
                tone_adopted = tone_adopted OR %s,
                revisit_question_turn_id = CASE WHEN %s THEN NULL ELSE revisit_question_turn_id END,
                ai_analysis_encrypted = CASE WHEN %s THEN '' ELSE ai_analysis_encrypted END,
                updated_at = %s
            WHERE id = %s
            """,
            (new_version, new_mode, enc_orig, enc_wish, adopt_tone_step is not None, changed_meaning, changed_meaning, now, draft["id"]),
        )
        return {
            "seat_id": seat_id,
            "draft_version": new_version,
            "shares_invalidated": shares_invalidated,
            "analysis_valid": not changed_meaning and bool(draft["ai_analysis_encrypted"]),
            "revisit_valid": not changed_meaning and draft["revisit_question_turn_id"] is not None,
        }


def share_sentence_with_companion(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    author_user_id: int,
    seat_id: int,
    target_user_id: int,
    expected_draft_version: int,
) -> dict[str, Any]:
    if int(author_user_id) == int(target_user_id):
        raise HTTPException(400, "不能分享给自己")

    with pg.transaction("api") as conn:
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None or seat["holder_user_id"] != author_user_id:
            raise HTTPException(403, "无权分享该席位愿望")
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()
        if exp["product_version"] == 2:
            raise HTTPException(403, "本单仅支持本人许愿和邀请双方互赠祝愿")
        _check_write_window(exp, now)

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
        if draft is None or draft["status"] != "EDITING":
            raise HTTPException(400, "请先写下愿望再分享（封存后不可新增分享）")
        if int(draft["draft_version"]) != int(expected_draft_version):
            raise HTTPException(409, "愿望草稿已更新，请重新查看最新内容后再确认分享")

        wish_text = cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
        if not wish_text:
            raise HTTPException(400, "愿望正文为空，请先填写")

        target_seat = conn.execute(
            """
            SELECT id FROM seats
            WHERE experience_id = %s AND holder_user_id = %s AND mode = 'SELF_WRITE' AND status = 'CLAIMED'
            """,
            (exp["id"], target_user_id),
        ).fetchone()
        if target_seat is None:
            raise HTTPException(403, "只能分享给本单购买人或已领取的自填同伴")

        existing = conn.execute(
            """
            SELECT id FROM shared_sentences
            WHERE seat_id = %s AND target_user_id = %s AND draft_version = %s AND status = 'ACTIVE'
            """,
            (seat_id, target_user_id, draft["draft_version"]),
        ).fetchone()
        if existing is not None:
            return {"shared_sentence_id": int(existing["id"]), "draft_version": int(draft["draft_version"]), "idempotent": True}

        enc_sentence = cipher.encrypt_text(wish_text, aad=f"shared_sentences:{seat_id}:{target_user_id}:{draft['draft_version']}:sentence")
        row = conn.execute(
            """
            INSERT INTO shared_sentences (
                experience_id, seat_id, author_user_id, target_user_id,
                draft_version, sentence_encrypted, status, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE', %s, %s)
            RETURNING id
            """,
            (exp["id"], seat_id, author_user_id, target_user_id, draft["draft_version"], enc_sentence, now, now),
        ).fetchone()
        assert row is not None
        return {"shared_sentence_id": int(row["id"]), "draft_version": int(draft["draft_version"]), "idempotent": False}


def list_live_shared_sentences_for_target(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    viewer_user_id: int,
    experience_id: int,
) -> list[dict[str, Any]]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        exp = conn.execute("""SELECT e.paid_at,e.write_deadline_at,o.product_version FROM experiences e JOIN orders o ON o.id=e.order_id WHERE e.id=%s AND EXISTS(
                SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.holder_user_id=%s)""",(experience_id,viewer_user_id)).fetchone()
        if not exp or exp["product_version"] == 2 or not is_within_write_window(exp["paid_at"], now,exp["write_deadline_at"]):
            return []

        rows = conn.execute(
            """
            SELECT ss.*, s.seat_index AS author_seat, s.holder_display_name AS author_name, d.status AS draft_status, d.draft_version AS cur_version
            FROM shared_sentences ss
            JOIN seats s ON s.id = ss.seat_id
            JOIN wish_drafts d ON d.seat_id = ss.seat_id
            WHERE ss.experience_id = %s
              AND ss.target_user_id = %s
              AND ss.status = 'ACTIVE'
              AND d.status = 'EDITING'
              AND d.draft_version = ss.draft_version
            ORDER BY ss.created_at ASC
            """,
            (experience_id, viewer_user_id),
        ).fetchall()

        result: list[dict[str, Any]] = []
        for r in rows:
            sentence = cipher.decrypt_text(
                r["sentence_encrypted"],
                aad=f"shared_sentences:{r['seat_id']}:{r['target_user_id']}:{r['draft_version']}:sentence",
            )
            resp_rows = conn.execute(
                """
                SELECT id, responder_user_id, body_encrypted, created_at
                FROM shared_responses
                WHERE shared_sentence_id = %s AND status = 'ACTIVE'
                ORDER BY created_at ASC, id ASC LIMIT 51
                """,
                (r["id"],),
            ).fetchall()
            responses = [
                {
                    "response_id": int(rr["id"]),
                    "body": cipher.decrypt_text(rr["body_encrypted"], aad=f"shared_responses:{r['id']}:{rr['responder_user_id']}:body"),
                    "created_at": rr["created_at"].isoformat(),
                }
                for rr in resp_rows[:50]
            ]
            result.append(
                {
                    "shared_sentence_id": int(r["id"]),
                    "author_display_name": r["author_name"] or "同伴", "author_seat": int(r["author_seat"]),
                    "sentence": sentence,
                    "responses": responses, "response_limit": 50, "additional_history": len(resp_rows)>50,
                }
            )
        return result


def respond_to_shared_sentence(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    responder_user_id: int,
    shared_sentence_id: int,
    body: str,
) -> dict[str, Any]:
    body = body.strip()
    if not body or len(body) > 500:
        raise HTTPException(400, "回应内容不能为空且不超过 500 字")

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, responder_user_id)
        ss_meta = conn.execute("SELECT seat_id FROM shared_sentences WHERE id = %s", (shared_sentence_id,)).fetchone()
        if ss_meta is None:
            raise HTTPException(404, "分享记录不存在")
        # Lock order: seats -> wish_drafts -> shared_sentences
        conn.execute("SELECT id FROM seats WHERE id = %s FOR SHARE", (ss_meta["seat_id"],))
        draft = conn.execute("SELECT status, draft_version FROM wish_drafts WHERE seat_id = %s FOR SHARE", (ss_meta["seat_id"],)).fetchone()
        ss = conn.execute("SELECT * FROM shared_sentences WHERE id = %s FOR UPDATE", (shared_sentence_id,)).fetchone()
        assert ss is not None
        if int(ss["target_user_id"]) != int(responder_user_id):
            raise HTTPException(403, "仅获准查看的同伴可回应")
        exp = _require_experience(conn, int(ss["experience_id"]))
        now = clock.now_utc()
        if exp["product_version"] == 2:
            raise HTTPException(403, "本单仅支持本人许愿和邀请双方互赠祝愿")
        _check_write_window(exp, now)

        if ss["status"] != "ACTIVE" or draft is None or draft["status"] != "EDITING" or int(draft["draft_version"]) != int(ss["draft_version"]):
            raise HTTPException(409, "对方已封存或改稿，原分享已结束回应")

        # Serialize on the shared sentence held FOR UPDATE above. Existing
        # replies remain available even when a new reply would exceed budget.
        if conn.execute("SELECT count(*) AS n FROM shared_responses WHERE shared_sentence_id=%s",(ss["id"],)).fetchone()["n"]>=50:
            raise HTTPException(429,"这次分享的回应已达上限，已有回应不受影响")
        enc = cipher.encrypt_text(body, aad=f"shared_responses:{ss['id']}:{responder_user_id}:body")
        row = conn.execute(
            """
            INSERT INTO shared_responses (
                shared_sentence_id, experience_id, author_user_id, responder_user_id,
                body_encrypted, status, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s, %s)
            RETURNING id
            """,
            (ss["id"], exp["id"], ss["author_user_id"], responder_user_id, enc, now, now),
        ).fetchone()
        assert row is not None
        return {"response_id": int(row["id"]), "status": "ACTIVE"}


# ---------------- 6. Confirm & Seal ("确认并封存") ----------------


def confirm_seal_wish(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    seat_id: int,
    confirmed_explicitly: bool,
    expected_draft_version: int,
    expected_invite_id: int | None = None,
    expected_reply_version: int | None = None,
    expected_target_ids: list[int] | None = None,
    final_wish_override: str | None = None,
) -> dict[str, Any]:
    """
    Fixes B14, C06/C07, R07:
    - Acquires transaction-level advisory barrier `_acquire_user_privacy_barrier(conn, user_id)` FIRST
      (same barrier as delete_own_private_content, with zero FK KEY SHARE deadlock risk).
    - Validates `expected_draft_version` in the same transaction under `wish_drafts FOR UPDATE` so
      cross-device / AI concurrent edits NEVER get silently sealed without re-confirmation (409).
    - Uses distinct per-field AADs on every encrypted column.
    """
    if not confirmed_explicitly:
        raise HTTPException(400, "须本人明确点击「确认并封存」后才能生效")

    with pg.transaction("api") as conn:
        # Fix C06/C07: advisory user barrier BEFORE seats lock (no FK KEY SHARE deadlock!)
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        if seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
            raise HTTPException(403, "无权封存该席位")
        exp = _require_experience(conn, int(seat["experience_id"]))
        now = clock.now_utc()

        existing_seal = conn.execute("SELECT * FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone()
        if existing_seal is not None:
            return {
                "sealed_wish_id": int(existing_seal["id"]),
                "ticket_no": existing_seal["ticket_no"],
                "unlock_date": existing_seal["unlock_date"].isoformat(),
                "remaining_days_at_seal": int(existing_seal["remaining_days_at_seal"]),
                "blessing_card_token": existing_seal["blessing_card_token"],
                "idempotent": True,
            }

        _require_joint_wish_possible(conn,seat_id,user_id)
        _check_write_window(exp, now)

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
        if draft is None or draft["status"] != "EDITING":
            raise HTTPException(400, "请先填写愿望内容")
        if int(draft["draft_version"]) != int(expected_draft_version):
            raise HTTPException(409, "愿望草稿已更新，请重新查看最新内容后再确认封存")

        now = clock.now_utc()
        _check_write_window(exp, now)
        if exp["product_version"] == 2:
            if not _may_finish_wish(conn, seat_id):
                raise HTTPException(409, "请先让 AI 帮你梳理当前愿望，再核对封存")
            if expected_target_ids or final_wish_override is not None:
                raise HTTPException(409, "请先保存正文再确认，仅本人可读")
            if seat["role"] == "COMPANION":
                _activate_letters(conn, cipher, seat, exp, draft, expected_invite_id, expected_reply_version, now)
        cur_saved = cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
        wish_text = final_wish_override.strip() if final_wish_override is not None else cur_saved
        if not wish_text or len(wish_text) > 500:
            raise HTTPException(400, "愿望正文不能为空且不超过 500 字")

        if expected_target_ids is not None:
            actual = {int(row["target_user_id"]) for row in conn.execute(
                "SELECT target_user_id FROM shared_sentences WHERE seat_id = %s AND draft_version = %s AND status = 'ACTIVE'",
                (seat_id, expected_draft_version))} if wish_text == cur_saved else set()
            if actual != set(expected_target_ids):
                raise HTTPException(409, "分享对象已变更，请重新打开核对")
        effective_version = int(draft["draft_version"])
        if final_wish_override is not None and wish_text != cur_saved:
            effective_version += 1
            invalidate_active_shares_in_tx(conn, seat_id=seat_id, reason="MODIFIED_AT_SEAL", now=now)

        turns = conn.execute("SELECT * FROM ai_turns WHERE seat_id = %s ORDER BY step_no ASC", (seat_id,)).fetchall()
        qa_history: list[dict[str, Any]] = []
        for t in turns:
            t_text = cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content")
            qa_history.append({"id": int(t["id"]), "step_no": int(t["step_no"]), "role": guide_turn_role(cipher, seat_id, t), "content": t_text})

        pairs = answered_pairs(qa_history)
        preferred = draft["revisit_question_turn_id"]
        revisit_q, revisit_a = "", ""
        if pairs and wish_text == cur_saved:
            # A manual rewrite can change the topic entirely. Do not infer
            # that the model's previously chosen question still applies.
            # During exploration, use an actual reply only if it is the exact
            # text the writer leaves; never pair a draft with feedback.
            if preferred is None and not draft["ai_candidate_encrypted"]:
                preferred = next((i for i, _, answer in reversed(pairs) if wish_text == answer.strip()), None)
            for answer_id, question, answer in pairs:
                if answer_id == preferred:
                    revisit_q, revisit_a = question, answer
                    break

        conn.execute(
            """
            UPDATE shared_sentences
            SET status = 'LOCKED', updated_at = %s
            WHERE seat_id = %s AND draft_version = %s AND status = 'ACTIVE'
            """,
            (now, seat_id, effective_version),
        )
        conn.execute(
            """
            UPDATE shared_responses
            SET status = 'LOCKED', updated_at = %s
            WHERE shared_sentence_id IN (
                SELECT id FROM shared_sentences WHERE seat_id = %s AND status = 'LOCKED'
            ) AND status = 'ACTIVE'
            """,
            (now, seat_id),
        )
        conn.execute(
            """
            UPDATE shared_sentences
            SET status = 'INVALIDATED', invalidated_reason = 'SUPERSEDED_AT_SEAL', updated_at = %s
            WHERE seat_id = %s AND status = 'ACTIVE'
            """,
            (now, seat_id),
        )

        conn.execute(
            "UPDATE wish_drafts SET status = 'SEALED', unsent_encrypted='', reply_encrypted='', draft_version = %s, updated_at = %s WHERE id = %s",
            (effective_version, now, draft["id"]),
        )

        orig_text = cipher.decrypt_text(draft["original_input_encrypted"], aad=_draft_aad(seat_id, "original_input")) or wish_text
        ai_analysis = cipher.decrypt_text(draft["ai_analysis_encrypted"], aad=_draft_aad(seat_id, "ai_analysis")) if wish_text == cur_saved else ""
        ai_assisted = bool(draft["tone_adopted"]) or any(t["role"] in ("AI_ASK", "AI_DRAFT") and t["content"] for t in qa_history) or (
            draft["mode"] == "AI_GUIDED" and bool(ai_analysis or (wish_text == cur_saved and draft["ai_candidate_encrypted"]))
        )

        # A new joint wish keeps only the agreed final text and, if still valid,
        # the one anniversary comparison. Do not archive the whole conversation.
        if exp["product_version"] == 2:
            orig_text, qa_history, ai_analysis = "", [], ""
        blessing_token = "bls_" + secrets.token_urlsafe(20) if exp["product_version"] == 1 else None
        rem_days = remaining_days_to_unlock(exp["unlock_date"], now)

        for attempt in range(4):
            ticket_no = _gen_ticket_no(now)
            try:
                with conn.transaction():
                    sealed = conn.execute(
                        """
                        INSERT INTO sealed_wishes (
                            seat_id, experience_id, owner_user_id, ticket_no, blessing_card_token,
                            mode, original_input_encrypted, qa_history_encrypted, ai_analysis_encrypted,
                            revisit_question_encrypted, revisit_old_answer_encrypted, final_wish_encrypted,
                            ai_assisted_label, confirmed_by_user_id, sealed_at, unlock_date,
                            remaining_days_at_seal, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            seat_id,
                            exp["id"],
                            user_id,
                            ticket_no,
                            blessing_token,
                            draft["mode"],
                            cipher.encrypt_text(orig_text, aad=_seal_aad(seat_id, user_id, "original_input")) if orig_text else "",
                            cipher.encrypt_json(qa_history, aad=_seal_aad(seat_id, user_id, "qa_history")) if qa_history else "",
                            cipher.encrypt_text(ai_analysis, aad=_seal_aad(seat_id, user_id, "ai_analysis")) if ai_analysis else "",
                            cipher.encrypt_text(revisit_q, aad=_seal_aad(seat_id, user_id, "revisit_q")) if revisit_q else "",
                            cipher.encrypt_text(revisit_a, aad=_seal_aad(seat_id, user_id, "revisit_a")) if revisit_a else "",
                            cipher.encrypt_text(wish_text, aad=_seal_aad(seat_id, user_id, "final_wish")),
                            ai_assisted,
                            user_id,
                            now,
                            exp["unlock_date"],
                            rem_days,
                            now,
                        ),
                    ).fetchone()
                break
            except psycopg.errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "sealed_wishes_ticket_no_key" or attempt == 3:
                    raise

        if sealed is None:
            raise RuntimeError('SEALED_WISH_INSERT_NO_RESULT')

        if exp["product_version"] == 2:
            # Same transaction, locked owner and draft, only after a successful
            # seal. Keep request identifiers and usage accounting intact.
            conn.execute(
                '''UPDATE ai_turns SET content_encrypted='', options_encrypted='', metadata_encrypted=''
                   WHERE seat_id=%s AND draft_id=%s''',
                (seat_id, draft["id"]),
            )
            conn.execute(
                '''UPDATE wish_drafts SET original_input_encrypted='', current_wish_encrypted='',
                   ai_analysis_encrypted='', ai_candidate_encrypted='', slots_encrypted=''
                   WHERE id=%s AND seat_id=%s AND owner_user_id=%s AND status='SEALED' ''',
                (draft["id"], seat_id, user_id),
            )

        return {
            "sealed_wish_id": int(sealed["id"]),
            "ticket_no": ticket_no,
            "unlock_date": exp["unlock_date"].isoformat(),
            "remaining_days_at_seal": rem_days,
            "blessing_card_token": blessing_token,
            "idempotent": False,
        }


# ---------------- 7. Free Blessings ("免费祝福卡") ----------------


def preview_blessing_card(
    pg: PgDatabase,
    clock: Clock,
    *,
    blessing_card_token: str,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        sw = conn.execute(
            """
            SELECT sw.id, sw.unlock_date, sw.deleted_by_owner, s.holder_display_name
            FROM sealed_wishes sw
            JOIN seats s ON s.id = sw.seat_id
            WHERE sw.blessing_card_token = %s
            """,
            (blessing_card_token.strip(),),
        ).fetchone()
        if sw is None or sw["deleted_by_owner"]:
            return {"status": "INVALID", "reason": "祝福卡链接无效"}
        if is_unlocked(sw["unlock_date"], now):
            return {
                "status": "CLOSED_AT_UNLOCK",
                "recipient_display_name": sw["holder_display_name"] or "朋友",
                "unlock_date": sw["unlock_date"].isoformat(),
                "reason": "已到开封日零点，祝福收集已截止",
            }
        return {
            "status": "OPEN",
            "recipient_display_name": sw["holder_display_name"] or "朋友",
            "unlock_date": sw["unlock_date"].isoformat(),
            "notice": "免费为朋友写一句祝福，封存后将在开封日零点逐份拆开。",
        }


def submit_free_blessing(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    blessing_card_token: str,
    author_user_id: int,
    author_display_name: str,
    body: str,
    confirmed_recipient: bool,
) -> dict[str, Any]:
    if not confirmed_recipient:
        raise HTTPException(400, "请先确认收件人后再提交祝福")
    body = body.strip()
    if not body or len(body) > 500:
        raise HTTPException(400, "祝福正文不能为空且不超过 500 字")

    now = clock.now_utc()
    with pg.transaction("api") as conn:
        _serialize_submission(conn, "blessing", author_user_id)
        sw = conn.execute(
            "SELECT * FROM sealed_wishes WHERE blessing_card_token = %s FOR NO KEY UPDATE",
            (blessing_card_token.strip(),),
        ).fetchone()
        if sw is None or sw["deleted_by_owner"]:
            raise HTTPException(404, "祝福卡不存在")
        if is_unlocked(sw["unlock_date"], now):
            raise HTTPException(403, "开封日零点已到，已停止收集新的免费祝福")
        if int(sw["owner_user_id"]) == int(author_user_id):
            raise HTTPException(400, "请把祝福卡发给朋友为你写祝福")

        previous = conn.execute("""SELECT id FROM free_blessings
            WHERE sealed_wish_id=%s AND author_user_id=%s ORDER BY id LIMIT 1""",
            (sw["id"], author_user_id)).fetchone()
        receipt = {"unlock_date": sw["unlock_date"].isoformat(),
                   "remaining_days": remaining_days_to_unlock(sw["unlock_date"], now), "status": "SEALED"}
        if previous:
            return {"blessing_id": int(previous["id"]), **receipt}
        since = now - timedelta(hours=24)
        recent = conn.execute("""SELECT
            (SELECT count(*) FROM free_blessings WHERE author_user_id=%s AND created_at>%s) AS by_user,
            (SELECT count(*) FROM free_blessings WHERE sealed_wish_id=%s AND created_at>%s) AS by_wish""",
            (author_user_id, since, sw["id"], since)).fetchone()
        if recent["by_user"] >= 20 or recent["by_wish"] >= 50:
            raise HTTPException(429, "今天的祝福提交较多，请稍后再试")

        enc = cipher.encrypt_text(body, aad=f"free_blessings:{sw['id']}:{author_user_id}:body")
        row = conn.execute(
            """
            INSERT INTO free_blessings (
                sealed_wish_id, experience_id, recipient_user_id,
                author_user_id, author_display_name, body_encrypted,
                unlock_date, confirmed_at, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                sw["id"],
                sw["experience_id"],
                sw["owner_user_id"],
                author_user_id,
                author_display_name.strip()[:40] or "朋友",
                enc,
                sw["unlock_date"],
                now,
                now,
            ),
        ).fetchone()
        assert row is not None
        return {"blessing_id": int(row["id"]), **receipt}


# ---------------- 8. My Wishes Retrieval, Opening & Outcomes ----------------


def require_participant_experience(conn, experience_id: int, user_id: int, *, opening: bool = False):
    """Select a date only for its owner/participant. A public blessing author is not a member."""
    other_rights = """OR EXISTS (SELECT 1 FROM shared_sentences t WHERE t.experience_id=e.id
                    AND t.status='LOCKED' AND (t.author_user_id=%(u)s OR t.target_user_id=%(u)s))
                  OR EXISTS (SELECT 1 FROM free_blessings f WHERE f.experience_id=e.id AND f.recipient_user_id=%(u)s)
                  OR EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.experience_id=e.id
                    AND NOT w.deleted_by_owner AND w.owner_user_id=%(u)s)
                  OR EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                    AND n.status='BOUND' AND n.sender_user_id=%(u)s)
                  OR EXISTS (SELECT 1 FROM gifted_wishes g WHERE g.experience_id=e.id AND g.author_user_id=%(u)s)
                  """ if opening else ""
    row = conn.execute("""SELECT e.id,e.unlock_date,e.paid_at,e.write_deadline_at,o.product_version FROM experiences e JOIN orders o ON o.id=e.order_id WHERE e.id=%(e)s
           AND (e.buyer_user_id=%(u)s
             OR EXISTS (SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.holder_user_id=%(u)s)
             OR EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                   AND n.status='BOUND' AND n.recipient_user_id=%(u)s)
             OR EXISTS (SELECT 1 FROM gifted_wishes g WHERE g.experience_id=e.id AND g.recipient_user_id=%(u)s)
           """ + other_rights + ")", {"e": experience_id, "u": user_id}).fetchone()
    if row is None:
        raise HTTPException(404, "没有可访问的体验")
    return row


# Both the archive capability and actual PNG use these scoped facts. A
# numbered commemorative ticket is separate and remains post-seal only.
_RETURN_CARD_CONTENT = """(
      EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id AND n.status='BOUND'
        AND (n.sender_user_id=%(u)s OR n.recipient_user_id=%(u)s))
      OR EXISTS (SELECT 1 FROM gifted_wishes g WHERE g.experience_id=e.id AND g.body_encrypted<>''
        AND (g.recipient_user_id=%(u)s OR g.author_user_id=%(u)s))
      OR EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.experience_id=e.id AND w.owner_user_id=%(u)s AND NOT w.deleted_by_owner)
      OR EXISTS (SELECT 1 FROM shared_sentences t WHERE t.experience_id=e.id AND t.status='LOCKED'
        AND (t.author_user_id=%(u)s OR t.target_user_id=%(u)s))
)"""
_RETURN_CARD_ACCESS = f"""(e.buyer_user_id=%(u)s
      OR EXISTS(SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.holder_user_id=%(u)s AND s.status='CLAIMED')
      OR {_RETURN_CARD_CONTENT})"""


def _return_card_access(version_sql):
    # Only hardcoded column references, no request data. One predicate for
    # both what the archive offers and what the PNG endpoint authorizes.
    return f"""({_RETURN_CARD_CONTENT} OR
        ({version_sql}=1 AND {_RETURN_CARD_ACCESS}) OR
        ({version_sql}=2 AND e.paid_at <= %(now)s::timestamptz + interval '60 seconds'
         AND e.write_deadline_at > %(now)s AND EXISTS (
           SELECT 1 FROM seats rs WHERE rs.experience_id=e.id AND rs.holder_user_id=%(u)s
             AND rs.mode='SELF_WRITE' AND rs.status='CLAIMED')))"""


def can_save_return_card(conn, experience_id: int, user_id: int, now: datetime | None = None, *, reminder: bool = False) -> bool:
    """A saved home entry does not confer permission to create reminder cards."""
    access = _RETURN_CARD_CONTENT if reminder else _return_card_access("o.product_version")
    return bool(conn.execute(f"""SELECT 1 FROM experiences e JOIN orders o ON o.id=e.order_id
                            WHERE e.id=%(exp)s AND {access}""",
                             {"exp": experience_id, "u": user_id, "now": now}).fetchone())


def _can_delete_all_private_content(conn, user_id: int) -> bool:
    """The archive page and the mutation share the same account-wide eligibility rule."""
    return conn.execute("""SELECT 1 FROM seats s JOIN experiences e ON e.id=s.experience_id
        JOIN orders o ON o.id=e.order_id
        WHERE s.holder_user_id=%s AND o.product_version=2 LIMIT 1""", (user_id,)).fetchone() is None


def list_my_wishes(
    pg: PgDatabase,
    clock: Clock,
    *,
    user_id: int, offset: int = 0, limit: int = 40, experience_id: int | None = None,
    purchase: str | None = None,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        member = {"u": user_id, "now": now, "id": experience_id, "limit": limit+1, "offset": offset,
                  "purchase": purchase, "today": now.astimezone(BJ_TZ).date()}
        # Prioritize active writing, then opening day. The same order applies before and after LIMIT.
        priority = """CASE WHEN e.write_deadline_at>%(now)s AND EXISTS (
            SELECT 1 FROM seats t WHERE t.experience_id=e.id AND t.holder_user_id=%(u)s
              AND t.mode='SELF_WRITE' AND t.status='CLAIMED'
              AND NOT EXISTS(SELECT 1 FROM sealed_wishes w WHERE w.seat_id=t.id)) THEN 0
            WHEN e.unlock_date<=%(today)s THEN 1 ELSE 2 END""" if purchase else "NULL::int"
        pending = []
        if purchase in ("all","own") and not offset and not experience_id:
            pending = conn.execute("""SELECT out_trade_no,amount_fen,pay_status FROM orders
                WHERE buyer_user_id=%s AND pay_status IN ('UNPAID','ANOMALY_REVIEW')
                ORDER BY created_at DESC,id DESC LIMIT 3""", (user_id,)).fetchall()
        exps = conn.execute(
            f"""WITH reachable AS (
                SELECT id AS experience_id FROM experiences WHERE buyer_user_id=%(u)s
                UNION SELECT experience_id FROM seats WHERE holder_user_id=%(u)s
                UNION SELECT experience_id FROM sealed_notes WHERE (recipient_user_id=%(u)s OR sender_user_id=%(u)s) AND status='BOUND'
                UNION SELECT experience_id FROM gifted_wishes WHERE (recipient_user_id=%(u)s OR author_user_id=%(u)s) AND body_encrypted<>''
                UNION SELECT experience_id FROM shared_sentences WHERE (target_user_id=%(u)s OR author_user_id=%(u)s) AND status IN ('ACTIVE','LOCKED')
                UNION SELECT experience_id FROM free_blessings WHERE recipient_user_id=%(u)s
            ), page AS (
                SELECT e.*,o.product_version,{priority} AS priority FROM experiences e JOIN orders o ON o.id=e.order_id JOIN reachable r ON r.experience_id=e.id
                WHERE (%(id)s::bigint IS NULL OR e.id=%(id)s)
                  AND (coalesce(%(purchase)s::text,'all')='all' OR (e.buyer_user_id=%(u)s)=(%(purchase)s='own'))
                ORDER BY priority,e.unlock_date DESC,e.created_at DESC,e.id DESC LIMIT %(limit)s OFFSET %(offset)s
            ) SELECT e.*,s.id AS my_seat, sw.id AS my_seal, sw.deleted_by_owner,sw.ticket_no,sw.blessing_card_token,
                EXISTS(SELECT 1 FROM wish_openings w WHERE w.sealed_wish_id=sw.id AND w.owner_user_id=%(u)s) AS wish_opened,
                (SELECT count(*) FROM free_blessings fb WHERE fb.sealed_wish_id=sw.id AND NOT sw.deleted_by_owner) AS blessings,
                (SELECT count(*) FROM sealed_notes n WHERE n.experience_id=e.id AND n.recipient_user_id=%(u)s AND n.status='BOUND') AS notes,
                (SELECT count(*) FROM sealed_notes n WHERE n.experience_id=e.id AND n.recipient_user_id=%(u)s AND n.status='BOUND' AND n.first_read_at IS NULL) AS unread_letters,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='AVAILABLE') AS available_count,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='INVITED') AS awaiting,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='CLAIMED') AS claimed,
                (SELECT count(*) FROM gifted_wishes g WHERE g.experience_id=e.id AND g.recipient_user_id=%(u)s AND g.body_encrypted<>'') AS gifts,
                (SELECT count(*) FROM gifted_wishes g WHERE g.experience_id=e.id AND g.author_user_id=%(u)s AND g.body_encrypted<>'') AS sent_gifts,
                (SELECT count(*) FROM shared_sentences ss WHERE ss.experience_id=e.id AND (ss.author_user_id=%(u)s OR ss.target_user_id=%(u)s) AND ss.status='LOCKED') AS locked,
                (SELECT d.request_no FROM deletion_requests d WHERE d.experience_id=e.id AND d.user_id=%(u)s ORDER BY d.id DESC LIMIT 1) AS deletion_request_no,
                (SELECT d.status FROM deletion_requests d WHERE d.experience_id=e.id AND d.user_id=%(u)s ORDER BY d.id DESC LIMIT 1) AS deletion_request_status,
                sub.status AS reminder_status,
                CASE WHEN sub.status='FAILED_FINAL' THEN CASE
                    WHEN sub.last_error IN ('PROVIDER_REPORTED_FAIL','LATE_PROVIDER_REPORTED_FAIL','REMINDER_SEND_FAILED')
                        THEN 'FAILED' ELSE 'UNCONFIRMED' END END AS reminder_terminal,
                {_return_card_access("e.product_version")} AS return_card,
                {_RETURN_CARD_CONTENT} AS reminder_card
              FROM page e LEFT JOIN seats s ON s.experience_id=e.id AND s.holder_user_id=%(u)s AND s.mode='SELF_WRITE'
              LEFT JOIN sealed_wishes sw ON sw.seat_id=s.id
              LEFT JOIN sms_subscriptions sub ON sub.experience_id=e.id AND sub.user_id=%(u)s
                  AND sub.purpose='UNLOCK_REMINDER' AND sub.unlock_date=e.unlock_date
              ORDER BY e.priority,e.unlock_date DESC,e.created_at DESC,e.id DESC""",member
        ).fetchall()
        ids=[row["id"] for row in exps[:limit] if row["product_version"] == 1 and row["my_seat"] and now<row["write_deadline_at"]]
        comp_rows=conn.execute("""SELECT experience_id,holder_user_id,seat_index,role,holder_display_name FROM seats
             WHERE experience_id=ANY(%s) AND mode='SELF_WRITE' AND status='CLAIMED'
                 AND holder_user_id<>%s ORDER BY experience_id,seat_index""",(ids,user_id)).fetchall() if ids else []
        companions={}
        for row in comp_rows:
            companions.setdefault(row["experience_id"],[]).append({
                "user_id":int(row["holder_user_id"]),"seat_index":int(row["seat_index"]),
                "display_name":row["holder_display_name"] or ("发起人" if row["role"]=="BUYER" else f"同伴 {row['seat_index']}"),
            })

        items: list[dict[str, Any]] = []
        for exp in exps[:limit]:
            eid = int(exp["id"])
            unlocked = is_unlocked(exp["unlock_date"], now)
            write_active = is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"])
            my_seat = exp["my_seat"]
            my_seal = exp if exp["my_seal"] is not None else None
            blessing_count=exp["blessings"]
            received_notes_count=exp["notes"]
            received_gifts_count=exp["gifts"]
            authored_gifts_count=exp["sent_gifts"]
            locked_shares_count=exp["locked"]
            items.append(
                {
                    "experience_id": eid,
                    "product_version": exp["product_version"],
                    "experience_no": exp["experience_no"],
                    **({"awaiting_count": exp["awaiting"] if write_active else 0,
                        "claimed_count": exp["claimed"]} if exp["buyer_user_id"]==user_id and exp["product_version"]==2 else {}),
                    "is_buyer": int(exp["buyer_user_id"]) == int(user_id),
                    "unlock_date": exp["unlock_date"].isoformat(),
                    "is_unlocked": unlocked,
                    "remaining_days": remaining_days_to_unlock(exp["unlock_date"], now),
                    "write_deadline_at": exp["write_deadline_at"].isoformat(),
                    "write_window_active": write_active,
                    "my_seat_id": int(my_seat) if my_seat else None,
                    "my_wish_status": (
                        ("DELETED" if my_seal["deleted_by_owner"] else "SEALED")
                        if my_seal is not None
                        else ("EDITING" if (my_seat is not None and write_active) else ("EXPIRED" if my_seat is not None else "NONE"))
                    ),
                    "sealed_wish_id": int(my_seal["my_seal"]) if my_seal and not my_seal["deleted_by_owner"] else None,
                    "wish_opened": bool(my_seal and not my_seal["deleted_by_owner"] and my_seal["wish_opened"]),
                    "ticket_no": my_seal["ticket_no"] if my_seal and not my_seal["deleted_by_owner"] else None,
                    "blessing_card_token": my_seal["blessing_card_token"] if (my_seal and not my_seal["deleted_by_owner"] and not unlocked) else None,
                    "blessing_count": blessing_count,
                    "deletion_request_no": exp["deletion_request_no"], "deletion_request_status":exp["deletion_request_status"],
                    "received_notes_count": received_notes_count,
                    "unread_letters": exp["unread_letters"] if unlocked and exp["product_version"] == 2 else 0,
                    "available_count": exp["available_count"] if write_active and user_id == exp["buyer_user_id"] else 0,
                    "received_gifts_count": received_gifts_count,
                    "authored_gifts_count": authored_gifts_count,
                    "locked_shares_count": locked_shares_count,
                    "can_save_return_card": bool(exp["return_card"]),
                    "can_share_reminder_card": exp["reminder_card"],
                    "sms_reminder_status": exp["reminder_status"] or "NOT_SUBSCRIBED",
                    "sms_reminder_terminal": exp["reminder_terminal"],
                    "companions_for_notes": companions.get(eid,[]),
                    "has_unlockable_content": bool(
                        (my_seal is not None and not my_seal["deleted_by_owner"])
                        or received_notes_count > 0
                        or received_gifts_count > 0
                        or authored_gifts_count > 0
                        or locked_shares_count > 0
                    ),
                }
            )
        return {"items": items, "next_offset": offset+limit if len(exps)>limit else None,
                **({"pending_orders":pending} if purchase else {}),
                "can_delete_all_private_content": _can_delete_all_private_content(conn, user_id)}


def open_my_wish(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    sealed_wish_id: int,
    revisit_action: str | None = None,
    revisit_new_answer: str = "",
) -> dict[str, Any]:
    """Fixes C07 & I06: acquires user privacy barrier AND uses atomic ON CONFLICT DO NOTHING for concurrent first open."""
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        sw = conn.execute("SELECT * FROM sealed_wishes WHERE id = %s AND owner_user_id = %s FOR SHARE", (sealed_wish_id, user_id)).fetchone()
        if sw is None or sw["deleted_by_owner"]:
            raise HTTPException(404, "愿望记录不存在或已删除")
        if not is_unlocked(sw["unlock_date"], now):
            raise HTTPException(403, f"尚未到达开封日（{sw['unlock_date'].isoformat()} 00:00 北京时间），不能提前查看")

        sid = int(sw["seat_id"])
        oid = int(sw["owner_user_id"])
        revisit_q = cipher.decrypt_text(sw["revisit_question_encrypted"], aad=_seal_aad(sid, oid, "revisit_q"))
        opening = conn.execute("SELECT * FROM wish_openings WHERE sealed_wish_id = %s FOR UPDATE", (sealed_wish_id,)).fetchone()

        first_open = False
        if opening is None:
            if revisit_q:
                if revisit_action is None:
                    return {
                        "stage": "REVISIT_QUESTION",
                        "sealed_wish_id": sealed_wish_id,
                        "sealed_at": sw["sealed_at"].isoformat(),
                        "unlock_date": sw["unlock_date"].isoformat(),
                        "revisit_question": revisit_q,
                    }
                if revisit_action not in ("ANSWER", "SKIP"):
                    raise HTTPException(400, "revisit_action 仅支持 ANSWER 或 SKIP")
                if len(revisit_new_answer.strip()) > 500 and _require_experience(conn, sw["experience_id"])["product_version"] == 2:
                    raise HTTPException(400, "重答最多 500 字")
                ans_text = revisit_new_answer.strip()[:1000]
                if revisit_action == "ANSWER" and not ans_text:
                    raise HTTPException(400, "请填写你现在的回答，或选择跳过")
                enc_new = cipher.encrypt_text(ans_text, aad=f"wish_openings:{sealed_wish_id}:{user_id}:new_answer") if revisit_action == "ANSWER" else ""
                first_open = conn.execute(
                    """
                    INSERT INTO wish_openings (
                        sealed_wish_id, owner_user_id, revisit_status,
                        revisit_new_answer_encrypted, opened_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (sealed_wish_id) DO NOTHING
                    RETURNING sealed_wish_id
                    """,
                    (sealed_wish_id, user_id, "ANSWERED" if revisit_action == "ANSWER" else "SKIPPED", enc_new, now, now),
                ).fetchone() is not None
            else:
                first_open = conn.execute(
                    """
                    INSERT INTO wish_openings (
                        sealed_wish_id, owner_user_id, revisit_status,
                        revisit_new_answer_encrypted, opened_at, updated_at
                    )
                    VALUES (%s, %s, 'NO_QUESTION', '', %s, %s)
                    ON CONFLICT (sealed_wish_id) DO NOTHING
                    RETURNING sealed_wish_id
                    """,
                    (sealed_wish_id, user_id, now, now),
                ).fetchone() is not None
            opening = conn.execute("SELECT * FROM wish_openings WHERE sealed_wish_id = %s", (sealed_wish_id,)).fetchone()
            assert opening is not None

        outcome = conn.execute("SELECT * FROM wish_outcomes WHERE sealed_wish_id = %s", (sealed_wish_id,)).fetchone()
        outcome_data = None
        if outcome is not None:
            outcome_data = {
                "outcome_status": outcome["outcome_status"],
                "reflection": cipher.decrypt_text(outcome["reflection_encrypted"], aad=f"wish_outcomes:{sealed_wish_id}:{user_id}:reflection"),
                "recorded_at": outcome["recorded_at"].isoformat(),
            }

        return {
            "stage": "OPENED",
            "first_open": first_open,
            "sealed_wish_id": sealed_wish_id,
            "experience_id": int(sw["experience_id"]),
            "ticket_no": sw["ticket_no"],
            "unlock_date": sw["unlock_date"].isoformat(),
            "sealed_at": sw["sealed_at"].isoformat(),
            "mode": sw["mode"],
            "ai_assisted_label": bool(sw["ai_assisted_label"]),
            "revisit_status": opening["revisit_status"],
            "revisit_question": revisit_q,
            "revisit_old_answer": cipher.decrypt_text(sw["revisit_old_answer_encrypted"], aad=_seal_aad(sid, oid, "revisit_a")),
            "revisit_new_answer": cipher.decrypt_text(
                opening["revisit_new_answer_encrypted"], aad=f"wish_openings:{sealed_wish_id}:{user_id}:new_answer"
            ),
            "original_input": cipher.decrypt_text(sw["original_input_encrypted"], aad=_seal_aad(sid, oid, "original_input")),
            "qa_history": cipher.decrypt_json(sw["qa_history_encrypted"], default=[], aad=_seal_aad(sid, oid, "qa_history")),
            "ai_analysis": cipher.decrypt_text(sw["ai_analysis_encrypted"], aad=_seal_aad(sid, oid, "ai_analysis")),
            "final_wish": cipher.decrypt_text(sw["final_wish_encrypted"], aad=_seal_aad(sid, oid, "final_wish")),
            "outcome": outcome_data,
        }


def read_letter(pg, cipher, clock, *, experience_id, user_id, note_id):
    with pg.transaction("api") as conn:
        exp = require_participant_experience(conn, experience_id, user_id)
        now = clock.now_utc()
        if exp["product_version"] != 2 or not is_unlocked(exp["unlock_date"], now):
            raise HTTPException(403, "本封信尚不可读")
        row = conn.execute("""UPDATE sealed_notes SET first_read_at=COALESCE(first_read_at,%s)
            WHERE id=%s AND recipient_user_id=%s AND experience_id=%s AND status='BOUND'
            RETURNING sender_user_id,body_encrypted,first_read_at,attached_invite_id""", (now,note_id,user_id,experience_id)).fetchone()
        if not row:
            raise HTTPException(404, "没有这封来信")
        # Both directions share the original invitation. Only the actual
        # reader of this particular letter receives their own salutation.
        address = conn.execute("""
            SELECT CASE WHEN sender_user_id = %s THEN sender_display_name
                        WHEN claimed_by_user_id = %s THEN recipient_label END AS recipient
              FROM seat_invites
             WHERE id = %s AND experience_id = %s AND status = 'CLAIMED'
        """, (user_id, user_id, row["attached_invite_id"], experience_id)).fetchone()
        return {"note_id": note_id, "first_read_at": row["first_read_at"].isoformat(),
                "recipient_label": address["recipient"] if address else None,
                "body": cipher.decrypt_text(row["body_encrypted"],
                    aad=f"sealed_notes:{experience_id}:{row['sender_user_id']}:{user_id}:body")}


def _open_response(row,sentence_id,user_id,cipher):
    return {"response_id":int(row["id"]), "is_mine":row["responder_user_id"]==user_id,
            "body":cipher.decrypt_text(row["body_encrypted"],aad=f"shared_responses:{sentence_id}:{row['responder_user_id']}:body"),
            "created_at":row["created_at"].isoformat()}


def open_response_page(pg,cipher,clock,*,user_id,experience_id,sentence_id,after):
    """Cursor is an existing locked response to this same authorized, opened sentence."""
    with pg.transaction("api") as conn:
        exp=require_participant_experience(conn,experience_id,user_id,opening=True)
        if not is_unlocked(exp["unlock_date"],clock.now_utc()):
            raise HTTPException(403,"尚未到达开封日")
        if exp["product_version"] != 1:
            raise HTTPException(404,"未找到这条回应")
        cursor=conn.execute("""SELECT r.created_at,r.id FROM shared_sentences s JOIN shared_responses r
             ON r.shared_sentence_id=s.id AND r.status='LOCKED' WHERE s.experience_id=%s AND s.id=%s
             AND s.status='LOCKED' AND (s.author_user_id=%s OR s.target_user_id=%s) AND r.id=%s""",
             (experience_id,sentence_id,user_id,user_id,after)).fetchone()
        if not cursor:
            raise HTTPException(404,"未找到这条回应")
        rows=conn.execute("""SELECT id,responder_user_id,body_encrypted,created_at FROM shared_responses
             WHERE shared_sentence_id=%s AND status='LOCKED' AND (created_at,id)>(%s,%s)
             ORDER BY created_at,id LIMIT 51""",(sentence_id,cursor["created_at"],cursor["id"])).fetchall()
        return {"responses":[_open_response(r,sentence_id,user_id,cipher) for r in rows[:50]],
                "next_response_after":int(rows[49]["id"]) if len(rows)>50 else None}


def open_experience_items(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    experience_id: int, blessing_after: int=0,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        exp = require_participant_experience(conn, experience_id, user_id, opening=True)
        if not is_unlocked(exp["unlock_date"], now):
            raise HTTPException(403, f"尚未到达开封日（{exp['unlock_date'].isoformat()} 00:00 北京时间），不能提前查看")

        note_rows = conn.execute(
            """
            SELECT * FROM sealed_notes
            WHERE experience_id = %s AND recipient_user_id = %s AND status = 'BOUND'
            ORDER BY confirmed_at ASC
            """,
            (experience_id, user_id),
        ).fetchall()
        if exp["product_version"] == 2:
            return {"experience_id": experience_id, "unlock_date": exp["unlock_date"].isoformat(),
                    "product_version": 2, "sent_notes_status": [], "gifts": [], "shared_sentences": [],
                    "free_blessings": [], "next_blessing_after": None,
                    "received_notes": [{"note_id": n["id"], "invite_id": n["attached_invite_id"],
                                        "sender_display_name": n["sender_display_name"],
                                        "read": n["first_read_at"] is not None} for n in note_rows]}
        received_notes = [
            {
                "note_id": int(n["id"]),
                "sender_display_name": n["sender_display_name"],
                "body": cipher.decrypt_text(
                    n["body_encrypted"],
                    aad=f"sealed_notes:{experience_id}:{n['sender_user_id']}:{n['recipient_user_id']}:body",
                ),
                "confirmed_at": n["confirmed_at"].isoformat(),
            }
            for n in note_rows
        ]

        sent_note_rows = conn.execute(
            """
            SELECT id, status, void_reason, confirmed_at
            FROM sealed_notes
            WHERE experience_id = %s AND sender_user_id = %s
            ORDER BY created_at ASC
            """,
            (experience_id, user_id),
        ).fetchall()
        sent_notes_status = [
            {
                "note_id": int(sn["id"]),
                "status": sn["status"],
                "status_label": ("已送达" if sn["status"] == "BOUND" else "未领取，便笺未送达"),
            }
            for sn in sent_note_rows
        ]

        gift_rows = conn.execute(
            """
            SELECT * FROM gifted_wishes
            WHERE experience_id = %s AND (author_user_id = %s OR recipient_user_id = %s)
              AND body_encrypted <> ''
            ORDER BY sealed_at ASC
            """,
            (experience_id, user_id, user_id),
        ).fetchall()
        gifts = [
            {
                "gift_id": int(g["id"]),
                "role": "AUTHOR" if int(g["author_user_id"]) == int(user_id) else "RECIPIENT",
                "author_display_name": g["author_display_name"],
                "recipient_label": g["recipient_label"],
                "is_bound": g["recipient_user_id"] is not None,
                "body": cipher.decrypt_text(g["body_encrypted"], aad=f"gifted_wishes:{experience_id}:{g['seat_id']}:body"),
                "sealed_at": g["sealed_at"].isoformat(),
            }
            for g in gift_rows
        ]

        ss_rows = conn.execute(
            """
            SELECT ss.*, s.holder_display_name AS author_name
            FROM shared_sentences ss
            JOIN seats s ON s.id = ss.seat_id
            WHERE ss.experience_id = %s
              AND ss.status = 'LOCKED'
              AND (ss.author_user_id = %s OR ss.target_user_id = %s)
            ORDER BY ss.created_at ASC
            """,
            (experience_id, user_id, user_id),
        ).fetchall()
        response_map={}
        if ss_rows:
            for response in conn.execute("""SELECT r.* FROM unnest(%s::bigint[]) AS p(id)
                 CROSS JOIN LATERAL (SELECT id,shared_sentence_id,responder_user_id,body_encrypted,created_at
                     FROM shared_responses WHERE shared_sentence_id=p.id AND status='LOCKED'
                     ORDER BY created_at,id LIMIT 51) AS r
                 ORDER BY r.shared_sentence_id,r.created_at,r.id""",([ss["id"] for ss in ss_rows],)):
                response_map.setdefault(response["shared_sentence_id"],[]).append(response)
        shared_items: list[dict[str, Any]] = []
        for ss in ss_rows:
            sentence = cipher.decrypt_text(
                ss["sentence_encrypted"],
                aad=f"shared_sentences:{ss['seat_id']}:{ss['target_user_id']}:{ss['draft_version']}:sentence",
            )
            r_rows = response_map.get(ss["id"], [])
            responses = [_open_response(rr,ss["id"],user_id,cipher) for rr in r_rows[:50]]
            shared_items.append(
                {
                    "shared_sentence_id": int(ss["id"]),
                    "role": "AUTHOR" if int(ss["author_user_id"]) == int(user_id) else "TARGET",
                    "author_display_name": ss["author_name"] or "同伴",
                    "sentence": sentence,
                    "responses": responses,"next_response_after":responses[-1]["response_id"] if len(r_rows)>50 else None,
                }
            )

        blessing_rows = conn.execute(
            """
            SELECT * FROM free_blessings
            WHERE experience_id = %s AND recipient_user_id = %s AND id>%s
            ORDER BY id LIMIT 31
            """,
            (experience_id, user_id,blessing_after),
        ).fetchall()
        blessings = [
            {
                "blessing_id": int(b["id"]),
                "author_display_name": b["author_display_name"],
                "body": cipher.decrypt_text(b["body_encrypted"], aad=f"free_blessings:{b['sealed_wish_id']}:{b['author_user_id']}:body"),
                "confirmed_at": b["confirmed_at"].isoformat(),
            }
            for b in blessing_rows[:30]
        ]

        return {
            "experience_id": experience_id,
            "unlock_date": exp["unlock_date"].isoformat(),
            "received_notes": received_notes,
            "sent_notes_status": sent_notes_status,
            "gifts": gifts,
            "shared_sentences": shared_items,
            "free_blessings": blessings,
            "next_blessing_after":blessings[-1]["blessing_id"] if len(blessing_rows)>30 else None,
        }


def record_wish_outcome(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    sealed_wish_id: int,
    outcome_status: str,
    reflection: str = "",
) -> dict[str, Any]:
    if outcome_status not in OUTCOME_STATUSES:
        raise HTTPException(400, "结局选项无效")
    reflection = reflection.strip()[:1000]
    now = clock.now_utc()

    with pg.transaction("api") as conn:
        # Fix C07: serialize outcome writes against delete_own_private_content!
        _acquire_user_privacy_barrier(conn, user_id)
        sw = conn.execute("SELECT * FROM sealed_wishes WHERE id = %s FOR SHARE", (sealed_wish_id,)).fetchone()
        if sw is None or sw["deleted_by_owner"]:
            raise HTTPException(404, "愿望不存在")
        if int(sw["owner_user_id"]) != int(user_id):
            raise HTTPException(403, "仅本人可记录愿望结局")
        if not is_unlocked(sw["unlock_date"], now):
            raise HTTPException(403, "尚未到达开封日，无法记录结局")

        if _require_experience(conn, sw["experience_id"])["product_version"] == 2:
            if len(reflection) > 300:
                raise HTTPException(400, "后来记录最多 300 字")
            if not conn.execute("SELECT 1 FROM wish_openings WHERE sealed_wish_id=%s AND owner_user_id=%s",
                                (sealed_wish_id,user_id)).fetchone():
                raise HTTPException(409, "请先打开本人的愿望")
        enc_refl = cipher.encrypt_text(reflection, aad=f"wish_outcomes:{sealed_wish_id}:{user_id}:reflection")
        conn.execute(
            """
            INSERT INTO wish_outcomes (
                sealed_wish_id, owner_user_id, outcome_status, reflection_encrypted,
                recorded_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (sealed_wish_id) DO UPDATE
            SET outcome_status = EXCLUDED.outcome_status,
                reflection_encrypted = EXCLUDED.reflection_encrypted,
                updated_at = EXCLUDED.updated_at
            """,
            (sealed_wish_id, user_id, outcome_status, enc_refl, now, now),
        )
        return {
            "sealed_wish_id": sealed_wish_id,
            "outcome_status": outcome_status,
            "reflection": reflection,
            "visibility": "OWNER_ONLY",
        }


# ---------------- 9. Cleanup, Content Reports & Private Content Deletion ----------------


def cleanup_expired_experience(pg: PgDatabase, clock: Clock, *, experience_id: int) -> dict[str, int | datetime]:
    """
    Fix B06: Strictly lock seats (ORDER BY id ASC FOR UPDATE) FIRST before touching
    seat_invites, sealed_notes, shared_sentences, or wish_drafts — eliminates deadlock with confirm_claim_invite!
    """
    now = clock.now_utc()
    with pg.transaction("worker") as conn:
        exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (experience_id,)).fetchone()
        if exp is None:
            return {"purged_drafts": 0, "expired_invites": 0, "voided_notes": 0, "invalidated_shares": 0}
        if now < exp["write_deadline_at"]:
            return {"retry_at": exp["write_deadline_at"]}

        # Global lock order: seats (ascending id) -> seat_invites -> sealed_notes -> wish_drafts
        conn.execute("SELECT id FROM seats WHERE experience_id = %s ORDER BY id ASC FOR UPDATE", (experience_id,))

        inv_cur = conn.execute(
            """
            UPDATE seat_invites
            SET status = 'EXPIRED', updated_at = %s
            WHERE experience_id = %s AND status = 'ACTIVE'
            """,
            (now, experience_id),
        )
        note_cur = conn.execute(
            """
            UPDATE sealed_notes
            SET status = 'UNDELIVERED_VOID', void_reason = 'INVITE_EXPIRED_UNCLAIMED',
                body_encrypted = '', updated_at = %s
            WHERE experience_id = %s AND status = 'PENDING_CLAIM'
            """,
            (now, experience_id),
        )
        conn.execute(
            """
            UPDATE seats
            SET status = 'EXPIRED', invitation_draft_encrypted='', updated_at = %s
            WHERE experience_id = %s AND status IN ('AVAILABLE', 'INVITED')
            """,
            (now, experience_id),
        )
        ss_cur = conn.execute(
            """
            UPDATE shared_sentences
            SET status = 'INVALIDATED', invalidated_reason = 'AUTHOR_UNSEALED_EXPIRED',
                sentence_encrypted = '', updated_at = %s
            WHERE experience_id = %s AND status = 'ACTIVE'
            """,
            (now, experience_id),
        )
        conn.execute(
            """
            UPDATE shared_responses
            SET status = 'INVALIDATED', body_encrypted = '', updated_at = %s
            WHERE experience_id = %s AND status = 'ACTIVE'
            """,
            (now, experience_id),
        )
        draft_rows = conn.execute(
            "SELECT id, seat_id FROM wish_drafts WHERE experience_id = %s AND status = 'EDITING' FOR UPDATE",
            (experience_id,),
        ).fetchall()
        for dr in draft_rows:
            conn.execute("DELETE FROM ai_turns WHERE seat_id = %s", (dr["seat_id"],))
            conn.execute(
                """
                UPDATE wish_drafts
                SET status = 'EXPIRED_PURGED', unsent_encrypted='', reply_encrypted = '',
                    original_input_encrypted = '',
                    current_wish_encrypted = '',
                    ai_analysis_encrypted = '',
                    ai_candidate_encrypted = '',
                    slots_encrypted = '',
                    updated_at = %s
                WHERE id = %s
                """,
                (now, dr["id"]),
            )

        return {
            "purged_drafts": len(draft_rows),
            "expired_invites": inv_cur.rowcount,
            "voided_notes": note_cur.rowcount,
            "invalidated_shares": ss_cur.rowcount,
        }


def submit_content_report(
    pg: PgDatabase,
    clock: Clock,
    *,
    reporter_user_id: int,
    target_type: str,
    target_id: int,
    reason: str,
    context_token: str | None = None,
) -> dict[str, Any]:
    if target_type not in REPORT_TARGETS:
        raise HTTPException(400, "举报类型无效，请通过客服反馈其他问题")
    reason = reason.strip()[:500]
    if not reason:
        raise HTTPException(400, "请填写举报原因")
    now = clock.now_utc()
    table, recipient, visible = REPORT_TARGETS[target_type]  # fixed SQL above, never request text
    with pg.transaction("api") as conn:
        _serialize_submission(conn, "report", reporter_user_id)
        if target_type=="INVITE_CARD":
            # A pre-claim invite is visible only to the holder of this link. A
            # structured ID or possession of an obsolete link gives no rights.
            target=conn.execute("""SELECT r.id FROM seat_invites r JOIN experiences e ON e.id=r.experience_id
              WHERE r.id=%s AND r.token=%s AND r.sender_user_id<>%s AND
              ((r.status='ACTIVE' AND e.paid_at<=%s AND e.write_deadline_at>%s) OR
               (r.status='CLAIMED' AND r.claimed_by_user_id=%s))""",
              (target_id,context_token or '',reporter_user_id,now,now,reporter_user_id)).fetchone()
        else:
            target = conn.execute(f"""SELECT r.id FROM {table} r JOIN experiences e ON e.id=r.experience_id
                WHERE r.id=%s AND {recipient}=%s AND e.unlock_date<=%s AND {visible}""",
                (target_id, reporter_user_id, now.astimezone(BJ_TZ).date())).fetchone()
        if target is None:
            raise HTTPException(404, "找不到可举报的内容")
        existing = conn.execute("""SELECT id,status FROM content_reports WHERE reporter_user_id=%s
            AND target_type=%s AND target_id=%s ORDER BY id LIMIT 1""",
            (reporter_user_id, target_type, target_id)).fetchone()
        if existing:
            return {"report_id": int(existing["id"]), "status": existing["status"]}
        recent = conn.execute("""SELECT count(*) AS n FROM content_reports
            WHERE reporter_user_id=%s AND created_at>%s""",
            (reporter_user_id, now - timedelta(hours=24))).fetchone()
        if recent["n"] >= 10:
            raise HTTPException(429, "今天的举报提交较多，请稍后再试")
        row = conn.execute(
            """
            INSERT INTO content_reports (reporter_user_id, target_type, target_id, reason, status, created_at, updated_at)
            VALUES (%s, %s, %s, %s, 'OPEN', %s, %s)
            RETURNING id
            """,
            (reporter_user_id, target_type, target_id, reason, now, now),
        ).fetchone()
        assert row is not None
        return {"report_id": int(row["id"]), "status": "OPEN"}


def delete_own_private_content(
    pg: PgDatabase,
    clock: Clock,
    *,
    user_id: int,
    impact_acknowledged: bool,
    experience_id: int | None = None,
) -> dict[str, Any]:
    """
    Fix B14: Acquires shared user barrier lock `users FOR UPDATE` FIRST (same barrier as confirm_seal_wish)
    so no concurrent seal can slip past deletion! Also bumps sms_subscriptions.version on cancel!
    """
    if not impact_acknowledged:
        raise HTTPException(400, "请先确认删除影响范围（不影响他人已收到的独立内容与依法留存的交易记录）")
    now = clock.now_utc()
    req_no = f"DEL{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        if experience_id is not None:
            require_participant_experience(conn, experience_id, user_id)
            row = conn.execute("""INSERT INTO deletion_requests(request_no,user_id,experience_id,impact_acknowledged,
                created_at,scope) VALUES (%s,%s,%s,TRUE,%s,'EXPERIENCE_PRIVATE_CONTENT')
                ON CONFLICT(user_id,experience_id) WHERE status='PENDING' AND experience_id IS NOT NULL
                DO UPDATE SET status='PENDING' RETURNING request_no,status""",(req_no,user_id,experience_id,now)).fetchone()
            return dict(row)
        if not _can_delete_all_private_content(conn, user_id):
            raise HTTPException(409, "请从对应存折按笔申请删除，受理不会立即删除")
        result=delete_own_private_content_in_tx(conn, now=now, user_id=user_id, req_no=req_no)
        conn.execute("DELETE FROM hope_h5_sessions WHERE user_id=%s",(user_id,))
        return result


def delete_own_private_content_in_tx(conn: Any, *, now: datetime, user_id: int, req_no: str) -> dict[str, Any]:
    """Reuse identical deletion semantics for confirmed receipts on disconnected recovery copies."""
    # Fix C06/C07: advisory user privacy barrier (serializes draft/seal/open/outcome with zero FK deadlock!)
    _acquire_user_privacy_barrier(conn, user_id)
    # Use the same seat-first order as note/gift claim and sharing. A concurrent
    # claim either binds before the deletion (recipient keeps that copy) or sees
    # the withdrawn private material; it cannot bind a half-erased gift or note.
    conn.execute("""SELECT s.id FROM seats s JOIN experiences e ON e.id=s.experience_id
        WHERE s.holder_user_id=%s OR e.buyer_user_id=%s ORDER BY s.id FOR UPDATE OF s""", (user_id, user_id))
    conn.execute("""UPDATE seats s SET buyer_private_memo_encrypted='',invitation_draft_encrypted='',invitation_draft_revision=invitation_draft_revision+1,updated_at=%s
        FROM experiences e WHERE e.id=s.experience_id AND e.buyer_user_id=%s
          AND (s.buyer_private_memo_encrypted<>'' OR s.invitation_draft_encrypted<>'')""", (now, user_id))
    notes = conn.execute("""UPDATE sealed_notes SET status='UNDELIVERED_VOID',
        void_reason='OWNER_DELETED', body_encrypted='', sender_display_name='', updated_at=%s
        WHERE sender_user_id=%s AND status='PENDING_CLAIM'""", (now, user_id))
    gifts = conn.execute("""UPDATE gifted_wishes SET body_encrypted='', author_display_name='',
        recipient_label='', active_card_token=NULL, active_card_expires_at=NULL, updated_at=%s
        WHERE author_user_id=%s AND recipient_user_id IS NULL AND body_encrypted<>'' RETURNING id""",
        (now, user_id)).fetchall()
    if gifts:
        conn.execute("""UPDATE gift_claim_requests SET status='INVALIDATED', card_token='', verify_code='', verify_code_encrypted='', updated_at=%s
            WHERE gifted_wish_id=ANY(%s) AND status='PENDING'""", (now, [g["id"] for g in gifts]))
    shares = conn.execute("""UPDATE shared_sentences SET status='INVALIDATED',
        invalidated_reason='OWNER_DELETED', sentence_encrypted='', updated_at=%s
        WHERE author_user_id=%s AND status IN ('ACTIVE','INVALIDATED') AND sentence_encrypted<>''
        RETURNING id""", (now, user_id)).fetchall()
    if shares:
        conn.execute("""UPDATE shared_responses SET status='INVALIDATED', updated_at=%s
            WHERE shared_sentence_id=ANY(%s) AND status='ACTIVE'""", (now, [s["id"] for s in shares]))
    conn.execute("""UPDATE shared_responses SET status='INVALIDATED', body_encrypted='',updated_at=%s
        WHERE responder_user_id=%s AND status IN ('ACTIVE','INVALIDATED') AND body_encrypted<>''""", (now, user_id))

    draft_rows = conn.execute(
        "SELECT id, seat_id FROM wish_drafts WHERE owner_user_id = %s FOR UPDATE",
        (user_id,),
    ).fetchall()
    for dr in draft_rows:
        conn.execute("DELETE FROM ai_turns WHERE seat_id = %s", (dr["seat_id"],))
    conn.execute(
        """
        UPDATE wish_drafts
        SET status = 'EXPIRED_PURGED', unsent_encrypted='',
            original_input_encrypted = '',
            current_wish_encrypted = '',
            ai_analysis_encrypted = '',
            ai_candidate_encrypted = '',
            slots_encrypted = '',
            updated_at = %s
        WHERE owner_user_id = %s
        """,
        (now, user_id),
    )
    sw_cur = conn.execute(
        """
        UPDATE sealed_wishes
        SET deleted_by_owner = TRUE,
            deleted_at = %s,
            original_input_encrypted = '',
            qa_history_encrypted = '',
            ai_analysis_encrypted = '',
            revisit_question_encrypted = '',
            revisit_old_answer_encrypted = '',
            final_wish_encrypted = ''
        WHERE owner_user_id = %s AND deleted_by_owner = FALSE
        """,
        (now, user_id),
    )
    conn.execute(
        "UPDATE wish_openings SET revisit_new_answer_encrypted = '', updated_at = %s WHERE owner_user_id = %s",
        (now, user_id),
    )
    conn.execute("DELETE FROM wish_outcomes WHERE owner_user_id = %s", (user_id,))
    conn.execute(
        """
        UPDATE sms_subscriptions
        SET status = 'CANCELLED',
            version = version + 1,
            phone_encrypted = '',
            phone_purged_at = %s,
            cancelled_at = COALESCE(cancelled_at, %s),
            updated_at = %s
        WHERE user_id = %s AND status IN ('ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY')
        """,
        (now, now, now, user_id),
    )
    # Legacy whole-account deletion revokes the owner's *authorization*,
    # even if another person's independent gift/letter remains readable.
    # A durable SENDING or terminal channel fact must never be rewritten.
    conn.execute("""UPDATE wechat_unlock_reminders
         SET status='CANCELLED',cancelled_at=COALESCE(cancelled_at,%s),updated_at=%s
         WHERE user_id=%s AND status='ACTIVE'""",(now,now,user_id))
    summary = {"deleted_sealed_wishes": sw_cur.rowcount, "purged_drafts": len(draft_rows),
               "withdrawn_notes": notes.rowcount, "withdrawn_gifts": len(gifts), "withdrawn_shares": len(shares)}
    conn.execute(
        """
        INSERT INTO deletion_requests (
            request_no, user_id, scope, impact_acknowledged, status,
            deleted_summary_json, executed_at, created_at
        )
        VALUES (%s, %s, 'OWN_PRIVATE_CONTENT', TRUE, 'COMPLETED', %s::jsonb, %s, %s)
        """,
        (req_no, user_id, json.dumps(summary), now, now),
    )
    return {"request_no": req_no, "status": "COMPLETED", **summary}
