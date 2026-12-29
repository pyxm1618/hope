from __future__ import annotations

import psycopg

import hashlib
import secrets
import unicodedata
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from .clock import BJ_TZ, Clock, is_unlocked, is_within_write_window, remaining_days_to_unlock
from .ai_capacity import current_setting, lock_capacity
from .config import MAX_GUIDE_ATTEMPTS
from . import agreements
from .crypto import FieldCipher
from .jobs import enqueue_job
from .pair_state import UNAVAILABLE_PAIRS_SQL
from .pg import PgDatabase

OUTCOME_STATUSES = {"ACHIEVED", "PARTIAL", "IN_PROGRESS", "LET_GO"}
# Each reportable object must be one the reporter actually receives. General
# complaints go through support rather than accepting arbitrary object IDs.
REPORT_TARGETS = {"SEALED_NOTE", "INVITE_CARD"}


def _serialize_submission(conn: Any, operation: str, user_id: int) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (f"hope:submission:{operation}:{user_id}",))


def _acquire_user_privacy_barrier(conn: Any, user_id: int) -> None:
    """Serialize private writes with scoped erasure without locking the user row."""
    digest = hashlib.sha256(f"hope:user_privacy_barrier:{int(user_id)}".encode("utf-8")).digest()
    lock_id = int.from_bytes(digest[:8], "big", signed=True)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))


def _draft_aad(seat_id: int, field: str) -> str:
    """Fix I02: distinct per-field AAD prevents cross-field ciphertext swapping."""
    return f"wish_drafts:{seat_id}:{field}"


def _seal_aad(seat_id: int, owner_user_id: int, field: str) -> str:
    return f"sealed_wishes:{seat_id}:{owner_user_id}:{field}"


def _require_experience(conn: Any, experience_id: int) -> dict[str, Any]:
    exp = conn.execute(
        """SELECT e.*, o.product_version, o.after_sales_terms_version FROM experiences e JOIN orders o ON o.id=e.order_id
           WHERE e.id=%s AND o.product_version=2""", (experience_id,),
    ).fetchone()
    if exp is None:
        raise HTTPException(404, "体验不存在")
    return dict(exp)


def _require_seat_experience(conn: Any, seat: dict[str, Any]) -> dict[str, Any]:
    """Use the locked seat's personal deadline, falling back to the purchase deadline."""
    exp = _require_experience(conn, seat["experience_id"])
    if seat["write_deadline_at"] is not None:
        exp["write_deadline_at"] = seat["write_deadline_at"]
    return exp


def _check_write_window(exp: dict[str, Any], now: datetime) -> None:
    if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
        raise HTTPException(403, "填写期已结束，无法继续修改或领取")


