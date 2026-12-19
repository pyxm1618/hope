from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from .clock import Clock, is_unlocked
from .config import HopeSettings
from .crypto import FieldCipher
from .pg import PgDatabase

CN_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


@dataclass
class SmsSendResult:
    status: str  # SENT | UNKNOWN | FAILED
    provider_msg_id: str
    raw_body: str


class SmsProvider(Protocol):
    name: str

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult: ...

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult: ...

    def query_delivery_status(self, provider_msg_id: str) -> str: ...  # SENT | FAILED | UNKNOWN


class MockSmsProvider:
    name = "mock"

    def __init__(self, *, fail_unlock: bool = False, unknown_then_sent: bool = False) -> None:
        self.fail_unlock = fail_unlock
        self.unknown_then_sent = unknown_then_sent
        self.sent_codes: dict[str, str] = {}
        self.sent_reminders: list[dict[str, Any]] = []
        self._msg_statuses: dict[str, str] = {}

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult:
        self.sent_codes[phone] = code
        msg_id = f"mock_verify_{secrets.token_hex(6)}"
        self._msg_statuses[msg_id] = "SENT"
        return SmsSendResult(status="SENT", provider_msg_id=msg_id, raw_body='{"mock":true}')

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult:
        msg_id = f"mock_rem_{secrets.token_hex(6)}"
        if self.fail_unlock:
            self._msg_statuses[msg_id] = "FAILED"
            return SmsSendResult(status="FAILED", provider_msg_id=msg_id, raw_body='{"error":"mock_fail"}')
        self.sent_reminders.append({"phone": phone, "unlock_date": unlock_date_str, "home_url": home_url, "msg_id": msg_id})
        if self.unknown_then_sent:
            self._msg_statuses[msg_id] = "SENT"
            return SmsSendResult(status="UNKNOWN", provider_msg_id=msg_id, raw_body='{"timeout":true}')
        self._msg_statuses[msg_id] = "SENT"
        return SmsSendResult(status="SENT", provider_msg_id=msg_id, raw_body='{"mock":true}')

    def query_delivery_status(self, provider_msg_id: str) -> str:
        return self._msg_statuses.get(provider_msg_id, "UNKNOWN")


