from __future__ import annotations

import argparse
import json
import logging
from functools import partial
from typing import Any

from psycopg.types.json import Jsonb

from .clock import Clock
from .config import load_hope_settings
from .crypto import CryptoError, FieldCipher, normalize_cn_phone
from .pg import MIGRATIONS_DIR, PgDatabase

logger = logging.getLogger("hope.crypto_migrate")


def _try_reencrypt(
    cipher: FieldCipher,
    raw_ct: str,
    *,
    legacy_aads: list[str],
    new_aad: str,
) -> tuple[str, bool]:
    """
    Controlled migration helper:
    - If already decryptable under new_aad -> no-op.
    - Otherwise try known legacy_aads in order and re-encrypt strictly under new_aad.
    """
    if not raw_ct:
        return "", False
    try:
        plain=cipher.decrypt_text(raw_ct, aad=new_aad)
        if raw_ct.startswith("v1:"+cipher.primary_key_id+":"):
            return raw_ct,False
        return cipher.encrypt_text(plain,aad=new_aad),True
    except CryptoError:
        pass
    for old_aad in legacy_aads:
        try:
            plain = cipher.decrypt_text(raw_ct, aad=old_aad)
            return cipher.encrypt_text(plain, aad=new_aad), True
        except CryptoError:
            continue
    raise CryptoError("字段密文未能用受控密钥验证；未记录字段上下文或用户标识") from None


def _cas_update_cols(
    conn: Any,
    table: str,
    row_id: int,
    orig_row: dict[str, Any],
    updates: dict[str, Any],
    *,
    now: Any,
    has_updated_at: bool = True,
    verify_only: bool = False,
) -> bool:
    """Optimistic CAS update: only overwrites if every mutated column still matches the value we read!"""
    if not updates:
        return False
    if verify_only:
        return True
    set_parts = [f"{col} = %s" for col in updates]
    params: list[Any] = [Jsonb(value) if col.endswith("_json") else value for col, value in updates.items()]
    if has_updated_at:
        set_parts.append("updated_at = %s")
        params.append(now)
    where_parts = ["id = %s"]
    params.append(row_id)
    for col in updates:
        where_parts.append(f"{col} IS NOT DISTINCT FROM %s")
        params.append(Jsonb(orig_row[col]) if col.endswith("_json") else orig_row[col])
    sql = f"UPDATE {table} SET {', '.join(set_parts)} WHERE {' AND '.join(where_parts)}"
    cur = conn.execute(sql, tuple(params))
    if cur.rowcount != 1:
        raise CryptoError(f"Ciphertext migration conflict: table={table}, id={row_id}; no changes committed")
    return True