def _gen_ticket_no(now: datetime) -> str:
    return f"HOPE-{now.astimezone(BJ_TZ).year}-{secrets.token_hex(4).upper()}"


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
            SELECT id, seat_index, mode, status, holder_display_name,
                   buyer_private_memo_encrypted, version,
                   (SELECT i.id FROM seat_invites i WHERE i.seat_id=seats.id
                    AND i.status='CLAIMED' AND i.claimed_by_user_id=seats.holder_user_id
                    ORDER BY i.id DESC LIMIT 1) AS claimed_invite_id
            FROM seats
            WHERE experience_id = %s AND role = 'COMPANION'
            ORDER BY seat_index ASC
            """,
            (experience_id,),
        ).fetchall()

        items: list[dict[str, Any]] = []
        for s in seats:
            seat_id = int(s["id"])
            used = s["status"] == "CLAIMED"
            usage_label = "已领取" if used else "已过期" if write_ended else "待领取" if s["status"] == "INVITED" else "可邀请"
            active_invite = conn.execute(
                """
                SELECT id, token, recipient_label
                FROM seat_invites
                WHERE seat_id = %s AND status = 'ACTIVE'
                ORDER BY id DESC LIMIT 1
                """,
                (seat_id,),
            ).fetchone()

            display_label = (
                s["holder_display_name"]
                or (active_invite["recipient_label"] if active_invite else "")
                or f"朋友 {s['seat_index'] - 1}"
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
                    "seat_version": s["version"],
                    "invite_id": active_invite["id"] if active_invite else s["claimed_invite_id"],
                    "available": s["status"] == "AVAILABLE" and not write_ended,
                    "seat_index": int(s["seat_index"]),
                    "display_label": display_label,
                    "buyer_private_memo": memo_plain,
                    "mode": s["mode"],
                    "usage_status": usage_label,
                    "is_used": used,
                    "write_window_ended": write_ended,
                    "unlock_date": exp["unlock_date"].isoformat(),
                    "active_invite_token": active_invite["token"] if (active_invite and not write_ended) else None,
                }
            )

        return {
            "experience_id": experience_id,
            "experience_no": exp["experience_no"],
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "write_window_ended": write_ended,
            "server_now": now.isoformat(),
            "claim_write_days": exp["claim_write_days"],
            "seats": items,
            "product_version": exp["product_version"],
            "available_count": sum(s["status"] == "AVAILABLE" and not write_ended for s in seats),
        }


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
    sender_display_name = sender_display_name.strip()
    recipient_label = recipient_label.strip()
    buyer_private_memo = buyer_private_memo.strip()
    attached_note_body = attached_note_body.strip()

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
        if not confirmed_explicitly or not (1 <= len(sender_display_name) <= 12 and 1 <= len(recipient_label) <= 12):
            raise HTTPException(400, "请核对称呼和署名（各 1–12 字）并确认制卡")
        if not 1 <= len(attached_note_body) <= 120 or len(buyer_private_memo) > 32:
            raise HTTPException(400, "祝愿须为 1–120 字，私人备注最多 32 字")
        if (draft_revision is not None or seat["invitation_draft_encrypted"]) and draft_revision != seat["invitation_draft_revision"]:
            raise HTTPException(409, "邀请草稿已变更，请重新核对")
        if seat["status"] != "AVAILABLE" or expected_seat_version != seat["version"]:
            raise HTTPException(409, "名额已变更，请查看原卡或重新选择空位")
        if seat["role"] != "COMPANION":
            raise HTTPException(400, "购买人本人席位不可送出")
        _check_write_window(exp, now)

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

        return {
            "invite_id": int(inv["id"]),
            "token": inv["token"],
            "seat_id": seat_id,
            "seat_version": new_version,
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "server_now": now.isoformat(),
            "claim_write_days": exp["claim_write_days"],
            "notice": "请仅私发给要邀请的人。第一位符合条件且确认领取的人将成为收件人。",
        }


def preview_self_write_invite(
    pg: PgDatabase,
    clock: Clock,
    *,
    token: str,
    viewer_user_id: int,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        inv = conn.execute(
            """SELECT i.*, s.write_deadline_at AS personal_deadline
               FROM seat_invites i JOIN seats s ON s.id=i.seat_id AND s.experience_id=i.experience_id
               WHERE i.token=%s""", (token.strip(),),
        ).fetchone()
        if inv is None:
            return {"server_now": now.isoformat(), "status": "INVALID", "reason": "邀请卡不存在或链接无效（不会产生任何费用）"}
        exp = _require_experience(conn, int(inv["experience_id"]))
        base = {
            "product_version": exp["product_version"],
            "invite_id": inv["id"],
            "sender_display_name": inv["sender_display_name"],
            "recipient_label": inv["recipient_label"],
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
            "server_now": now.isoformat(),
            "claim_write_days": exp["claim_write_days"],
            "already_paid_notice": "这份我已经付好了，领取无须付款",
        }
        safe = base if inv["sender_user_id"] == viewer_user_id else {"server_now": now.isoformat()}
        if inv["status"] == "CLAIMED":
            if inv["claimed_by_user_id"] == viewer_user_id:
                if _deleted_pair_note(conn,inv["seat_id"],viewer_user_id):
                    return {"product_version": 2, "status": "PAIR_UNAVAILABLE", "experience_id": exp["id"],
                            "seat_id": inv["seat_id"], "reason": JOINT_WISH_UNAVAILABLE,
                            "server_now": now.isoformat(), "claim_write_days": exp["claim_write_days"],
                            "write_deadline_at": (inv["personal_deadline"] or exp["write_deadline_at"]).isoformat()}
                return {**base, "status": "ALREADY_MINE", "seat_id": int(inv["seat_id"]),
                        "experience_id": int(exp["id"]),
                        "write_deadline_at": (inv["personal_deadline"] or exp["write_deadline_at"]).isoformat()}
            return {**safe, "status": "ALREADY_CLAIMED", "reason": "这份邀请已被领取（不会扣费）"}
        if inv["status"] == "REVOKED":
            return {**safe, "status": "REVOKED", "reason": "这张邀请已不可领取，请联系赠礼人。"}
        if inv["status"] == "EXPIRED" or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            return {**safe, "status": "EXPIRED", "reason": "已超过领取期限，该邀请已失效（不会扣费）"}
        if not conn.execute(
            """SELECT 1 FROM sealed_notes WHERE attached_invite_id=%s AND status='PENDING_CLAIM'
               AND sender_user_id=%s AND body_encrypted<>''""", (inv["id"], inv["sender_user_id"]),
        ).fetchone():
            return {"server_now":now.isoformat(),"product_version":2,"status":"REVOKED","reason":"这张邀请已不可领取，请联系赠礼人。"}
        if int(inv["sender_user_id"]) == int(viewer_user_id):
            return {**base, "status": "SELF_SENDER", "reason": "这是你自己发出的邀请卡，请转发给朋友领取"}
        return {**base, "status": "CLAIMABLE",
                "purchase_edition": agreements.PURCHASE_EDITION.get(exp["after_sales_terms_version"])}


def confirm_claim_invite(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    token: str,
    claimer_user_id: int,
    claimer_display_name: str = "",
    accepted_terms: str | None = None,
) -> dict[str, Any]:
    """Global lock order: seats -> seat_invites (matches cleanup_expired_experience!)."""
    claimer_display_name = claimer_display_name.strip()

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
        if len(claimer_display_name) > 12:
            raise HTTPException(400, "称呼最多 12 字")

        if inv["status"] == "CLAIMED" and inv["claimed_by_user_id"] == claimer_user_id:
            _require_joint_wish_possible(conn, seat["id"], claimer_user_id)
            return {
                "seat_id": int(seat["id"]),
                "experience_id": int(exp["id"]),
                "unlock_date": exp["unlock_date"].isoformat(),
                "write_deadline_at": (seat["write_deadline_at"] or exp["write_deadline_at"]).isoformat(),
                "server_now": now.isoformat(),
                "claim_write_days": exp["claim_write_days"],
                "idempotent": True,
            }

        if inv["status"] == "REVOKED":
            raise HTTPException(409, "这张邀请已不可领取，请联系赠礼人。")
        if inv["status"] == "CLAIMED":
            raise HTTPException(409, "该名额已被他人领取（未扣费）")
        if inv["status"] == "EXPIRED" or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            raise HTTPException(410, "已超过领取截止时间，无法领取（未扣费）")

        if seat["status"] != "INVITED" or int(seat["version"]) != int(inv["seat_version"]):
            raise HTTPException(409, "该席位状态已变化，无法领取（未扣费）")

        existing_seat = conn.execute(
            "SELECT id FROM seats WHERE experience_id = %s AND holder_user_id = %s",
            (exp["id"], claimer_user_id),
        ).fetchone()
        if existing_seat is not None:
            raise HTTPException(409, "你在本单中已拥有一个席位，每人每单只能占一份")

        if not conn.execute("""SELECT 1 FROM sealed_notes WHERE attached_invite_id=%s AND status='PENDING_CLAIM'
                AND sender_user_id=%s AND body_encrypted<>''""",(inv["id"],inv["sender_user_id"])).fetchone():
            raise HTTPException(409,"这张邀请已不可领取，请联系赠礼人。")
        final_name = claimer_display_name or inv["recipient_label"]
        personal_deadline = now + timedelta(days=7) if exp["claim_write_days"] == 7 else None
        conn.execute(
            """
            UPDATE seats
            SET status = 'CLAIMED',
                holder_user_id = %s,
                holder_display_name = %s,
                version = version + 1,
                claimed_at = %s,
                write_deadline_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (claimer_user_id, final_name, now, personal_deadline, now, seat["id"]),
        )
        conn.execute(
            """
            UPDATE seat_invites
            SET status = 'CLAIMED', claimed_by_user_id = %s, claimed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (claimer_user_id, now, now, inv["id"]),
        )
        if accepted_terms == agreements.AFTER_SALES_TERMS_VERSION:
            agreements.record_acceptance(conn, now, claimer_user_id, "purchase-v5", "INVITE", inv["id"], "claim")
        if personal_deadline is not None:
            enqueue_job(
                conn,
                job_type="EXPERIENCE_DEADLINE_CLEANUP",
                dedupe_key=f"deadline_cleanup:{exp['id']}:seat:{seat['id']}",
                payload={"experience_id": exp["id"], "seat_id": seat["id"]},
                run_after=personal_deadline,
                now=now,
                max_attempts=5,
            )

        return {
            "seat_id": int(seat["id"]),
            "experience_id": int(exp["id"]),
            "unlock_date": exp["unlock_date"].isoformat(),
            "write_deadline_at": (personal_deadline or exp["write_deadline_at"]).isoformat(),
            "server_now": now.isoformat(),
            "claim_write_days": exp["claim_write_days"],
            "idempotent": False,
        }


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


def _matches_autosave(actual, expected, previous, read_saved):
    # Under the row lock, pagehide can arrive before its outstanding PUT or
    # immediately after that exact edit. Never skip an unrelated revision.
    return actual == expected or (
        previous is not None and actual == expected + 1 and read_saved() == previous
    )


def save_reply(pg, cipher, clock, *, seat_id, user_id, invite_id, expected_reply_version,
               expected_draft_version, body, signature, partial=False, previous=None):
    body, signature = body.strip(), signature.strip()
    if len(body)>120 or len(signature)>12 or (not partial and (not body or not signature)):
        raise HTTPException(400, "回赠须为 1–120 字，署名须为 1–12 字")
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != user_id or seat["role"] != "COMPANION":
            raise HTTPException(403, "只有领取人可以写回赠")
        exp = _require_seat_experience(conn, seat)
        _require_joint_wish_possible(conn,seat_id,user_id)
        inv = _claimed_invite(conn, seat_id, user_id)
        if inv["id"] != invite_id or not _may_finish_wish(conn, seat_id):
            raise HTTPException(409, "请核对邀请并先梳理本人愿望")
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if (not draft or draft["status"] != "EDITING" or not draft["current_wish_encrypted"]
                or draft["draft_version"] != expected_draft_version
                or not _matches_autosave(draft["reply_version"], expected_reply_version,
                    previous if partial else None, lambda: cipher.decrypt_json(
                        draft["reply_encrypted"], aad=_draft_aad(seat_id, "reply")))):
            raise HTTPException(409, "请重新核对愿望与回赠")
        enc = cipher.encrypt_json({"body": body, "signature": signature}, aad=_draft_aad(seat_id, "reply"))
        conn.execute("""UPDATE wish_drafts SET reply_encrypted=%s,reply_version=reply_version+1,
            updated_at=%s WHERE id=%s""", (enc, now, draft["id"]))
        return {"reply_version": draft["reply_version"] + 1}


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
    """Hold the seat lock while deciding whether private draft text is still accessible."""
    with pg.transaction("api") as conn:
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR SHARE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        if seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE":
            raise HTTPException(403, "无权访问该席位草稿")
        exp = _require_seat_experience(conn, seat)
        now = clock.now_utc()

        timing = {
            "server_now": now.isoformat(),
            "claim_write_days": exp["claim_write_days"],
            "write_deadline_at": exp["write_deadline_at"].isoformat(),
        }
        sealed = conn.execute(
            "SELECT id, ticket_no, unlock_date, remaining_days_at_seal, deleted_by_owner FROM sealed_wishes WHERE seat_id = %s",
            (seat_id,),
        ).fetchone()
        if sealed is not None:
            if sealed["deleted_by_owner"]:
                return {**timing, "seat_id": seat_id, "experience_id": int(exp["id"]), "status": "DELETED"}
            return {
                "seat_id": seat_id,
                "experience_id": int(exp["id"]),
                **timing,
                "sealed_wish_id": int(sealed["id"]),
                "status": "SEALED",
                "ticket_no": sealed["ticket_no"],
                "unlock_date": sealed["unlock_date"].isoformat(),
                "remaining_days_at_seal": int(sealed["remaining_days_at_seal"]),
            }

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
        if draft is not None and draft["status"] == "SEALED":
            raise HTTPException(409, "愿望已封存，不可预览或修改")
        if (draft is not None and draft["status"] == "EXPIRED_PURGED") or not is_within_write_window(
            exp["paid_at"], now, exp["write_deadline_at"]
        ):
            return {
                **timing,
                "seat_id": seat_id,
                "experience_id": int(exp["id"]),
                "status": "EXPIRED",
                "unlock_date": exp["unlock_date"].isoformat(),
            }

        if seat["role"]=="COMPANION" and _deleted_pair_note(conn,seat_id,user_id):
            return {**timing,"seat_id":seat_id,"status":"PAIR_UNAVAILABLE","message":JOINT_WISH_UNAVAILABLE,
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
        reply = {}
        if seat["role"] == "COMPANION":
            inv = _claimed_invite(conn, seat_id, user_id)
            reply = {"invite_id": inv["id"], "inviter": inv["sender_display_name"],
                     "claim_signature": seat["holder_display_name"],
                     "reply_version": draft["reply_version"], "reply": cipher.decrypt_json(
                         draft["reply_encrypted"], default={}, aad=_draft_aad(seat_id, "reply"))}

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
            **timing,
            "pending_question": pending,
        }


def previous_question(pg, cipher, clock, *, seat_id, user_id, expected_step, expected_draft_version, revision):
    """Reopen the preceding question with its answer. Keep all usage and deadline accounting."""
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat or seat["holder_user_id"] != user_id or seat["status"] != "CLAIMED" or seat["mode"] != "SELF_WRITE":
            raise HTTPException(403, "请用原微信打开这份愿望")
        exp = _require_seat_experience(conn, seat)
        _require_joint_wish_possible(conn, seat_id, user_id)
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s AND owner_user_id=%s FOR UPDATE",
                             (seat_id, user_id)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if (not draft or draft["status"] != "EDITING" or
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
        conn.execute("""UPDATE wish_drafts SET draft_version=%s, mode='AI_GUIDED', followup_count=%s, slots_encrypted='',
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
        exp = _require_seat_experience(conn, seat)
        _require_joint_wish_possible(conn,seat_id,user_id)
        _check_write_window(exp, now)
        lock_capacity(conn)
        now = clock.now_utc()
        _check_write_window(exp, now)
        guide_day_budget = current_setting(conn, guide_day_budget)["day_limit"]
        if (guide_day_budget == 0 or conn.execute("""SELECT 1 WHERE EXISTS (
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
        exp = _require_seat_experience(conn, seat)
        _require_joint_wish_possible(conn, seat_id, uid)
        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id=%s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        step = conn.execute("SELECT coalesce(max(step_no),0) AS n FROM ai_turns WHERE seat_id=%s", (seat_id,)).fetchone()["n"]
        previous = None
        if req.previous is not None:
            previous = ({"step": step, "version": req.expected_draft_version, **req.previous.model_dump()}
                        if req.previous.text else {})
        if (not draft or draft["status"] != "EDITING" or step != req.expected_step
                or draft["draft_version"] != req.expected_draft_version
                or not _matches_autosave(draft["unsent_revision"], req.revision, previous,
                    lambda: cipher.decrypt_json(draft["unsent_encrypted"], default={}, aad=_draft_aad(seat_id, "unsent")))):
            raise HTTPException(409, "对话已更新，请重新打开核对")
        value = cipher.encrypt_json({"step": step, "version": draft["draft_version"],
            "stage": req.stage, "text": req.text}, aad=_draft_aad(seat_id, "unsent")) if req.text else ""
        conn.execute("""UPDATE wish_drafts SET unsent_encrypted=%s,unsent_revision=unsent_revision+1,
                     updated_at=%s WHERE id=%s""", (value, now, draft["id"]))
        return {"revision": draft["unsent_revision"] + 1}


def edit_invitation_draft(pg, cipher, clock, seat_id, uid, req=None):
    """Keep a buyer's unsealed greeting out of the seat list, claim and AI responses."""
    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, uid)
        seat = conn.execute("SELECT * FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
        if not seat:
            raise HTTPException(404, "没有这份礼物")
        exp = _require_experience(conn, seat["experience_id"])
        if exp["buyer_user_id"] != uid or seat["role"] != "COMPANION":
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
        previous = req.previous.model_dump() if req.previous is not None else None
        if previous and not any(previous.values()):
            previous = {}
        if req.version != version or not _matches_autosave(revision, req.revision, previous,
                lambda: cipher.decrypt_json(seat["invitation_draft_encrypted"], default={}, aad=aad)):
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
    previous_text: str | None = None,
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
        exp = _require_seat_experience(conn, seat)
        now = clock.now_utc()
        _require_joint_wish_possible(conn,seat_id,user_id)
        _check_write_window(exp, now)

        if original_input is not None:
            if len(original_input.strip()) > 500:
                raise HTTPException(400, "原话最多 500 字")
            if _has_guidance(conn, seat_id):
                raise HTTPException(400, "已梳理的原话不可覆盖")

        if conn.execute("SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone():
            raise HTTPException(409, "愿望已封存，不可修改")

        draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
        now = clock.now_utc()
        _check_write_window(exp, now)
        if previous_text is not None and (not draft or mode != "HANDWRITTEN" or
                original_input is not None or adopt_tone_step is not None or expected_draft_version is None):
            raise HTTPException(409, "请重新打开草稿核对")
        if expected_draft_version is not None and not _matches_autosave(
                draft["draft_version"] if draft else 1, expected_draft_version, previous_text,
                lambda: cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish"))):
            raise HTTPException(409, "草稿已在其他页面更新，请重新打开核对；未覆盖新稿")
        if adopt_tone_step is not None:
            turn = conn.execute("SELECT request_id,metadata_encrypted FROM ai_turns WHERE seat_id=%s AND step_no=%s AND role='AI_TONE_REWRITE'",(seat_id,adopt_tone_step)).fetchone()
            proposal = cipher.decrypt_json(turn["metadata_encrypted"],default={},aad=f"ai_turns:{seat_id}:{turn['request_id']}:meta") if turn else {}
            if not draft or expected_draft_version is None or proposal.get("draft_version")!=expected_draft_version or proposal.get("candidate_wish")!=wish_text:
                raise HTTPException(409,"草稿或候选已变化，未覆盖正文")
        if draft is None:
            enc_wish = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "current_wish"))
            orig_val = (original_input if original_input is not None else wish_text).strip()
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
            return {"seat_id": seat_id, "draft_version": int(row["draft_version"]), "analysis_valid": False, "revisit_valid": False}

        if draft["status"] != "EDITING":
            raise HTTPException(409, "草稿已关闭，不可修改")

        old_wish = cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish"))
        changed = old_wish != wish_text
        changed_meaning = changed and _without_punctuation(old_wish) != _without_punctuation(wish_text)
        # Even undoing to the original text must fence out a late first PUT.
        new_version = int(draft["draft_version"]) + (1 if changed or previous_text is not None else 0)
        new_mode = mode if mode in ("HANDWRITTEN", "AI_GUIDED") else draft["mode"]
        enc_wish = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "current_wish"))
        # A hand edit does not answer the pending AI question. Preserve its
        # separate draft across this version only; reads still verify the turn.
        unsent = draft["unsent_encrypted"]
        if new_mode == "HANDWRITTEN" and unsent and new_version != draft["draft_version"]:
            aad = _draft_aad(seat_id, "unsent")
            answer = cipher.decrypt_json(unsent, default={}, aad=aad)
            if answer.get("version") == draft["draft_version"] and answer.get("stage") == "questioning":
                unsent = cipher.encrypt_json({**answer, "version": new_version}, aad=aad)
        if original_input is not None:
            enc_orig = cipher.encrypt_text(original_input.strip(), aad=_draft_aad(seat_id, "original_input"))
        elif draft["original_input_encrypted"]:
            enc_orig = draft["original_input_encrypted"]
        else:
            enc_orig = cipher.encrypt_text(wish_text, aad=_draft_aad(seat_id, "original_input"))

        conn.execute(
            """
            UPDATE wish_drafts
            SET draft_version = %s,
                mode = %s,
                original_input_encrypted = %s,
                current_wish_encrypted = %s,
                unsent_encrypted = %s,
                tone_adopted = tone_adopted OR %s,
                revisit_question_turn_id = CASE WHEN %s THEN NULL ELSE revisit_question_turn_id END,
                ai_analysis_encrypted = CASE WHEN %s THEN '' ELSE ai_analysis_encrypted END,
                updated_at = %s
            WHERE id = %s
            """,
            (new_version, new_mode, enc_orig, enc_wish, unsent, adopt_tone_step is not None, changed_meaning, changed_meaning, now, draft["id"]),
        )
        return {
            "seat_id": seat_id,
            "draft_version": new_version,
            "analysis_valid": not changed_meaning and bool(draft["ai_analysis_encrypted"]),
            "revisit_valid": not changed_meaning and draft["revisit_question_turn_id"] is not None,
        }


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
) -> dict[str, Any]:
    """Seal the confirmed draft version and any paired letters atomically."""
    if not confirmed_explicitly:
        raise HTTPException(400, "须本人明确点击「确认并封存」后才能生效")

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
        if seat is None:
            raise HTTPException(404, "席位不存在")
        if seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
            raise HTTPException(403, "无权封存该席位")
        exp = _require_seat_experience(conn, seat)
        now = clock.now_utc()

        existing_seal = conn.execute(
            "SELECT id, ticket_no, unlock_date, remaining_days_at_seal FROM sealed_wishes WHERE seat_id=%s",
            (seat_id,),
        ).fetchone()
        if existing_seal is not None:
            return {
                "sealed_wish_id": int(existing_seal["id"]),
                "ticket_no": existing_seal["ticket_no"],
                "unlock_date": existing_seal["unlock_date"].isoformat(),
                "remaining_days_at_seal": int(existing_seal["remaining_days_at_seal"]),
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
        if not _may_finish_wish(conn, seat_id):
            raise HTTPException(409, "请先让 AI 帮你梳理当前愿望，再核对封存")
        if seat["role"] == "COMPANION":
            _activate_letters(conn, cipher, seat, exp, draft, expected_invite_id, expected_reply_version, now)
        wish_text = cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
        if not wish_text or len(wish_text) > 500:
            raise HTTPException(400, "愿望正文不能为空且不超过 500 字")

        turns = conn.execute("SELECT * FROM ai_turns WHERE seat_id = %s ORDER BY step_no ASC", (seat_id,)).fetchall()
        qa_history: list[dict[str, Any]] = []
        for t in turns:
            t_text = cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content")
            qa_history.append({"id": int(t["id"]), "step_no": int(t["step_no"]), "role": guide_turn_role(cipher, seat_id, t), "content": t_text})

        pairs = answered_pairs(qa_history)
        preferred = draft["revisit_question_turn_id"]
        revisit_q, revisit_a = "", ""
        if pairs:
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
            "UPDATE wish_drafts SET status = 'SEALED', unsent_encrypted='', reply_encrypted='', updated_at = %s WHERE id = %s",
            (now, draft["id"]),
        )

        ai_assisted = bool(draft["tone_adopted"]) or any(
            t["role"] in ("AI_ASK", "AI_DRAFT") and t["content"] for t in qa_history
        ) or (
            draft["mode"] == "AI_GUIDED" and bool(draft["ai_analysis_encrypted"] or draft["ai_candidate_encrypted"])
        )
        rem_days = remaining_days_to_unlock(exp["unlock_date"], now)

        for attempt in range(4):
            ticket_no = _gen_ticket_no(now)
            try:
                with conn.transaction():
                    sealed = conn.execute(
                        """
                        INSERT INTO sealed_wishes (
                            seat_id, experience_id, owner_user_id, ticket_no, mode,
                            revisit_question_encrypted, revisit_old_answer_encrypted, final_wish_encrypted,
                            ai_assisted_label, confirmed_by_user_id, sealed_at, unlock_date,
                            remaining_days_at_seal, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            seat_id,
                            exp["id"],
                            user_id,
                            ticket_no,
                            draft["mode"],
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
            "idempotent": False,
        }


def require_participant_experience(conn, experience_id: int, user_id: int, *, opening: bool = False):
    """Limit access to the buyer, seat holders and participants in this purchase."""
    other_rights = """OR EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.experience_id=e.id
                    AND NOT w.deleted_by_owner AND w.owner_user_id=%(u)s)
                  OR EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                    AND n.status='BOUND' AND n.attached_invite_id IS NOT NULL AND n.sender_user_id=%(u)s)
                  """ if opening else ""
    row = conn.execute("""SELECT e.id,e.unlock_date,e.paid_at,e.write_deadline_at,o.product_version
           FROM experiences e JOIN orders o ON o.id=e.order_id WHERE e.id=%(e)s AND o.product_version=2
           AND (e.buyer_user_id=%(u)s
             OR EXISTS (SELECT 1 FROM seats s WHERE s.experience_id=e.id AND s.holder_user_id=%(u)s)
             OR EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id
                   AND n.status='BOUND' AND n.attached_invite_id IS NOT NULL AND n.recipient_user_id=%(u)s)
           """ + other_rights + ")", {"e": experience_id, "u": user_id}).fetchone()
    if row is None:
        raise HTTPException(404, "没有可访问的体验")
    return row


# Both the archive capability and actual PNG use these scoped facts. A
# numbered commemorative ticket is separate and remains post-seal only.
_RETURN_CARD_CONTENT = """(
      EXISTS (SELECT 1 FROM sealed_notes n WHERE n.experience_id=e.id AND n.status='BOUND' AND n.attached_invite_id IS NOT NULL
        AND (n.sender_user_id=%(u)s OR n.recipient_user_id=%(u)s))
      OR EXISTS (SELECT 1 FROM sealed_wishes w WHERE w.experience_id=e.id AND w.owner_user_id=%(u)s AND NOT w.deleted_by_owner)
)"""
_RETURN_CARD_ACCESS = f"""({_RETURN_CARD_CONTENT} OR
        (e.paid_at <= %(now)s::timestamptz + interval '60 seconds'
         AND EXISTS (
           SELECT 1 FROM seats rs WHERE rs.experience_id=e.id AND rs.holder_user_id=%(u)s
             AND COALESCE(rs.write_deadline_at,e.write_deadline_at) > %(now)s
             AND rs.mode='SELF_WRITE' AND rs.status='CLAIMED')))"""


def can_save_return_card(conn, experience_id: int, user_id: int, now: datetime | None = None, *, reminder: bool = False) -> bool:
    """A saved home entry does not confer permission to create reminder cards."""
    access = _RETURN_CARD_CONTENT if reminder else _RETURN_CARD_ACCESS
    return bool(conn.execute(f"""SELECT 1 FROM experiences e JOIN orders o ON o.id=e.order_id
                            WHERE e.id=%(exp)s AND o.product_version=2 AND {access}""",
                             {"exp": experience_id, "u": user_id, "now": now}).fetchone())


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
        priority = """CASE WHEN EXISTS (
            SELECT 1 FROM seats t WHERE t.experience_id=e.id AND t.holder_user_id=%(u)s
              AND COALESCE(t.write_deadline_at,e.write_deadline_at)>%(now)s
              AND t.mode='SELF_WRITE' AND t.status='CLAIMED'
              AND NOT EXISTS(SELECT 1 FROM sealed_wishes w WHERE w.seat_id=t.id)) THEN 0
            WHEN e.unlock_date<=%(today)s THEN 1 ELSE 2 END""" if purchase else "NULL::int"
        pending = []
        if purchase in ("all","own") and not offset and not experience_id:
            pending = conn.execute("""SELECT out_trade_no,amount_fen,pay_status FROM orders
                WHERE buyer_user_id=%s AND product_version=2 AND pay_status IN ('UNPAID','ANOMALY_REVIEW')
                ORDER BY created_at DESC,id DESC LIMIT 3""", (user_id,)).fetchall()
        exps = conn.execute(
            f"""WITH reachable AS (
                SELECT id AS experience_id FROM experiences WHERE buyer_user_id=%(u)s
                UNION SELECT experience_id FROM seats WHERE holder_user_id=%(u)s
                UNION SELECT experience_id FROM sealed_notes WHERE (recipient_user_id=%(u)s OR sender_user_id=%(u)s) AND status='BOUND' AND attached_invite_id IS NOT NULL
            ), page AS (
                SELECT e.*,o.product_version,{priority} AS priority FROM experiences e JOIN orders o ON o.id=e.order_id JOIN reachable r ON r.experience_id=e.id
                WHERE o.product_version=2 AND (%(id)s::bigint IS NULL OR e.id=%(id)s)
                  AND (coalesce(%(purchase)s::text,'all')='all' OR (e.buyer_user_id=%(u)s)=(%(purchase)s='own'))
                ORDER BY priority,e.unlock_date DESC,e.created_at DESC,e.id DESC LIMIT %(limit)s OFFSET %(offset)s
            ) SELECT e.*,s.id AS my_seat, COALESCE(s.write_deadline_at,e.write_deadline_at) AS my_deadline,
                sw.id AS my_seal, sw.deleted_by_owner,sw.ticket_no,
                EXISTS(SELECT 1 FROM wish_openings w WHERE w.sealed_wish_id=sw.id AND w.owner_user_id=%(u)s) AS wish_opened,
                (SELECT count(*) FROM sealed_notes n WHERE n.experience_id=e.id AND n.recipient_user_id=%(u)s AND n.status='BOUND' AND n.attached_invite_id IS NOT NULL) AS notes,
                (SELECT count(*) FROM sealed_notes n WHERE n.experience_id=e.id AND n.recipient_user_id=%(u)s AND n.status='BOUND' AND n.attached_invite_id IS NOT NULL AND n.first_read_at IS NULL) AS unread_letters,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='AVAILABLE') AS available_count,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='INVITED') AS awaiting,
                (SELECT count(*) FROM seats a WHERE a.experience_id=e.id AND a.role='COMPANION' AND a.status='CLAIMED') AS claimed,
                (SELECT d.request_no FROM deletion_requests d WHERE d.experience_id=e.id AND d.user_id=%(u)s ORDER BY d.id DESC LIMIT 1) AS deletion_request_no,
                (SELECT d.status FROM deletion_requests d WHERE d.experience_id=e.id AND d.user_id=%(u)s ORDER BY d.id DESC LIMIT 1) AS deletion_request_status,
                sub.status AS reminder_status,
                CASE WHEN sub.status='FAILED_FINAL' THEN CASE
                    WHEN sub.last_error IN ('PROVIDER_REPORTED_FAIL','LATE_PROVIDER_REPORTED_FAIL','REMINDER_SEND_FAILED')
                        THEN 'FAILED' ELSE 'UNCONFIRMED' END END AS reminder_terminal,
                {_RETURN_CARD_ACCESS} AS return_card,
                {_RETURN_CARD_CONTENT} AS reminder_card
              FROM page e LEFT JOIN seats s ON s.experience_id=e.id AND s.holder_user_id=%(u)s AND s.mode='SELF_WRITE'
              LEFT JOIN sealed_wishes sw ON sw.seat_id=s.id
              LEFT JOIN sms_subscriptions sub ON sub.experience_id=e.id AND sub.user_id=%(u)s
                  AND sub.purpose='UNLOCK_REMINDER' AND sub.unlock_date=e.unlock_date
              ORDER BY e.priority,e.unlock_date DESC,e.created_at DESC,e.id DESC""",member
        ).fetchall()
        items: list[dict[str, Any]] = []
        for exp in exps[:limit]:
            eid = int(exp["id"])
            unlocked = is_unlocked(exp["unlock_date"], now)
            write_active = is_within_write_window(exp["paid_at"], now, exp["my_deadline"])
            my_seat = exp["my_seat"]
            my_seal = exp if exp["my_seal"] is not None else None
            received_notes_count=exp["notes"]
            items.append(
                {
                    "experience_id": eid,
                    "product_version": exp["product_version"],
                    "experience_no": exp["experience_no"],
                    **({"awaiting_count": exp["awaiting"] if write_active else 0,
                        "claimed_count": exp["claimed"]} if exp["buyer_user_id"]==user_id else {}),
                    "is_buyer": int(exp["buyer_user_id"]) == int(user_id),
                    "unlock_date": exp["unlock_date"].isoformat(),
                    "is_unlocked": unlocked,
                    "remaining_days": remaining_days_to_unlock(exp["unlock_date"], now),
                    "write_deadline_at": exp["my_deadline"].isoformat(),
                    "server_now": now.isoformat(),
                    "claim_write_days": exp["claim_write_days"],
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
                    "deletion_request_no": exp["deletion_request_no"], "deletion_request_status":exp["deletion_request_status"],
                    "received_notes_count": received_notes_count,
                    "unread_letters": exp["unread_letters"] if unlocked else 0,
                    "available_count": exp["available_count"] if write_active and user_id == exp["buyer_user_id"] else 0,
                    "can_save_return_card": bool(exp["return_card"]),
                    "can_share_reminder_card": exp["reminder_card"],
                    "sms_reminder_status": exp["reminder_status"] or "NOT_SUBSCRIBED",
                    "sms_reminder_terminal": exp["reminder_terminal"],
                    "has_unlockable_content": bool(
                        (my_seal is not None and not my_seal["deleted_by_owner"])
                        or received_notes_count > 0
                    ),
                }
            )
        return {"items": items, "next_offset": offset+limit if len(exps)>limit else None,
                **({"pending_orders":pending} if purchase else {})}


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
        sw = conn.execute(
            """SELECT w.seat_id, w.owner_user_id, w.experience_id, w.deleted_by_owner, w.unlock_date,
                      w.sealed_at, w.ticket_no, w.mode, w.ai_assisted_label, w.revisit_question_encrypted,
                      w.revisit_old_answer_encrypted, w.final_wish_encrypted
               FROM sealed_wishes w JOIN experiences e ON e.id=w.experience_id
               JOIN orders o ON o.id=e.order_id
               WHERE w.id=%s AND w.owner_user_id=%s AND o.product_version=2 FOR SHARE OF w""",
            (sealed_wish_id, user_id),
        ).fetchone()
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
                if len(revisit_new_answer.strip()) > 500:
                    raise HTTPException(400, "重答最多 500 字")
                ans_text = revisit_new_answer.strip()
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
            "final_wish": cipher.decrypt_text(sw["final_wish_encrypted"], aad=_seal_aad(sid, oid, "final_wish")),
            "outcome": outcome_data,
        }


def read_letter(pg, cipher, clock, *, experience_id, user_id, note_id):
    with pg.transaction("api") as conn:
        exp = require_participant_experience(conn, experience_id, user_id)
        now = clock.now_utc()
        if not is_unlocked(exp["unlock_date"], now):
            raise HTTPException(403, "本封信尚不可读")
        row = conn.execute("""UPDATE sealed_notes SET first_read_at=COALESCE(first_read_at,%s)
            WHERE id=%s AND recipient_user_id=%s AND experience_id=%s AND status='BOUND' AND attached_invite_id IS NOT NULL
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


