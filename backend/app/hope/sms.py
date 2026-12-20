from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from .clock import BJ_TZ, Clock, is_unlocked
from .experiences import require_participant_experience
from .config import HopeSettings, validate_sms_mode
from .crypto import FieldCipher, normalize_cn_phone
from .pg import PgDatabase

CN_PHONE_RE = re.compile(r"^1[3-9][0-9]{9}$", re.ASCII)
MAX_VERIFY_ATTEMPTS = 5
MAX_SMS_SEND_ATTEMPTS = 3
MAX_SMS_QUERY_ATTEMPTS = 5


@dataclass
class SmsSendResult:
    status: str  # SENT | UNKNOWN | FAILED
    provider_msg_id: str
    sanitized_meta: str  # Strictly whitelisted, ZERO phone numbers!


class SmsProvider(Protocol):
    name: str

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult: ...

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult: ...

    def query_delivery_status(self, *, provider_msg_id: str, phone: str) -> str: ...  # SENT | FAILED | UNKNOWN


class MockSmsProvider:
    name = "mock"

    def __init__(self, *, fail_unlock: bool = False, unknown_then_sent: bool = False, always_unknown: bool = False) -> None:
        self.fail_unlock = fail_unlock
        self.unknown_then_sent = unknown_then_sent
        self.always_unknown = always_unknown
        self.sent_codes: dict[str, str] = {}
        self.sent_reminders: list[dict[str, Any]] = []
        self._msg_statuses: dict[str, str] = {}

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult:
        self.sent_codes[phone] = code
        msg_id = f"mock_verify_{secrets.token_hex(6)}"
        self._msg_statuses[msg_id] = "SENT"
        return SmsSendResult(status="SENT", provider_msg_id=msg_id, sanitized_meta='{"code":"Ok"}')

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult:
        msg_id = f"mock_rem_{secrets.token_hex(6)}"
        if self.fail_unlock:
            self._msg_statuses[msg_id] = "FAILED"
            return SmsSendResult(status="FAILED", provider_msg_id=msg_id, sanitized_meta='{"code":"MockFail"}')
        self.sent_reminders.append({"phone": phone, "unlock_date": unlock_date_str, "home_url": home_url, "msg_id": msg_id})
        if self.always_unknown:
            self._msg_statuses[msg_id] = "UNKNOWN"
            return SmsSendResult(status="UNKNOWN", provider_msg_id=msg_id, sanitized_meta='{"code":"Timeout"}')
        if self.unknown_then_sent:
            self._msg_statuses[msg_id] = "SENT"
            return SmsSendResult(status="UNKNOWN", provider_msg_id=msg_id, sanitized_meta='{"code":"Timeout"}')
        self._msg_statuses[msg_id] = "SENT"
        return SmsSendResult(status="SENT", provider_msg_id=msg_id, sanitized_meta='{"code":"Ok"}')

    def query_delivery_status(self, *, provider_msg_id: str, phone: str) -> str:
        return self._msg_statuses.get(provider_msg_id, "UNKNOWN")