def migrate_legacy_ciphertexts_to_field_aad(
    pg: PgDatabase,
    cipher: FieldCipher,
    clock: Clock,
    *,
    verify_only: bool = False,
) -> dict[str, int]:
    """
    Fixes R04 & I04:
    Full-resource, full-field controlled migration from early 0001/M1-M4 AADs & plaintext
    columns into strict per-field AADs, using optimistic ciphertext CAS on every update.
    Recommended runbook: stop writers -> backup -> run `python -m app.hope.crypto_migrate` -> verify -> resume.
    """
    now = clock.now_utc()
    counts = {
        "distributors": 0,
        "seat_memos": 0,
        "drafts": 0,
        "ai_turns": 0,
        "sealed_wishes": 0,
        "gifted_wishes": 0,
        "gift_claim_requests": 0,
        "sealed_notes": 0,
        "shared_sentences": 0,
        "shared_responses": 0,
        "free_blessings": 0,
        "wish_openings": 0,
        "wish_outcomes": 0,
        "sms_subscriptions": 0,
    }
    apply_update = partial(_cas_update_cols, verify_only=verify_only)

    with pg.transaction("api") as conn:
        if verify_only:
            # A verification run must never apply pending DDL or write data.
            # A consistent snapshot avoids using exclusive writer locks.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            safe = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL AS present").fetchone()
            packaged = {path.name for path in MIGRATIONS_DIR.glob("*.sql")}
            if not safe["present"] or not packaged or {
                row["version"] for row in conn.execute("SELECT version FROM schema_migrations")
            } != packaged:
                raise RuntimeError("请先应用完整的正式 SQL 迁移；仅校验不会执行 SQL 迁移")
        else:
            # This is an OFFLINE upgrade. Table locks also make accidental concurrent
            # writers fail safely instead of restoring content that a deletion just erased.
            conn.execute("SET LOCAL lock_timeout = '5s'")
            conn.execute("""
                LOCK TABLE ai_turns, distributors, experiences, free_blessings, gift_claim_requests, gifted_wishes,
                    sealed_notes, sealed_wishes, seats, shared_responses, shared_sentences,
                    sms_subscriptions, wish_drafts, wish_openings, wish_outcomes
                IN EXCLUSIVE MODE
            """)
        # Vendor phone/name AADs were already field-specific in the early layout.
        for dist in conn.execute("SELECT * FROM distributors").fetchall():
            updates={}
            for col, field in [("phone_encrypted", "phone"), ("real_name_encrypted", "name")]:
                value,changed=_try_reencrypt(cipher, dist[col], legacy_aads=[], new_aad=f"dist:{dist['openid']}:{field}")
                if changed: updates[col]=value
            if apply_update(conn,"distributors",dist["id"],dist,updates,now=now):
                counts["distributors"]+=1

        # 1) seats: legacy plaintext `buyer_private_memo` OR old `seat_memo:{sid}:{buyer_uid}` -> `seats:{sid}:{buyer_uid}:memo`
        has_old_memo = conn.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'seats' AND column_name = 'buyer_private_memo'
            """
        ).fetchone()
        if has_old_memo:
            rows = conn.execute(
                """
                SELECT s.id, s.buyer_private_memo, s.buyer_private_memo_encrypted, e.buyer_user_id
                FROM seats s JOIN experiences e ON e.id = s.experience_id
                WHERE s.buyer_private_memo <> ''
                """
            ).fetchall()
            for r in rows:
                if r["buyer_private_memo_encrypted"]:
                    enc, _ = _try_reencrypt(
                        cipher, r["buyer_private_memo_encrypted"],
                        legacy_aads=[f"seat_memo:{r['id']}:{r['buyer_user_id']}"],
                        new_aad=f"seats:{r['id']}:{r['buyer_user_id']}:memo",
                    )
                else:
                    enc = cipher.encrypt_text(r["buyer_private_memo"], aad=f"seats:{r['id']}:{r['buyer_user_id']}:memo")
                if apply_update(
                    conn, "seats", int(r["id"]), r,
                    {"buyer_private_memo_encrypted": enc, "buyer_private_memo": ""},
                    now=now,
                ):
                    counts["seat_memos"] += 1

        for r in conn.execute(
            """
            SELECT s.id, s.buyer_private_memo_encrypted, e.buyer_user_id
            FROM seats s JOIN experiences e ON e.id = s.experience_id
            WHERE s.buyer_private_memo_encrypted <> ''
            """
        ).fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, r["buyer_private_memo_encrypted"],
                legacy_aads=[f"seat_memo:{r['id']}:{r['buyer_user_id']}"],
                new_aad=f"seats:{r['id']}:{r['buyer_user_id']}:memo",
            )
            if changed and apply_update(conn, "seats", int(r["id"]), r, {"buyer_private_memo_encrypted": new_ct}, now=now):
                counts["seat_memos"] += 1

        # 2) wish_drafts: `draft:{sid}` -> `wish_drafts:{sid}:{field}`
        for d in conn.execute("SELECT * FROM wish_drafts").fetchall():
            sid = int(d["seat_id"])
            updates: dict[str, Any] = {}
            for col, field in [
                ("original_input_encrypted", "original_input"),
                ("current_wish_encrypted", "current_wish"),
                ("ai_analysis_encrypted", "ai_analysis"),
                ("ai_candidate_encrypted", "ai_candidate"),
                ("slots_encrypted", "slots"),
                ("reply_encrypted", "reply"),
            ]:
                new_ct, changed = _try_reencrypt(cipher, d[col], legacy_aads=[f"draft:{sid}"], new_aad=f"wish_drafts:{sid}:{field}")
                if changed:
                    updates[col] = new_ct
            if updates and apply_update(conn, "wish_drafts", int(d["id"]), d, updates, now=now):
                counts["drafts"] += 1

        # 3) ai_turns: old `aiturn:{sid}:{step}` / `aiturn_opt:...` / `aiturn_meta:...` + wipe legacy plaintext options_json/metadata_json
        has_opt_json = conn.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'ai_turns' AND column_name = 'options_json'
            """
        ).fetchone() is not None
        has_meta_json = conn.execute(
            """
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'ai_turns' AND column_name = 'metadata_json'
            """
        ).fetchone() is not None

        for t in conn.execute("SELECT * FROM ai_turns").fetchall():
            sid, step, req_id = int(t["seat_id"]), int(t["step_no"]), str(t["request_id"])
            updates = {}
            new_c, ch_c = _try_reencrypt(
                cipher, t["content_encrypted"],
                legacy_aads=[f"aiturn:{sid}:{step}"],
                new_aad=f"ai_turns:{sid}:{step}:content",
            )
            if ch_c:
                updates["content_encrypted"] = new_c
            if t["options_encrypted"]:
                new_o, ch_o = _try_reencrypt(
                    cipher, t["options_encrypted"],
                    legacy_aads=[f"aiturn_opt:{sid}:{step}"],
                    new_aad=f"ai_turns:{sid}:{step}:options",
                )
                if ch_o:
                    updates["options_encrypted"] = new_o
            if has_opt_json:
                opts = t["options_json"]
                if not isinstance(opts, list):
                    raise CryptoError(f"Invalid legacy options_json: ai_turns id={t['id']}")
                if opts and not t["options_encrypted"]:
                    updates["options_encrypted"] = cipher.encrypt_json(opts, aad=f"ai_turns:{sid}:{step}:options")
                if opts:
                    updates["options_json"] = []

            if t["metadata_encrypted"]:
                new_m, ch_m = _try_reencrypt(
                    cipher, t["metadata_encrypted"],
                    legacy_aads=[f"aiturn_meta:{sid}:{req_id}"],
                    new_aad=f"ai_turns:{sid}:{req_id}:meta",
                )
                if ch_m:
                    updates["metadata_encrypted"] = new_m
            if has_meta_json:
                meta = t["metadata_json"]
                if not isinstance(meta, dict):
                    raise CryptoError(f"Invalid legacy metadata_json: ai_turns id={t['id']}")
                if meta and not t["metadata_encrypted"]:
                    updates["metadata_encrypted"] = cipher.encrypt_json(meta, aad=f"ai_turns:{sid}:{req_id}:meta")
                if meta:
                    updates["metadata_json"] = {}

            if updates and apply_update(conn, "ai_turns", int(t["id"]), t, updates, now=now, has_updated_at=False):
                counts["ai_turns"] += 1

        # 4) sealed_wishes: `seal:{sid}:{oid}` -> `sealed_wishes:{sid}:{oid}:{field}`
        for s in conn.execute("SELECT * FROM sealed_wishes WHERE deleted_by_owner = FALSE").fetchall():
            sid, oid = int(s["seat_id"]), int(s["owner_user_id"])
            updates = {}
            for col, field in [
                ("original_input_encrypted", "original_input"),
                ("qa_history_encrypted", "qa_history"),
                ("ai_analysis_encrypted", "ai_analysis"),
                ("revisit_question_encrypted", "revisit_q"),
                ("revisit_old_answer_encrypted", "revisit_a"),
                ("final_wish_encrypted", "final_wish"),
            ]:
                new_ct, changed = _try_reencrypt(cipher, s[col], legacy_aads=[f"seal:{sid}:{oid}"], new_aad=f"sealed_wishes:{sid}:{oid}:{field}")
                if changed:
                    updates[col] = new_ct
            if updates and apply_update(conn, "sealed_wishes", int(s["id"]), s, updates, now=now, has_updated_at=False):
                counts["sealed_wishes"] += 1

        # 5) gifted_wishes: `gift:{eid}:{sid}` -> `gifted_wishes:{eid}:{sid}:body`
        for g in conn.execute("SELECT * FROM gifted_wishes WHERE body_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, g["body_encrypted"],
                legacy_aads=[f"gift:{g['experience_id']}:{g['seat_id']}"],
                new_aad=f"gifted_wishes:{g['experience_id']}:{g['seat_id']}:body",
            )
            if changed and apply_update(conn, "gifted_wishes", int(g["id"]), g, {"body_encrypted": new_ct}, now=now):
                counts["gifted_wishes"] += 1

        # A claim's ciphertext and HMAC must rotate together. Preserve the
        # currently issued six-digit code, failed-attempt budget and expiry.
        # Expired/invalidated requests cannot verify; historical backups
        # still require their original key rings, as described in the runbook.
        for q in conn.execute("""SELECT id,gifted_wish_id,applicant_user_id,card_token,verify_code,verify_code_encrypted
              FROM gift_claim_requests WHERE status='PENDING' AND expires_at>%s""",(now,)).fetchall():
            salt = f"gift-verify:{q['gifted_wish_id']}:{q['applicant_user_id']}:{q['card_token']}"
            try:
                plain=cipher.decrypt_text(q["verify_code_encrypted"],aad=salt)
                if not plain or not cipher.verify_code_hash(plain,salt,q["verify_code"]):
                    raise CryptoError("活动礼物核对凭据不一致")
                expected=cipher.hash_code(plain,salt)
                encrypted,changed=_try_reencrypt(cipher,q["verify_code_encrypted"],legacy_aads=[],new_aad=salt)
            except CryptoError:
                raise CryptoError("活动礼物核对凭据未能验证；请保留原钥并核对或重签有效申请") from None
            if changed or expected!=q["verify_code"]:
                if apply_update(conn,"gift_claim_requests",int(q["id"]),q,
                       {"verify_code":expected,"verify_code_encrypted":encrypted},now=now,has_updated_at=False):
                    counts["gift_claim_requests"]+=1

        # 6) sealed_notes: `note:{eid}:{sender}:{recip}` / `note_inv:{inv}` -> `sealed_notes:...:body`
        for n in conn.execute("SELECT * FROM sealed_notes WHERE body_encrypted <> ''").fetchall():
            if n["status"] == "BOUND" and n["recipient_user_id"] is not None:
                old_aad = f"note:{n['experience_id']}:{n['sender_user_id']}:{n['recipient_user_id']}"
                new_aad = f"sealed_notes:{n['experience_id']}:{n['sender_user_id']}:{n['recipient_user_id']}:body"
            elif n["status"] == "PENDING_CLAIM" and n["attached_invite_id"] is not None:
                old_aad = f"note_inv:{n['attached_invite_id']}"
                new_aad = f"sealed_notes:inv:{n['attached_invite_id']}:body"
            else:
                continue
            new_ct, changed = _try_reencrypt(cipher, n["body_encrypted"], legacy_aads=[old_aad], new_aad=new_aad)
            if changed and apply_update(conn, "sealed_notes", int(n["id"]), n, {"body_encrypted": new_ct}, now=now):
                counts["sealed_notes"] += 1

        # 7) shared_sentences: `share:{sid}:{target}:{ver}` -> `shared_sentences:{sid}:{target}:{ver}:sentence`
        for ss in conn.execute("SELECT * FROM shared_sentences WHERE sentence_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, ss["sentence_encrypted"],
                legacy_aads=[f"share:{ss['seat_id']}:{ss['target_user_id']}:{ss['draft_version']}"],
                new_aad=f"shared_sentences:{ss['seat_id']}:{ss['target_user_id']}:{ss['draft_version']}:sentence",
            )
            if changed and apply_update(conn, "shared_sentences", int(ss["id"]), ss, {"sentence_encrypted": new_ct}, now=now):
                counts["shared_sentences"] += 1

        # 8) shared_responses: `sresp:{ss_id}:{resp_uid}` -> `shared_responses:{ss_id}:{resp_uid}:body`
        for sr in conn.execute("SELECT * FROM shared_responses WHERE body_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, sr["body_encrypted"],
                legacy_aads=[f"sresp:{sr['shared_sentence_id']}:{sr['responder_user_id']}"],
                new_aad=f"shared_responses:{sr['shared_sentence_id']}:{sr['responder_user_id']}:body",
            )
            if changed and apply_update(conn, "shared_responses", int(sr["id"]), sr, {"body_encrypted": new_ct}, now=now):
                counts["shared_responses"] += 1

        # 9) free_blessings: `blessing:{sw_id}:{author_uid}` -> `free_blessings:{sw_id}:{author_uid}:body`
        for fb in conn.execute("SELECT * FROM free_blessings WHERE body_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, fb["body_encrypted"],
                legacy_aads=[f"blessing:{fb['sealed_wish_id']}:{fb['author_user_id']}"],
                new_aad=f"free_blessings:{fb['sealed_wish_id']}:{fb['author_user_id']}:body",
            )
            if changed and apply_update(conn, "free_blessings", int(fb["id"]), fb, {"body_encrypted": new_ct}, now=now, has_updated_at=False):
                counts["free_blessings"] += 1

        # 10) wish_openings: `open:{sw_id}:{uid}` -> `wish_openings:{sw_id}:{uid}:new_answer`
        for wo in conn.execute("SELECT * FROM wish_openings WHERE revisit_new_answer_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, wo["revisit_new_answer_encrypted"],
                legacy_aads=[f"open:{wo['sealed_wish_id']}:{wo['owner_user_id']}"],
                new_aad=f"wish_openings:{wo['sealed_wish_id']}:{wo['owner_user_id']}:new_answer",
            )
            if changed and apply_update(conn, "wish_openings", int(wo["id"]), wo, {"revisit_new_answer_encrypted": new_ct}, now=now):
                counts["wish_openings"] += 1

        # 11) wish_outcomes: `outcome:{sw_id}:{uid}` -> `wish_outcomes:{sw_id}:{uid}:reflection`
        for wout in conn.execute("SELECT * FROM wish_outcomes WHERE reflection_encrypted <> ''").fetchall():
            new_ct, changed = _try_reencrypt(
                cipher, wout["reflection_encrypted"],
                legacy_aads=[f"outcome:{wout['sealed_wish_id']}:{wout['owner_user_id']}"],
                new_aad=f"wish_outcomes:{wout['sealed_wish_id']}:{wout['owner_user_id']}:reflection",
            )
            if changed and apply_update(conn, "wish_outcomes", int(wout["id"]), wout, {"reflection_encrypted": new_ct}, now=now):
                counts["wish_outcomes"] += 1

        # 12) sms_subscriptions: `smssub:{eid}:{uid}` -> `sms_subscriptions:{eid}:{uid}:phone`
        for sub in conn.execute("SELECT * FROM sms_subscriptions WHERE phone_encrypted <> ''").fetchall():
            aad=f"sms_subscriptions:{sub['experience_id']}:{sub['user_id']}:phone"
            try:
                new_ct, changed = _try_reencrypt(cipher, sub["phone_encrypted"],
                    legacy_aads=[f"smssub:{sub['experience_id']}:{sub['user_id']}"], new_aad=aad)
                phone=normalize_cn_phone(cipher.decrypt_text(new_ct,aad=aad))
                # Rotation of the ciphertext and of the lookup identifier
                # may have occurred separately in the past. Verify the
                # existing identifier against the *same* authenticated number.
                if sub["phone_hash"] not in cipher.phone_hash_candidates(phone):
                    raise CryptoError("历史短信订阅指纹不对应")
                new_hash=cipher.hash_phone(phone)
            except CryptoError:
                raise CryptoError("短信订阅原号码或指纹未能验证；保留旧钥并逐笔核对") from None
            if changed or new_hash!=sub["phone_hash"]:
                if apply_update(conn,"sms_subscriptions",int(sub["id"]),sub,
                    {"phone_encrypted":new_ct,"phone_hash":new_hash},now=now,has_updated_at=False):
                    counts["sms_subscriptions"] += 1

        if any(counts.values()) and not verify_only:
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, metadata_json, created_at)
                VALUES ('SYSTEM', 'MIGRATOR', 'LEGACY_CIPHERTEXT_AAD_UPGRADED', 'DATABASE', 'ALL', %s::jsonb, %s)
                """,
                (json.dumps(counts), now),
            )
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="离线升级 HOPE 历史字段密文；须先停写并备份数据库")
    parser.add_argument("--writers-stopped", action="store_true", help="确认已停止 API、Worker 与所有数据库写入方")
    parser.add_argument("--verify-only", action="store_true", help="只校验新 AAD 和旧明文清理，不修改数据库")
    args = parser.parse_args()
    if not args.writers_stopped:
        parser.error("须先停止所有写入方并备份，然后传入 --writers-stopped")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_hope_settings()
    clock = Clock()
    pg = PgDatabase(cfg, clock=clock, run_migrations=not args.verify_only)
    try:
        cipher = cfg.build_cipher()
        counts = migrate_legacy_ciphertexts_to_field_aad(pg, cipher, clock, verify_only=args.verify_only)
        if args.verify_only and any(counts.values()):
            raise CryptoError("仍存在待迁移密文或旧明文副本，请完成迁移后再恢复服务")
        logger.info("HOPE ciphertext AAD migration completed: %s", json.dumps(counts))
    finally:
        pg.close()


if __name__ == "__main__":
    main()