def open_experience_items(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    user_id: int,
    experience_id: int,
) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        exp = require_participant_experience(conn, experience_id, user_id, opening=True)
        if not is_unlocked(exp["unlock_date"], now):
            raise HTTPException(403, f"尚未到达开封日（{exp['unlock_date'].isoformat()} 00:00 北京时间），不能提前查看")

        note_rows = conn.execute(
            """
            SELECT id, attached_invite_id, sender_display_name, first_read_at FROM sealed_notes
            WHERE experience_id = %s AND recipient_user_id = %s AND status = 'BOUND' AND attached_invite_id IS NOT NULL
            ORDER BY confirmed_at ASC
            """,
            (experience_id, user_id),
        ).fetchall()
        return {
            "experience_id": experience_id,
            "unlock_date": exp["unlock_date"].isoformat(),
            "product_version": exp["product_version"],
            "received_notes": [
                {"note_id": n["id"], "invite_id": n["attached_invite_id"],
                 "sender_display_name": n["sender_display_name"], "read": n["first_read_at"] is not None}
                for n in note_rows
            ],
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
    reflection = reflection.strip()
    now = clock.now_utc()

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        sw = conn.execute(
            """SELECT w.deleted_by_owner, w.owner_user_id, w.unlock_date
               FROM sealed_wishes w JOIN experiences e ON e.id=w.experience_id
               JOIN orders o ON o.id=e.order_id
               WHERE w.id=%s AND o.product_version=2 FOR SHARE OF w""", (sealed_wish_id,),
        ).fetchone()
        if sw is None or sw["deleted_by_owner"]:
            raise HTTPException(404, "愿望不存在")
        if int(sw["owner_user_id"]) != int(user_id):
            raise HTTPException(403, "仅本人可记录愿望结局")
        if not is_unlocked(sw["unlock_date"], now):
            raise HTTPException(403, "尚未到达开封日，无法记录结局")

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


def cleanup_expired_experience(
    pg: PgDatabase, clock: Clock, *, experience_id: int, seat_id: int | None = None,
) -> dict[str, int | datetime]:
    """Serialize with claims and seals, then purge only seats whose own deadline passed."""
    with pg.transaction("worker") as conn:
        seats = conn.execute(
            """SELECT s.id, e.write_deadline_at AS buyer_deadline,
                      COALESCE(s.write_deadline_at, e.write_deadline_at) AS deadline
               FROM seats s JOIN experiences e ON e.id=s.experience_id
               JOIN orders o ON o.id=e.order_id
               WHERE s.experience_id=%s AND o.product_version=2
                 AND (%s::bigint IS NULL OR s.id=%s)
               ORDER BY s.id FOR UPDATE OF s""",
            (experience_id, seat_id, seat_id),
        ).fetchall()
        if not seats:
            return {"purged_drafts": 0, "expired_invites": 0, "voided_notes": 0}
        now = clock.now_utc()
        due = [row["id"] for row in seats if now >= row["deadline"]]
        job_deadline = seats[0]["buyer_deadline"] if seat_id is None else seats[0]["deadline"]
        if not due:
            return {"retry_at": job_deadline}

        inv_cur = conn.execute(
            """
            UPDATE seat_invites
            SET status = 'EXPIRED', updated_at = %s
            WHERE experience_id = %s AND seat_id = ANY(%s) AND status = 'ACTIVE'
            """,
            (now, experience_id, due),
        )
        note_cur = conn.execute(
            """
            UPDATE sealed_notes n
            SET status = 'UNDELIVERED_VOID', body_encrypted = '', updated_at = %s,
                void_reason = CASE WHEN i.status = 'CLAIMED' THEN 'CLAIM_EXPIRED_UNSEALED'
                                   ELSE 'INVITE_EXPIRED_UNCLAIMED' END
            FROM seat_invites i
            WHERE n.experience_id = %s AND n.status = 'PENDING_CLAIM'
              AND n.attached_invite_id = i.id AND i.experience_id = n.experience_id
              AND i.seat_id = ANY(%s)
            """,
            (now, experience_id, due),
        )
        conn.execute(
            """
            UPDATE seats
            SET status = 'EXPIRED', invitation_draft_encrypted='', updated_at = %s
            WHERE experience_id = %s AND id = ANY(%s) AND status IN ('AVAILABLE', 'INVITED')
            """,
            (now, experience_id, due),
        )
        draft_rows = conn.execute(
            """SELECT id, seat_id FROM wish_drafts
               WHERE experience_id = %s AND seat_id = ANY(%s) AND status = 'EDITING' FOR UPDATE""",
            (experience_id, due),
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

        # A premature purchase job must still run when the buyer's own window ends.
        if now < job_deadline:
            return {"retry_at": job_deadline}
        return {
            "purged_drafts": len(draft_rows),
            "expired_invites": inv_cur.rowcount,
            "voided_notes": note_cur.rowcount,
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
    with pg.transaction("api") as conn:
        _serialize_submission(conn, "report", reporter_user_id)
        if target_type=="INVITE_CARD":
            # A pre-claim invite is visible only to the holder of this link. A
            # structured ID or possession of an obsolete link gives no rights.
            target=conn.execute("""SELECT r.id FROM seat_invites r JOIN experiences e ON e.id=r.experience_id
              JOIN orders o ON o.id=e.order_id AND o.product_version=2
              WHERE r.id=%s AND r.token=%s AND r.sender_user_id<>%s AND
              ((r.status='ACTIVE' AND e.paid_at<=%s AND e.write_deadline_at>%s) OR
               (r.status='CLAIMED' AND r.claimed_by_user_id=%s))""",
              (target_id,context_token or '',reporter_user_id,now,now,reporter_user_id)).fetchone()
        else:
            target = conn.execute("""SELECT r.id FROM sealed_notes r JOIN experiences e ON e.id=r.experience_id
                JOIN orders o ON o.id=e.order_id AND o.product_version=2
                WHERE r.id=%s AND r.recipient_user_id=%s AND e.unlock_date<=%s AND r.status='BOUND' AND r.attached_invite_id IS NOT NULL""",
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
    experience_id: int,
) -> dict[str, Any]:
    """Register an idempotent request for review of this purchase only."""
    if not impact_acknowledged:
        raise HTTPException(400, "请先确认本笔删除范围（不影响他人已收到的信和依法留存的交易记录）")
    now = clock.now_utc()
    req_no = f"DEL{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

    with pg.transaction("api") as conn:
        _acquire_user_privacy_barrier(conn, user_id)
        require_participant_experience(conn, experience_id, user_id)
        row = conn.execute("""INSERT INTO deletion_requests(request_no,user_id,experience_id,impact_acknowledged,
            created_at,scope) VALUES (%s,%s,%s,TRUE,%s,'EXPERIENCE_PRIVATE_CONTENT')
            ON CONFLICT(user_id,experience_id) WHERE status='PENDING' AND experience_id IS NOT NULL
            DO UPDATE SET status='PENDING' RETURNING request_no,status""",(req_no,user_id,experience_id,now)).fetchone()
        return dict(row)