def build_tc3_headers(
    *,
    secret_id: str,
    secret_key: str,
    action: str,
    payload: dict[str, Any],
    timestamp: int | None = None,
) -> tuple[dict[str, str], bytes]:
    """
    Fix B11: Strictly uses UTC epoch (`int(time.time())`) and `datetime.fromtimestamp(ts, tz=timezone.utc)`
    so TC3-HMAC-SHA256 signatures are 100% immune to local OS timezone (e.g. TZ=Asia/Shanghai)!
    """
    host = "sms.tencentcloudapi.com"
    service = "sms"
    ts = int(time.time()) if timestamp is None else int(timestamp)
    date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
    body_str = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    hashed_payload = hashlib.sha256(body_str.encode("utf-8")).hexdigest()
    canonical_headers = f"content-type:application/json; charset=utf-8\nhost:{host}\n"
    signed_headers = "content-type;host"
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date_str}/{service}/tc3_request"
    string_to_sign = (
        f"TC3-HMAC-SHA256\n{ts}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _sign(("TC3" + secret_key).encode("utf-8"), date_str)
    k_service = _sign(k_date, service)
    k_signing = _sign(k_service, "tc3_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    auth = (
        f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    headers = {
        "Authorization": auth,
        "Content-Type": "application/json; charset=utf-8",
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": "2021-01-11",
        "X-TC-Region": "ap-guangzhou",
    }
    return headers, body_str.encode("utf-8")


def _sanitize_tencent_send_meta(status: int, data: dict[str, Any]) -> tuple[str, str, str]:
    """Fix B12: Extract ONLY whitelisted status/code/serial_no — NEVER log PhoneNumber or raw body!"""
    resp = data.get("Response") if isinstance(data.get("Response"), dict) else {}
    req_id = str(resp.get("RequestId", ""))[:64]
    err_obj = resp.get("Error") if isinstance(resp.get("Error"), dict) else None
    if err_obj:
        code = str(err_obj.get("Code", "ERROR"))[:64]
        meta = json.dumps({"http": status, "code": code, "request_id": req_id})
        return ("FAILED" if status < 500 else "UNKNOWN"), "", meta

    send_set = resp.get("SendStatusSet")
    if status == 200 and isinstance(send_set, list) and send_set:
        first = send_set[0] if isinstance(send_set[0], dict) else {}
        code = str(first.get("Code", ""))[:64]
        serial = str(first.get("SerialNo", ""))[:64]
        meta = json.dumps({"http": status, "code": code, "serial_no": serial, "request_id": req_id})
        if code == "Ok":
            return "SENT", serial, meta
        return "FAILED", serial, meta

    meta = json.dumps({"http": status, "code": "UNKNOWN_RESPONSE", "request_id": req_id})
    return ("UNKNOWN" if status >= 500 else "FAILED"), "", meta


class TencentCloudSmsProvider:
    name = "tencent"

    def __init__(self, cfg: HopeSettings) -> None:
        validate_sms_mode(cfg)
        if cfg.mock_mode:
            raise ValueError("模拟环境禁止初始化真实短信客户端")
        self.cfg = cfg

    def _tc3_request(self, action: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        headers, body_bytes = build_tc3_headers(
            secret_id=self.cfg.sms_secret_id,
            secret_key=self.cfg.sms_secret_key,
            action=action,
            payload=payload,
        )
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post("https://sms.tencentcloudapi.com/", headers=headers, content=body_bytes)
                return r.status_code, r.json()
        except Exception:
            return 503, {"Response": {"Error": {"Code": "NETWORK_ERROR"}}}

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult:
        status, data = self._tc3_request(
            "SendSms",
            {
                "PhoneNumberSet": [f"+86{phone}"],
                "SmsSdkAppId": self.cfg.sms_app_id,
                "SignName": self.cfg.sms_sign_name,
                "TemplateId": self.cfg.sms_template_id_verify,
                "TemplateParamSet": [code, "5"],
            },
        )
        st, serial, meta = _sanitize_tencent_send_meta(status, data)
        return SmsSendResult(status=st, provider_msg_id=serial, sanitized_meta=meta)

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult:
        status, data = self._tc3_request(
            "SendSms",
            {
                "PhoneNumberSet": [f"+86{phone}"],
                "SmsSdkAppId": self.cfg.sms_app_id,
                "SignName": self.cfg.sms_sign_name,
                "TemplateId": self.cfg.sms_template_id_unlock,
                "TemplateParamSet": [unlock_date_str],
            },
        )
        st, serial, meta = _sanitize_tencent_send_meta(status, data)
        return SmsSendResult(status=st, provider_msg_id=serial, sanitized_meta=meta)

    def query_delivery_status(self, *, provider_msg_id: str, phone: str) -> str:
        """Fix B10: Query Tencent PullSmsSendStatusByPhoneNumber by SerialNo before deciding retry/failure."""
        if not provider_msg_id:
            return "UNKNOWN"
        begin_ts = int(time.time()) - 86400
        status, data = self._tc3_request(
            "PullSmsSendStatusByPhoneNumber",
            {
                "BeginTime": begin_ts,
                "Offset": 0,
                "Limit": 20,
                "PhoneNumber": f"+86{phone}",
                "SmsSdkAppId": self.cfg.sms_app_id,
            },
        )
        if status != 200:
            return "UNKNOWN"
        items = data.get("Response", {}).get("PullSmsSendStatusSet") or []
        for item in items:
            if isinstance(item, dict) and str(item.get("SerialNo", "")) == provider_msg_id:
                rep = str(item.get("ReportStatus", "")).upper()
                if rep == "SUCCESS":
                    return "SENT"
                if rep == "FAIL":
                    return "FAILED"
        return "UNKNOWN"


def _user_has_unlockable_content(conn: Any, experience_id: int, user_id: int) -> bool:
    checks = [
        ("SELECT 1 FROM sealed_wishes WHERE experience_id = %s AND owner_user_id = %s AND deleted_by_owner = FALSE LIMIT 1", (experience_id, user_id)),
        ("SELECT 1 FROM sealed_notes WHERE experience_id = %s AND recipient_user_id = %s AND status = 'BOUND' LIMIT 1", (experience_id, user_id)),
        ("SELECT 1 FROM gifted_wishes WHERE experience_id = %s AND (recipient_user_id = %s OR author_user_id = %s) LIMIT 1", (experience_id, user_id, user_id)),
        ("SELECT 1 FROM shared_sentences WHERE experience_id = %s AND (target_user_id = %s OR author_user_id = %s) AND status = 'LOCKED' LIMIT 1", (experience_id, user_id, user_id)),
    ]
    for sql, params in checks:
        if conn.execute(sql, params).fetchone() is not None:
            return True
    return False


def _advisory_key(prefix: str, val: str) -> int:
    digest = hashlib.sha256(f"{prefix}:{val}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class SmsReminderService:
    """
    Fixes B10, B11, B12, I05:
    - Atomic advisory-locked rate limiting per user AND per phone_hash;
    - Persisted verification attempt lockout (committed even on wrong code!);
    - Atomic worker lease (ACTIVE/UNKNOWN_PENDING_QUERY -> SENDING with lease_owner/lease_until/lease_version);
    - UNKNOWN strictly enters UNKNOWN_PENDING_QUERY (query-only, NEVER resends!) with bounded query budget;
    - Optimistic consent version check prevents overwriting concurrent user cancellation;
    - Sanitized metadata only in sms_delivery_logs (ZERO phone numbers in logs!).
    """

    def __init__(
        self,
        pg: PgDatabase,
        cipher: FieldCipher,
        cfg: HopeSettings,
        clock: Clock,
        provider: SmsProvider | None = None,
    ) -> None:
        self.pg = pg
        self.cipher = cipher
        self.cfg = cfg
        self.clock = clock
        validate_sms_mode(cfg)
        if provider is not None:
            if cfg.mock_mode and (isinstance(provider, TencentCloudSmsProvider) or getattr(provider, "name", None) == "tencent"):
                raise ValueError("模拟环境禁止注入真实短信客户端")
            self.provider: SmsProvider = provider
        elif cfg.mock_mode:
            self.provider = MockSmsProvider()
        else:
            self.provider = TencentCloudSmsProvider(cfg)

    def request_verification_code(self, *, user_id: int, phone: str, experience_id: int | None = None) -> dict[str, Any]:
        if not self.cfg.sms_verify_day_budget:
            raise HTTPException(503, "验证码服务暂未开放，可以不订阅短信")
        if experience_id is None and not self.cfg.mock_mode:
            raise HTTPException(400, "请先选择要订阅的体验")
        try:
            phone = normalize_cn_phone(phone)
        except Exception as exc:
            raise HTTPException(400, "请输入有效的 11 位中国大陆手机号") from exc

        now = self.clock.now_utc()
        code = f"{secrets.randbelow(900000) + 100000}"
        phone_hash = self.cipher.hash_phone(phone)
        phone_candidates = self.cipher.phone_hash_candidates(phone)
        code_hash = self.cipher.hash_code(code, salt=f"smsv:{user_id}:{phone_hash}")

        with self.pg.transaction("api") as conn:
            if experience_id is not None:
                exp = require_participant_experience(conn, experience_id, user_id)
                if is_unlocked(exp["unlock_date"], now):
                    raise HTTPException(400, "已到开封日，无须订阅短信")
            # Reserve a daily slot in the same transaction as the verification, BEFORE provider I/O.
            # Failed/unknown sends still consume one slot. No DB lock is held across the send.
            day_start = now.astimezone(BJ_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_advisory_key("sms_budget", day_start.date().isoformat()),))
            counts = conn.execute("""SELECT count(*) AS total,
                  count(*) FILTER (WHERE user_id=%s) AS per_user,
                  count(*) FILTER (WHERE phone_hash=ANY(%s)) AS per_phone
                  FROM sms_verifications WHERE created_at >= %s AND created_at < %s""",
                  (user_id, phone_candidates, day_start, day_start + timedelta(days=1))).fetchone()
            if (counts["total"] >= self.cfg.sms_verify_day_budget or counts["per_user"] >= self.cfg.sms_verify_user_day_limit
                    or counts["per_phone"] >= self.cfg.sms_verify_phone_day_limit):
                raise HTTPException(429, "今日验证码发送额度已用完；无需短信也可使用")
            # Fix I05: atomic per-user AND per-phone advisory locks (sorted to prevent deadlock!)
            lk1, lk2 = sorted((_advisory_key("sms_u", str(user_id)), _advisory_key("sms_p", phone)))
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lk1,))
            if lk2 != lk1:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (lk2,))

            recent_user = conn.execute(
                "SELECT id FROM sms_verifications WHERE user_id = %s AND created_at > %s LIMIT 1",
                (user_id, now - timedelta(seconds=60)),
            ).fetchone()
            if recent_user is not None:
                raise HTTPException(429, "验证码发送过于频繁，请 60 秒后再试")

            recent_phone = conn.execute(
                "SELECT id FROM sms_verifications WHERE phone_hash = ANY(%s) AND created_at > %s LIMIT 1",
                (phone_candidates, now - timedelta(seconds=60)),
            ).fetchone()
            if recent_phone is not None:
                raise HTTPException(429, "该手机号验证码请求过于频繁，请 60 秒后再试")

            row = conn.execute(
                """
                INSERT INTO sms_verifications (
                    user_id, phone_hash, code_hash,
                    purpose, attempts, expires_at, created_at, experience_id
                )
                VALUES (%s, %s, %s, 'REMINDER_OPT_IN', 0, %s, %s, %s)
                RETURNING id
                """,
                (user_id, phone_hash, code_hash, now + timedelta(minutes=5), now, experience_id),
            ).fetchone()
            assert row is not None
            vid = int(row["id"])

        send_res = self.provider.send_verification_code(phone, code)
        with self.pg.transaction("api") as conn:
            conn.execute(
                """
                INSERT INTO sms_delivery_logs (subscription_id, purpose, provider, provider_msg_id, status, response_body, created_at)
                VALUES (NULL, 'VERIFY_CODE', %s, %s, %s, %s, %s)
                """,
                (self.provider.name, send_res.provider_msg_id, send_res.status, send_res.sanitized_meta[:500], now),
            )
        if send_res.status == "FAILED":
            raise HTTPException(502, "验证码发送失败，请稍后重试；不订阅短信也不影响按时开封")
        return {"verification_id": vid, "expires_in_seconds": 300}

    def subscribe_unlock_reminder(
        self,
        *,
        user_id: int,
        experience_id: int,
        phone: str,
        code: str,
    ) -> dict[str, Any]:
        try:
            phone = normalize_cn_phone(phone)
        except Exception as exc:
            raise HTTPException(400, "请输入有效手机号和短信验证码") from exc
        code = code.strip()
        if not code:
            raise HTTPException(400, "请输入短信验证码")

        now = self.clock.now_utc()
        phone_hash = self.cipher.hash_phone(phone)
        phone_candidates = self.cipher.phone_hash_candidates(phone)

        # Verify code with committed attempt tracking (so failed attempts don't roll back!)
        wrong_code_error: str | None = None
        result_data: dict[str, Any] | None = None
        with self.pg.transaction("api") as conn:
            exp = require_participant_experience(conn, experience_id, user_id)
            if is_unlocked(exp["unlock_date"], now):
                raise HTTPException(400, "已到开封日，可直接打开查看，无须订阅过期短信")

            ver = conn.execute(
                """
                SELECT id, phone_hash, code_hash, attempts FROM sms_verifications
                WHERE user_id = %s AND phone_hash = ANY(%s) AND verified_at IS NULL AND expires_at > %s
                  AND (experience_id = %s OR (%s AND experience_id IS NULL))
                ORDER BY created_at DESC LIMIT 1
                FOR UPDATE
                """,
                (user_id, phone_candidates, now, experience_id, self.cfg.mock_mode),
            ).fetchone()
            if ver is None:
                raise HTTPException(400, "验证码错误或已过期")
            if int(ver["attempts"]) >= MAX_VERIFY_ATTEMPTS:
                wrong_code_error = "验证码错误次数过多，请重新获取验证码"
            elif not self.cipher.verify_code_hash(code, f"smsv:{user_id}:{ver['phone_hash']}", ver["code_hash"]):
                new_att = int(ver["attempts"]) + 1
                conn.execute(
                    """
                    UPDATE sms_verifications
                    SET attempts = %s
                    WHERE id = %s
                    """,
                    (new_att, ver["id"]),
                )
                wrong_code_error = "验证码错误" if new_att < MAX_VERIFY_ATTEMPTS else "验证码错误次数过多，请重新获取验证码"
            else:
                conn.execute("UPDATE sms_verifications SET verified_at = %s WHERE id = %s", (now, ver["id"]))
                phone_enc = self.cipher.encrypt_text(phone, aad=f"sms_subscriptions:{experience_id}:{user_id}:phone")
                sub = conn.execute(
                    """
                    INSERT INTO sms_subscriptions (
                        experience_id, user_id, purpose, unlock_date, phone_hash, phone_encrypted,
                        status, version, consented_at, created_at, updated_at
                    )
                    VALUES (%s, %s, 'UNLOCK_REMINDER', %s, %s, %s, 'ACTIVE', 1, %s, %s, %s)
                    ON CONFLICT (experience_id, user_id, purpose, unlock_date) DO UPDATE
                    SET phone_hash = EXCLUDED.phone_hash,
                        phone_encrypted = EXCLUDED.phone_encrypted,
                        status = CASE WHEN sms_subscriptions.status = 'SENT' THEN 'SENT' ELSE 'ACTIVE' END,
                        version = sms_subscriptions.version + 1,
                        attempts = 0,
                        query_attempts = 0,
                        provider_msg_id = '',
                        next_attempt_at = NULL,
                        consented_at = EXCLUDED.consented_at,
                        cancelled_at = NULL,
                        phone_purged_at = NULL,
                        updated_at = EXCLUDED.updated_at
                    RETURNING id, status, unlock_date
                    """,
                    (experience_id, user_id, exp["unlock_date"], phone_hash, phone_enc, now, now, now),
                ).fetchone()
                assert sub is not None
                result_data = {
                    "subscription_id": int(sub["id"]),
                    "status": sub["status"],
                    "unlock_date": sub["unlock_date"].isoformat(),
                }

        if wrong_code_error is not None:
            raise HTTPException(400, wrong_code_error)
        assert result_data is not None
        return result_data

    def cancel_unlock_reminder(self, *, user_id: int, experience_id: int) -> dict[str, Any]:
        """Fix B10: increments optimistic consent `version` so any in-flight worker CANNOT overwrite CANCELLED!"""
        now = self.clock.now_utc()
        with self.pg.transaction("api") as conn:
            cur = conn.execute(
                """
                UPDATE sms_subscriptions
                SET status = 'CANCELLED',
                    version = version + 1,
                    phone_encrypted = '',
                    lease_until = NULL,
                    cancelled_at = %s,
                    phone_purged_at = %s,
                    updated_at = %s
                WHERE experience_id = %s AND user_id = %s
                  AND status IN ('ACTIVE', 'SENDING', 'UNKNOWN_PENDING_QUERY')
                """,
                (now, now, now, experience_id, user_id),
            )
            return {"cancelled": cur.rowcount > 0, "phone_purged": True}

    def dispatch_due_reminders(self, *, worker_id: str = "sms-worker-1", limit: int = 20) -> list[dict[str, Any]]:
        """
        Fix B10 & B12:
        1) Short TX atomically claims due rows via FOR UPDATE SKIP LOCKED AND sets status='SENDING',
           lease_owner, lease_until, lease_version BEFORE releasing lock!
        2) Rows claimed from UNKNOWN_PENDING_QUERY (or expired SENDING with provider_msg_id) ONLY query
           delivery status — NEVER resend!
        3) Final writeback checks `WHERE id = %s AND lease_version = %s AND version = %s AND status = 'SENDING'`
           so concurrent cancel/phone update is NEVER overwritten!
        """
        today_bj = self.clock.today_bj()
        now = self.clock.now_utc()
        lease_until = now + timedelta(seconds=60)
        home_url = f"{self.cfg.public_base_url.rstrip('/')}/h5"

        claimed: list[dict[str, Any]] = []
        with self.pg.transaction("worker") as conn:
            rows = conn.execute(
                """
                SELECT * FROM sms_subscriptions
                WHERE unlock_date <= %s
                  AND (
                      (status IN ('ACTIVE', 'UNKNOWN_PENDING_QUERY') AND (next_attempt_at IS NULL OR next_attempt_at <= %s))
                      OR (status = 'SENDING' AND lease_until IS NOT NULL AND lease_until <= %s)
                  )
                ORDER BY unlock_date ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
                """,
                (today_bj, now, now, limit),
            ).fetchall()

            for r in rows:
                if not r["phone_encrypted"] or not _user_has_unlockable_content(conn, int(r["experience_id"]), int(r["user_id"])):
                    conn.execute(
                        """
                        UPDATE sms_subscriptions
                        SET status = 'PURGED', phone_encrypted = '', lease_until = NULL,
                            phone_purged_at = %s, last_error = 'NO_UNLOCKABLE_CONTENT', updated_at = %s
                        WHERE id = %s
                        """,
                        (now, now, r["id"]),
                    )
                    continue

                # Fix C08: ANY expired SENDING lease MUST be treated as query_only EVEN IF provider_msg_id is empty!
                # (Never resend after a crash between external send and saving provider_msg_id!)
                is_query_only = bool(r["status"] in ("UNKNOWN_PENDING_QUERY", "SENDING"))
                client_ref = str(r["client_msg_ref"] or "").strip()
                if not is_query_only and not client_ref:
                    client_ref = f"sms_{r['id']}_{secrets.token_hex(6)}"
                new_lease_v = int(r["lease_version"]) + 1
                conn.execute(
                    """
                    UPDATE sms_subscriptions
                    SET status = 'SENDING',
                        client_msg_ref = %s,
                        lease_owner = %s,
                        lease_until = %s,
                        lease_version = %s,
                        updated_at = %s
                    WHERE id = %s AND lease_version = %s
                    """,
                    (client_ref, worker_id, lease_until, new_lease_v, now, r["id"], r["lease_version"]),
                )
                snap = dict(r)
                snap["client_msg_ref"] = client_ref
                snap["lease_version"] = new_lease_v
                snap["query_only"] = is_query_only
                claimed.append(snap)

        results: list[dict[str, Any]] = []
        for sub in claimed:
            sub_id = int(sub["id"])
            lease_v = int(sub["lease_version"])
            consent_v = int(sub["version"])
            phone = self.cipher.decrypt_text(
                sub["phone_encrypted"],
                aad=f"sms_subscriptions:{sub['experience_id']}:{sub['user_id']}:phone",
            )

            if sub["query_only"]:
                # STRICTLY QUERY-ONLY: NEVER resend on UNKNOWN or crashed SENDING!
                now2 = self.clock.now_utc()
                if not sub["provider_msg_id"]:
                    # Crashed before provider_msg_id was persisted -> cannot safely resend without risking duplicate!
                    self._guarded_update(
                        sub_id, lease_v, consent_v,
                        status="FAILED_FINAL",
                        msg_id="",
                        error="SENDING_CRASH_UNKNOWN_NO_RESEND",
                        purge_phone=True,
                        now=now2,
                    )
                    with self.pg.transaction("worker") as conn:
                        conn.execute(
                            """
                            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                            VALUES ('WORKER', %s, 'SMS_CRASH_UNKNOWN_NO_RESEND', 'SMS_SUBSCRIPTION', %s, %s, %s)
                            """,
                            (worker_id, str(sub_id), f"client_msg_ref={sub['client_msg_ref']}", now2),
                        )
                    results.append({"subscription_id": sub_id, "status": "FAILED_FINAL_CRASH_UNKNOWN"})
                    continue

                queried = self.provider.query_delivery_status(provider_msg_id=sub["provider_msg_id"], phone=phone)
                new_q_att = int(sub["query_attempts"]) + 1
                if queried == "SENT":
                    self._guarded_update(sub_id, lease_v, consent_v, status="SENT", msg_id=sub["provider_msg_id"], error="", purge_phone=True, now=now2)
                    results.append({"subscription_id": sub_id, "status": "SENT_CONFIRMED_BY_QUERY"})
                elif queried == "FAILED" or new_q_att >= MAX_SMS_QUERY_ATTEMPTS:
                    err_code = "PROVIDER_REPORTED_FAIL" if queried == "FAILED" else "UNKNOWN_QUERY_BUDGET_EXHAUSTED"
                    self._guarded_update(sub_id, lease_v, consent_v, status="FAILED_FINAL", msg_id=sub["provider_msg_id"], error=err_code, purge_phone=True, now=now2, query_attempts=new_q_att)
                    results.append({"subscription_id": sub_id, "status": "FAILED_FINAL"})
                else:
                    self._guarded_update(
                        sub_id, lease_v, consent_v,
                        status="UNKNOWN_PENDING_QUERY",
                        msg_id=sub["provider_msg_id"],
                        error="UNKNOWN_QUERY_BACKOFF",
                        purge_phone=False,
                        now=now2,
                        query_attempts=new_q_att,
                        next_attempt_at=now2 + timedelta(seconds=30 * new_q_att),
                    )
                    results.append({"subscription_id": sub_id, "status": "UNKNOWN_PENDING_QUERY"})
                continue

            # Fix C08: Pre-send consent & lease re-check RIGHT BEFORE calling external SMS gateway!
            with self.pg.transaction("worker") as conn:
                fresh = conn.execute(
                    "SELECT status, version, lease_version FROM sms_subscriptions WHERE id = %s",
                    (sub_id,),
                ).fetchone()
                if (
                    fresh is None
                    or fresh["status"] != "SENDING"
                    or int(fresh["version"]) != consent_v
                    or int(fresh["lease_version"]) != lease_v
                ):
                    results.append({"subscription_id": sub_id, "status": "ABORTED_CONSENT_CHANGED"})
                    continue

            # Fresh send path (ACTIVE -> SENDING)
            res = self.provider.send_unlock_reminder(phone, sub["unlock_date"].isoformat(), home_url)
            now2 = self.clock.now_utc()
            with self.pg.transaction("worker") as conn:
                conn.execute(
                    """
                    INSERT INTO sms_delivery_logs (subscription_id, purpose, provider, provider_msg_id, status, response_body, created_at)
                    VALUES (%s, 'UNLOCK_REMINDER', %s, %s, %s, %s, %s)
                    """,
                    (sub_id, self.provider.name, res.provider_msg_id, res.status, res.sanitized_meta[:500], now2),
                )

            new_attempts = int(sub["attempts"]) + 1
            if res.status == "SENT":
                self._guarded_update(sub_id, lease_v, consent_v, status="SENT", msg_id=res.provider_msg_id, error="", purge_phone=True, now=now2, attempts=new_attempts)
                results.append({"subscription_id": sub_id, "status": "SENT"})
            elif res.status == "UNKNOWN":
                self._guarded_update(
                    sub_id, lease_v, consent_v,
                    status="UNKNOWN_PENDING_QUERY",
                    msg_id=res.provider_msg_id,
                    error="UNKNOWN_STATUS_PENDING_QUERY",
                    purge_phone=False,
                    now=now2,
                    attempts=new_attempts,
                    next_attempt_at=now2 + timedelta(seconds=30),
                )
                results.append({"subscription_id": sub_id, "status": "UNKNOWN_PENDING_QUERY"})
            else:
                if new_attempts >= MAX_SMS_SEND_ATTEMPTS:
                    self._guarded_update(sub_id, lease_v, consent_v, status="FAILED_FINAL", msg_id=res.provider_msg_id, error=res.sanitized_meta[:300], purge_phone=True, now=now2, attempts=new_attempts)
                    results.append({"subscription_id": sub_id, "status": "FAILED_FINAL"})
                else:
                    self._guarded_update(
                        sub_id, lease_v, consent_v,
                        status="ACTIVE",
                        msg_id="",
                        error=res.sanitized_meta[:300],
                        purge_phone=False,
                        now=now2,
                        attempts=new_attempts,
                        next_attempt_at=now2 + timedelta(seconds=60 * new_attempts),
                    )
                    results.append({"subscription_id": sub_id, "status": "RETRY"})
        return results

    def _guarded_update(
        self,
        sub_id: int,
        lease_version: int,
        consent_version: int,
        *,
        status: str,
        msg_id: str,
        error: str,
        purge_phone: bool,
        now: datetime,
        attempts: int | None = None,
        query_attempts: int | None = None,
        next_attempt_at: datetime | None = None,
    ) -> bool:
        with self.pg.transaction("worker") as conn:
            cur = conn.execute(
                """
                UPDATE sms_subscriptions
                SET status = %s,
                    provider_msg_id = COALESCE(NULLIF(%s, ''), provider_msg_id),
                    last_error = %s,
                    attempts = COALESCE(%s, attempts),
                    query_attempts = COALESCE(%s, query_attempts),
                    next_attempt_at = %s,
                    lease_until = NULL,
                    sent_at = CASE WHEN %s = 'SENT' THEN %s ELSE sent_at END,
                    phone_encrypted = CASE WHEN %s THEN '' ELSE phone_encrypted END,
                    phone_purged_at = CASE WHEN %s THEN %s ELSE phone_purged_at END,
                    updated_at = %s
                WHERE id = %s
                  AND lease_version = %s
                  AND version = %s
                  AND status = 'SENDING'
                """,
                (
                    status,
                    msg_id,
                    error[:500],
                    attempts,
                    query_attempts,
                    next_attempt_at,
                    status,
                    now,
                    purge_phone,
                    purge_phone,
                    now,
                    now,
                    sub_id,
                    lease_version,
                    consent_version,
                ),
            )
            return cur.rowcount == 1