class TencentCloudSmsProvider:
    """Tencent Cloud SMS API v3 adapter (TC3-HMAC-SHA256) with body-free templates."""

    name = "tencent"

    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg

    def _tc3_request(self, action: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        host = "sms.tencentcloudapi.com"
        service = "sms"
        timestamp = int(datetime.utcnow().timestamp())
        date_str = datetime.utcfromtimestamp(timestamp).strftime("%Y-%m-%d")
        body_str = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        hashed_payload = hashlib.sha256(body_str.encode("utf-8")).hexdigest()
        canonical_headers = f"content-type:application/json; charset=utf-8\nhost:{host}\n"
        signed_headers = "content-type;host"
        canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
        credential_scope = f"{date_str}/{service}/tc3_request"
        string_to_sign = (
            f"TC3-HMAC-SHA256\n{timestamp}\n{credential_scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )

        def _sign(key: bytes, msg: str) -> bytes:
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k_date = _sign(("TC3" + self.cfg.sms_secret_key).encode("utf-8"), date_str)
        k_service = _sign(k_date, service)
        k_signing = _sign(k_service, "tc3_request")
        signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        auth = (
            f"TC3-HMAC-SHA256 Credential={self.cfg.sms_secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        headers = {
            "Authorization": auth,
            "Content-Type": "application/json; charset=utf-8",
            "Host": host,
            "X-TC-Action": action,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Version": "2021-01-11",
            "X-TC-Region": "ap-guangzhou",
        }
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post(f"https://{host}/", headers=headers, content=body_str.encode("utf-8"))
                return r.status_code, r.json(), r.text
        except Exception as exc:
            return 503, {"error": str(exc)}, str(exc)

    def send_verification_code(self, phone: str, code: str) -> SmsSendResult:
        status, data, raw = self._tc3_request(
            "SendSms",
            {
                "PhoneNumberSet": [f"+86{phone}"],
                "SmsSdkAppId": self.cfg.sms_app_id,
                "SignName": self.cfg.sms_sign_name,
                "TemplateId": self.cfg.sms_template_id_verify,
                "TemplateParamSet": [code, "5"],
            },
        )
        send_set = data.get("Response", {}).get("SendStatusSet", [])
        if status == 200 and send_set and send_set[0].get("Code") == "Ok":
            return SmsSendResult("SENT", str(send_set[0].get("SerialNo", "")), raw[:1000])
        return SmsSendResult("FAILED" if status < 500 else "UNKNOWN", "", raw[:1000])

    def send_unlock_reminder(self, phone: str, unlock_date_str: str, home_url: str) -> SmsSendResult:
        # Strictly body-free template: only unlock date and fixed /h5 home entry!
        status, data, raw = self._tc3_request(
            "SendSms",
            {
                "PhoneNumberSet": [f"+86{phone}"],
                "SmsSdkAppId": self.cfg.sms_app_id,
                "SignName": self.cfg.sms_sign_name,
                "TemplateId": self.cfg.sms_template_id_unlock,
                "TemplateParamSet": [unlock_date_str],
            },
        )
        send_set = data.get("Response", {}).get("SendStatusSet", [])
        if status == 200 and send_set and send_set[0].get("Code") == "Ok":
            return SmsSendResult("SENT", str(send_set[0].get("SerialNo", "")), raw[:1000])
        return SmsSendResult("FAILED" if status < 500 else "UNKNOWN", "", raw[:1000])

    def query_delivery_status(self, provider_msg_id: str) -> str:
        # PullSmsSendStatus fallback for unknown status verification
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


class SmsReminderService:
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
        if provider is not None:
            self.provider: SmsProvider = provider
        elif cfg.sms_provider == "mock":
            self.provider = MockSmsProvider()
        else:
            self.provider = TencentCloudSmsProvider(cfg)

    def request_verification_code(self, *, user_id: int, phone: str) -> dict[str, Any]:
        phone = phone.strip()
        if not CN_PHONE_RE.fullmatch(phone):
            raise HTTPException(400, "请输入有效的 11 位中国大陆手机号")

        now = self.clock.now_utc()
        code = f"{secrets.randbelow(900000) + 100000}"
        phone_hash = self.cipher.hash_phone(phone)
        phone_enc = self.cipher.encrypt_text(phone, aad=f"smsv:{user_id}")
        code_hash = self.cipher.hash_code(code, salt=f"smsv:{user_id}:{phone_hash}")

        with self.pg.transaction("api") as conn:
            # Basic rate limit: 1 code per 60s per user
            recent = conn.execute(
                "SELECT id FROM sms_verifications WHERE user_id = %s AND created_at > %s LIMIT 1",
                (user_id, now - timedelta(seconds=60)),
            ).fetchone()
            if recent is not None:
                raise HTTPException(429, "验证码发送过于频繁，请 60 秒后再试")
            row = conn.execute(
                """
                INSERT INTO sms_verifications (
                    user_id, phone_hash, phone_encrypted, code_hash,
                    purpose, expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, 'REMINDER_OPT_IN', %s, %s)
                RETURNING id
                """,
                (user_id, phone_hash, phone_enc, code_hash, now + timedelta(minutes=5), now),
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
                (self.provider.name, send_res.provider_msg_id, send_res.status, send_res.raw_body[:500], now),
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
        phone = phone.strip()
        code = code.strip()
        if not CN_PHONE_RE.fullmatch(phone) or not code:
            raise HTTPException(400, "请输入有效手机号和短信验证码")

        now = self.clock.now_utc()
        phone_hash = self.cipher.hash_phone(phone)
        phone_candidates = self.cipher.phone_hash_candidates(phone)

        with self.pg.transaction("api") as conn:
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (experience_id,)).fetchone()
            if exp is None:
                raise HTTPException(404, "体验不存在")
            if is_unlocked(exp["unlock_date"], now):
                raise HTTPException(400, "已到开封日，可直接打开查看，无须订阅过期短信")

            # Verify user is actually a participant in this experience (cannot subscribe for unrelated experience)
            is_member = (
                int(exp["buyer_user_id"]) == int(user_id)
                or conn.execute("SELECT 1 FROM seats WHERE experience_id = %s AND holder_user_id = %s", (experience_id, user_id)).fetchone() is not None
                or conn.execute("SELECT 1 FROM sealed_notes WHERE experience_id = %s AND recipient_user_id = %s AND status = 'BOUND'", (experience_id, user_id)).fetchone() is not None
                or conn.execute("SELECT 1 FROM gifted_wishes WHERE experience_id = %s AND recipient_user_id = %s", (experience_id, user_id)).fetchone() is not None
            )
            if not is_member:
                raise HTTPException(403, "仅本单参与人可为本人订阅开封提醒")

            ver = conn.execute(
                """
                SELECT * FROM sms_verifications
                WHERE user_id = %s AND phone_hash = ANY(%s) AND verified_at IS NULL AND expires_at > %s
                ORDER BY created_at DESC LIMIT 1
                FOR UPDATE
                """,
                (user_id, phone_candidates, now),
            ).fetchone()
            if ver is None or not self.cipher.verify_code_hash(code, f"smsv:{user_id}:{ver['phone_hash']}", ver["code_hash"]):
                raise HTTPException(400, "验证码错误或已过期")

            conn.execute("UPDATE sms_verifications SET verified_at = %s, phone_encrypted = '' WHERE id = %s", (now, ver["id"]))

            phone_enc = self.cipher.encrypt_text(phone, aad=f"smssub:{experience_id}:{user_id}")
            sub = conn.execute(
                """
                INSERT INTO sms_subscriptions (
                    experience_id, user_id, purpose, unlock_date, phone_hash, phone_encrypted,
                    status, consented_at, created_at, updated_at
                )
                VALUES (%s, %s, 'UNLOCK_REMINDER', %s, %s, %s, 'ACTIVE', %s, %s, %s)
                ON CONFLICT (experience_id, user_id, purpose, unlock_date) DO UPDATE
                SET phone_hash = EXCLUDED.phone_hash,
                    phone_encrypted = EXCLUDED.phone_encrypted,
                    status = CASE WHEN sms_subscriptions.status = 'SENT' THEN 'SENT' ELSE 'ACTIVE' END,
                    consented_at = EXCLUDED.consented_at,
                    cancelled_at = NULL,
                    phone_purged_at = NULL,
                    updated_at = EXCLUDED.updated_at
                RETURNING id, status, unlock_date
                """,
                (experience_id, user_id, exp["unlock_date"], phone_hash, phone_enc, now, now, now),
            ).fetchone()
            assert sub is not None
            return {
                "subscription_id": int(sub["id"]),
                "status": sub["status"],
                "unlock_date": sub["unlock_date"].isoformat(),
            }

    def cancel_unlock_reminder(self, *, user_id: int, experience_id: int) -> dict[str, Any]:
        now = self.clock.now_utc()
        with self.pg.transaction("api") as conn:
            cur = conn.execute(
                """
                UPDATE sms_subscriptions
                SET status = 'CANCELLED',
                    phone_encrypted = '',
                    cancelled_at = %s,
                    phone_purged_at = %s,
                    updated_at = %s
                WHERE experience_id = %s AND user_id = %s AND status = 'ACTIVE'
                """,
                (now, now, now, experience_id, user_id),
            )
            return {"cancelled": cur.rowcount > 0, "phone_purged": True}

    def dispatch_due_reminders(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Worker task: send due reminders on/after unlock_date 00:00 BJ, rechecking consent & content."""
        today_bj = self.clock.today_bj()
        now = self.clock.now_utc()
        home_url = f"{self.cfg.public_base_url.rstrip('/')}/h5"

        candidates: list[dict[str, Any]] = []
        with self.pg.transaction("worker") as conn:
            rows = conn.execute(
                """
                SELECT * FROM sms_subscriptions
                WHERE status = 'ACTIVE' AND unlock_date <= %s
                ORDER BY unlock_date ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
                """,
                (today_bj, limit),
            ).fetchall()
            for r in rows:
                if not r["phone_encrypted"] or not _user_has_unlockable_content(conn, int(r["experience_id"]), int(r["user_id"])):
                    # No unlockable content -> cancel & purge phone without sending
                    conn.execute(
                        """
                        UPDATE sms_subscriptions
                        SET status = 'PURGED', phone_encrypted = '', phone_purged_at = %s,
                            last_error = 'NO_UNLOCKABLE_CONTENT', updated_at = %s
                        WHERE id = %s
                        """,
                        (now, now, r["id"]),
                    )
                    continue
                candidates.append(dict(r))

        results: list[dict[str, Any]] = []
        for sub in candidates:
            sub_id = int(sub["id"])
            # If prior attempt had unknown status with a provider_msg_id, query first to avoid duplicate!
            if sub["provider_msg_id"]:
                queried = self.provider.query_delivery_status(sub["provider_msg_id"])
                if queried == "SENT":
                    self._finalize_sub(sub_id, "SENT", sub["provider_msg_id"], "", purge_phone=True)
                    results.append({"subscription_id": sub_id, "status": "SENT_CONFIRMED_BY_QUERY"})
                    continue

            phone = self.cipher.decrypt_text(sub["phone_encrypted"], aad=f"smssub:{sub['experience_id']}:{sub['user_id']}")
            res = self.provider.send_unlock_reminder(phone, sub["unlock_date"].isoformat(), home_url)
            now2 = self.clock.now_utc()
            with self.pg.transaction("worker") as conn:
                conn.execute(
                    """
                    INSERT INTO sms_delivery_logs (subscription_id, purpose, provider, provider_msg_id, status, response_body, created_at)
                    VALUES (%s, 'UNLOCK_REMINDER', %s, %s, %s, %s, %s)
                    """,
                    (sub_id, self.provider.name, res.provider_msg_id, res.status, res.raw_body[:500], now2),
                )

            new_attempts = int(sub["attempts"]) + 1
            if res.status == "SENT":
                self._finalize_sub(sub_id, "SENT", res.provider_msg_id, "", purge_phone=True)
                results.append({"subscription_id": sub_id, "status": "SENT"})
            elif res.status == "UNKNOWN":
                with self.pg.transaction("worker") as conn:
                    conn.execute(
                        """
                        UPDATE sms_subscriptions
                        SET attempts = %s, provider_msg_id = %s, last_error = 'UNKNOWN_STATUS_PENDING_QUERY', updated_at = %s
                        WHERE id = %s
                        """,
                        (new_attempts, res.provider_msg_id, now2, sub_id),
                    )
                results.append({"subscription_id": sub_id, "status": "UNKNOWN"})
            else:
                if new_attempts >= 3:
                    self._finalize_sub(sub_id, "FAILED_FINAL", res.provider_msg_id, res.raw_body[:300], purge_phone=True)
                    results.append({"subscription_id": sub_id, "status": "FAILED_FINAL"})
                else:
                    with self.pg.transaction("worker") as conn:
                        conn.execute(
                            "UPDATE sms_subscriptions SET attempts = %s, last_error = %s, updated_at = %s WHERE id = %s",
                            (new_attempts, res.raw_body[:300], now2, sub_id),
                        )
                    results.append({"subscription_id": sub_id, "status": "RETRY"})
        return results

    def _finalize_sub(self, sub_id: int, status: str, msg_id: str, error: str, *, purge_phone: bool) -> None:
        now = self.clock.now_utc()
        with self.pg.transaction("worker") as conn:
            conn.execute(
                """
                UPDATE sms_subscriptions
                SET status = %s,
                    provider_msg_id = COALESCE(NULLIF(%s, ''), provider_msg_id),
                    last_error = %s,
                    sent_at = CASE WHEN %s = 'SENT' THEN %s ELSE sent_at END,
                    phone_encrypted = CASE WHEN %s THEN '' ELSE phone_encrypted END,
                    phone_purged_at = CASE WHEN %s THEN %s ELSE phone_purged_at END,
                    updated_at = %s
                WHERE id = %s
                """,
                (status, msg_id, error[:500], status, now, purge_phone, purge_phone, now, now, sub_id),
            )
