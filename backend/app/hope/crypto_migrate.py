from __future__ import annotations

from typing import Any

from .clock import Clock
from .crypto import CryptoError, FieldCipher
from .pg import PgDatabase


def _try_reencrypt(
    cipher: FieldCipher,
    raw_ct: str,
    *,
    legacy_aad: str,
    new_aad: str,
) -> tuple[str, bool]:
    """
    Controlled migration helper:
    - If already decryptable under new_aad -> no-op.
    - Otherwise try legacy_aad and re-encrypt strictly under new_aad.
    """
    if not raw_ct:
        return "", False
    try:
        cipher.decrypt_text(raw_ct, aad=new_aad)
        return raw_ct, False
    except CryptoError:
        pass
    plain = cipher.decrypt_text(raw_ct, aad=legacy_aad)
    return cipher.encrypt_text(plain, aad=new_aad), True


def migrate_legacy_ciphertexts_to_field_aad(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
) -> dict[str, int]:
    """
    Fix C05: Explicitly upgrades ciphertexts encrypted under early 0001 shared-AAD format
    (draft:*, seal:*, gift:*, note:*, smssub:*) into strict per-field AADs.
    Idempotent and audited; normal runtime read paths remain strict with zero fallback!
    """
    now = clock.now_utc()
    counts = {"drafts": 0, "sealed_wishes": 0, "gifted_wishes": 0, "sealed_notes": 0, "sms_subscriptions": 0, "memos": 0}

    with pg.transaction("api") as conn:
        # 1) Legacy plaintext seats.buyer_private_memo -> buyer_private_memo_encrypted (if old column exists)
        has_old_memo = conn.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'seats' AND column_name = 'buyer_private_memo'
            """
        ).fetchone()
        if has_old_memo:
            rows = conn.execute(
                """
                SELECT s.id, s.buyer_private_memo, e.buyer_user_id
                FROM seats s
                JOIN experiences e ON e.id = s.experience_id
                WHERE s.buyer_private_memo <> '' AND s.buyer_private_memo_encrypted = ''
                """
            ).fetchall()
            for r in rows:
                enc = cipher.encrypt_text(r["buyer_private_memo"], aad=f"seats:{r['id']}:{r['buyer_user_id']}:memo")
                conn.execute(
                    "UPDATE seats SET buyer_private_memo_encrypted = %s, buyer_private_memo = '', updated_at = %s WHERE id = %s",
                    (enc, now, r["id"]),
                )
                counts["memos"] += 1

        # 2) wish_drafts: legacy aad `draft:{seat_id}` -> `wish_drafts:{seat_id}:{field}`
        drafts = conn.execute("SELECT * FROM wish_drafts").fetchall()
        for d in drafts:
            sid = int(d["seat_id"])
            old_aad = f"draft:{sid}"
            updates: dict[str, str] = {}
            for col, field in [
                ("original_input_encrypted", "original_input"),
                ("current_wish_encrypted", "current_wish"),
                ("ai_analysis_encrypted", "ai_analysis"),
                ("ai_candidate_encrypted", "ai_candidate"),
                ("slots_encrypted", "slots"),
            ]:
                new_ct, changed = _try_reencrypt(cipher, d[col], legacy_aad=old_aad, new_aad=f"wish_drafts:{sid}:{field}")
                if changed:
                    updates[col] = new_ct
            if updates:
                set_sql = ", ".join(f"{k} = %s" for k in updates) + ", updated_at = %s"
                conn.execute(f"UPDATE wish_drafts SET {set_sql} WHERE id = %s", (*updates.values(), now, d["id"]))
                counts["drafts"] += 1

        # 3) sealed_wishes: legacy aad `seal:{seat_id}:{owner_user_id}` -> `sealed_wishes:{seat_id}:{owner_user_id}:{field}`
        seals = conn.execute("SELECT * FROM sealed_wishes WHERE deleted_by_owner = FALSE").fetchall()
        for s in seals:
            sid, oid = int(s["seat_id"]), int(s["owner_user_id"])
            old_aad = f"seal:{sid}:{oid}"
            updates = {}
            for col, field in [
                ("original_input_encrypted", "original_input"),
                ("qa_history_encrypted", "qa_history"),
                ("ai_analysis_encrypted", "ai_analysis"),
                ("revisit_question_encrypted", "revisit_q"),
                ("revisit_old_answer_encrypted", "revisit_a"),
                ("final_wish_encrypted", "final_wish"),
            ]:
                new_ct, changed = _try_reencrypt(cipher, s[col], legacy_aad=old_aad, new_aad=f"sealed_wishes:{sid}:{oid}:{field}")
                if changed:
                    updates[col] = new_ct
            if updates:
                set_sql = ", ".join(f"{k} = %s" for k in updates)
                conn.execute(f"UPDATE sealed_wishes SET {set_sql} WHERE id = %s", (*updates.values(), s["id"]))
                counts["sealed_wishes"] += 1

        # 4) gifted_wishes: legacy `gift:{exp_id}:{seat_id}` -> `gifted_wishes:{exp_id}:{seat_id}:body`
        for g in conn.execute("SELECT * FROM gifted_wishes").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher,
                g["body_encrypted"],
                legacy_aad=f"gift:{g['experience_id']}:{g['seat_id']}",
                new_aad=f"gifted_wishes:{g['experience_id']}:{g['seat_id']}:body",
            )
            if changed:
                conn.execute("UPDATE gifted_wishes SET body_encrypted = %s, updated_at = %s WHERE id = %s", (new_ct, now, g["id"]))
                counts["gifted_wishes"] += 1

        # 5) sealed_notes: legacy `note:{exp_id}:{sender}:{recipient}` -> `sealed_notes:{exp_id}:{sender}:{recipient}:body`
        for n in conn.execute("SELECT * FROM sealed_notes WHERE body_encrypted <> ''").fetchall():
            if n["status"] == "BOUND" and n["recipient_user_id"] is not None:
                old_aad = f"note:{n['experience_id']}:{n['sender_user_id']}:{n['recipient_user_id']}"
                new_aad = f"sealed_notes:{n['experience_id']}:{n['sender_user_id']}:{n['recipient_user_id']}:body"
            elif n["status"] == "PENDING_CLAIM" and n["attached_invite_id"] is not None:
                old_aad = f"note_inv:{n['attached_invite_id']}"
                new_aad = f"sealed_notes:inv:{n['attached_invite_id']}:body"
            else:
                continue
            new_ct, changed = _try_reencrypt(cipher, n["body_encrypted"], legacy_aad=old_aad, new_aad=new_aad)
            if changed:
                conn.execute("UPDATE sealed_notes SET body_encrypted = %s, updated_at = %s WHERE id = %s", (new_ct, now, n["id"]))
                counts["sealed_notes"] += 1

        # 6) sms_subscriptions: legacy `smssub:{exp_id}:{user_id}` -> `sms_subscriptions:{exp_id}:{user_id}:phone`
        for sub in conn.execute("SELECT * FROM sms_subscriptions WHERE phone_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher,
                sub["phone_encrypted"],
                legacy_aad=f"smssub:{sub['experience_id']}:{sub['user_id']}",
                new_aad=f"sms_subscriptions:{sub['experience_id']}:{sub['user_id']}:phone",
            )
            if changed:
                conn.execute("UPDATE sms_subscriptions SET phone_encrypted = %s, updated_at = %s WHERE id = %s", (new_ct, now, sub["id"]))
                counts["sms_subscriptions"] += 1

        if any(counts.values()):
            import json
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, metadata_json, created_at)
                VALUES ('SYSTEM', 'MIGRATOR', 'LEGACY_CIPHERTEXT_AAD_UPGRADED', 'DATABASE', 'ALL', %s::jsonb, %s)
                """,
                (json.dumps(counts), now),
            )
    return counts
