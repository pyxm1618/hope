from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from .clock import BJ_TZ, Clock, is_unlocked, is_within_write_window
from .experiences import require_participant_experience
from .config import HopeSettings, validate_sms_mode
from .crypto import FieldCipher, normalize_cn_phone
from .pg import PgDatabase

CN_PHONE_RE = re.compile(r"^1[3-9][0-9]{9}$", re.ASCII)
MAX_VERIFY_ATTEMPTS = 5
MAX_SMS_SEND_ATTEMPTS = 3
MAX_SMS_QUERY_ATTEMPTS = 5
SMS_CLAIM_LEASE = timedelta(seconds=15)
SMS_PROVIDER_LEASE = timedelta(seconds=90)
SMS_UNCONFIRMED_RETENTION = timedelta(hours=24)
# Tencent SendSms documents these exact validation/eligibility failures before
# acceptance: https://cloud.tencent.com/document/product/382/55981. A new code,
# internal error or timeout does not prove a message was never submitted.
TENCENT_SEND_EXPLICIT_REJECTIONS = frozenset({
    "FailedOperation.ContainSensitiveWord",
    "FailedOperation.FailResolvePacket",
    "FailedOperation.InsufficientBalanceInSmsPackage",
    "FailedOperation.JsonParseFail",
    "FailedOperation.MarketingSendTimeConstraint",
    "FailedOperation.PhoneNumberInBlacklist",
    "FailedOperation.SignatureIncorrectOrUnapproved",
    "FailedOperation.TemplateIncorrectOrUnapproved",
    "FailedOperation.TemplateParamSetNotMatchApprovedTemplate",
    "FailedOperation.TemplateUnapprovedOrNotExist",
    "InvalidParameterValue.ContentLengthLimit",
    "InvalidParameterValue.IncorrectPhoneNumber",
    "InvalidParameterValue.ProhibitedUseUrlInTemplateParameter",
    "InvalidParameterValue.SdkAppIdNotExist",
    "InvalidParameterValue.TemplateParameterFormatError",
    "InvalidParameterValue.TemplateParameterLengthLimit",
    "MissingParameter.EmptyPhoneNumberSet",
    "UnauthorizedOperation.IndividualUserMarketingSmsPermissionDeny",
    "UnauthorizedOperation.RequestIpNotInWhitelist",
    "UnauthorizedOperation.RequestPermissionDeny",
    "UnauthorizedOperation.SdkAppIdIsDisabled",
    "UnauthorizedOperation.ServiceSuspendDueToArrears",
    "UnauthorizedOperation.SmsSdkAppIdVerifyFail",
    "UnsupportedOperation.ChineseMainlandTemplateToGlobalPhone",
    "UnsupportedOperation.ContainDomesticAndInternationalPhoneNumber",
    "UnsupportedOperation.GlobalTemplateToChineseMainlandPhone",
    "UnsupportedOperation.UnsupportedRegion",
})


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
    """Only a documented, unambiguous rejection can authorize a send retry."""
    response = data.get("Response") if isinstance(data, dict) else None
    resp = response if isinstance(response, dict) else {}
    req_id = resp.get("RequestId")
    req_id = req_id[:64] if isinstance(req_id, str) else ""

    def valid_code(value: object) -> str:
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", value) else ""

    send_set = resp.get("SendStatusSet")
    first = send_set[0] if isinstance(send_set, list) and len(send_set) == 1 and isinstance(send_set[0], dict) else None
    serial = first.get("SerialNo") if first is not None else None
    serial_present = serial not in (None, "")
    # Never look up a prefix of a provider identifier. Reject malformed IDs
    # without treating the resulting missing lookup key as a confirmed rejection.
    serial = serial if isinstance(serial, str) and re.fullmatch(r"[A-Za-z0-9_.:+-]{1,256}", serial) else ""
    error = resp.get("Error")
    if "Error" in resp:
        code = valid_code(error.get("Code")) if isinstance(error, dict) else ""
        # A per-message result beside a top-level error contradicts a simple
        # rejection. Preserve only the original serial, if present, for lookup.
        rejected = (code in TENCENT_SEND_EXPLICIT_REJECTIONS
                    and (send_set is None or send_set == [])
                    and (status == 200 or 400 <= status < 500))
        result = "FAILED" if rejected else "UNKNOWN"
    elif status == 200 and first is not None:
        code = valid_code(first.get("Code"))
        if code == "Ok" and not (serial_present and not serial):
            result = "SENT"
        elif code in TENCENT_SEND_EXPLICIT_REJECTIONS and not serial_present:
            result = "FAILED"
        else:
            # A serial conflicts with a claim that this message never entered
            # the channel. Ask only about that serial, never retry a send.
            result = "UNKNOWN"
    else:
        # RequestId identifies a call, not a message or its acceptance.
        code, result = "", "UNKNOWN"

    meta = {"http": status, "code": code or "UNKNOWN_RESPONSE", "request_id": req_id}
    if serial:
        meta["serial_no"] = serial
    return result, serial, json.dumps(meta)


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
            with httpx.Client(timeout=8.0, trust_env=False, follow_redirects=False) as client:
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
                # New domestic notification templates use fixed text; keep dates internal.
                "TemplateParamSet": [],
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
        response = data.get("Response") if isinstance(data, dict) else None
        if status != 200 or not isinstance(response, dict) or "Error" in response:
            return "UNKNOWN"
        items = response.get("PullSmsSendStatusSet")
        if not isinstance(items, list):
            return "UNKNOWN"
        reports = set()
        for item in items:
            if isinstance(item, dict) and item.get("SerialNo") == provider_msg_id:
                rep = item.get("ReportStatus")
                reports.add(rep if isinstance(rep, str) else "")
        if reports == {"SUCCESS"}:
            return "SENT"
        if reports == {"FAIL"}:
            return "FAILED"
        return "UNKNOWN"


def _user_has_unlockable_content(conn: Any, experience_id: int, user_id: int) -> bool:
    checks = [
        ("SELECT 1 FROM sealed_wishes WHERE experience_id = %s AND owner_user_id = %s AND deleted_by_owner = FALSE LIMIT 1", (experience_id, user_id)),
        ("SELECT 1 FROM sealed_notes WHERE experience_id = %s AND recipient_user_id = %s AND status = 'BOUND' LIMIT 1", (experience_id, user_id)),
        ("SELECT 1 FROM gifted_wishes WHERE experience_id = %s AND (recipient_user_id = %s OR author_user_id = %s) AND body_encrypted<>'' LIMIT 1", (experience_id, user_id, user_id)),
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
            raise HTTPException(503, "验证码服务暂未开放，可以不开启短信提醒",headers={"X-Hope-Error":"SMS_UNAVAILABLE"})
        if experience_id is None and not self.cfg.mock_mode:
            raise HTTPException(400, "请先选择需要提醒的体验")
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
                    raise HTTPException(400, "已到开封日，无须开启短信提醒",headers={"X-Hope-Error":"SMS_OPEN_NOW"})
                if (exp["product_version"] == 2 or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"])) and not _user_has_unlockable_content(conn,experience_id,user_id):
                    raise HTTPException(409,"暂无待开封内容，无需发送验证码")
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
                raise HTTPException(429, "今日验证码发送额度已用完；无需短信也可使用",headers={"X-Hope-Error":"SMS_DAILY_LIMIT"})
            # Fix I05: atomic per-user AND per-phone advisory locks (sorted to prevent deadlock!)
            lk1, lk2 = sorted((_advisory_key("sms_u", str(user_id)), _advisory_key("sms_p", phone)))
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (lk1,))
            if lk2 != lk1:
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (lk2,))

            recent_user = conn.execute(
                "SELECT created_at FROM sms_verifications WHERE user_id = %s AND created_at > %s ORDER BY created_at DESC LIMIT 1",
                (user_id, now - timedelta(seconds=60)),
            ).fetchone()
            if recent_user is not None:
                raise HTTPException(429, "验证码发送过于频繁，请 60 秒后再试", headers={
                    "X-Hope-Error":"SMS_COOLDOWN","Retry-After":str(max(1,math.ceil(60-(now-recent_user["created_at"]).total_seconds())))})

            recent_phone = conn.execute(
                "SELECT created_at FROM sms_verifications WHERE phone_hash = ANY(%s) AND created_at > %s ORDER BY created_at DESC LIMIT 1",
                (phone_candidates, now - timedelta(seconds=60)),
            ).fetchone()
            if recent_phone is not None:
                raise HTTPException(429, "该手机号验证码请求过于频繁，请 60 秒后再试", headers={
                    "X-Hope-Error":"SMS_COOLDOWN","Retry-After":str(max(1,math.ceil(60-(now-recent_phone["created_at"]).total_seconds())))})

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
            raise HTTPException(502, "验证码发送失败，请稍后重试；不开启短信提醒也不影响按时开封")
        return {"verification_id": vid, "expires_in_seconds": 300, "delivery_status": send_res.status}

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
        code_locked=False
        result_data: dict[str, Any] | None = None
        with self.pg.transaction("api") as conn:
            exp = require_participant_experience(conn, experience_id, user_id)
            if is_unlocked(exp["unlock_date"], now):
                raise HTTPException(400, "已到开封日，可直接打开查看，无须开启短信提醒",headers={"X-Hope-Error":"SMS_OPEN_NOW"})

            if (exp["product_version"] == 2 or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"])) and not _user_has_unlockable_content(conn,experience_id,user_id):
                raise HTTPException(409,"暂无待开封内容，不会用掉验证码或保存手机号")

            prior=conn.execute("""SELECT id,status,unlock_date,phone_hash,send_started_at FROM sms_subscriptions
                WHERE experience_id=%s AND user_id=%s AND purpose='UNLOCK_REMINDER' AND unlock_date=%s FOR UPDATE""",
                (experience_id,user_id,exp["unlock_date"])).fetchone()
            if prior and (prior["status"] in {"SENT","SENDING","UNKNOWN_PENDING_QUERY"}
                          or (prior["status"]=="CANCELLED" and prior["send_started_at"] is not None)):
                raise HTTPException(409,"原开封短信已发送或结果待核，不会重复开启；验证码未使用",headers={"X-Hope-Error":"SMS_FINAL_OR_INFLIGHT"})
            same_active_phone=bool(prior and prior["status"]=="ACTIVE" and prior["phone_hash"] in phone_candidates)
            ver = conn.execute(
                """
                SELECT id, phone_hash, code_hash, attempts, verified_at FROM sms_verifications
                WHERE user_id = %s AND phone_hash = ANY(%s) AND expires_at > %s
                  AND (verified_at IS NULL OR %s)
                  AND (experience_id = %s OR (%s AND experience_id IS NULL))
                ORDER BY created_at DESC LIMIT 1
                FOR UPDATE
                """,
                (user_id, phone_candidates, now, same_active_phone, experience_id, self.cfg.mock_mode),
            ).fetchone()
            if ver is None:
                raise HTTPException(400, "验证码错误或已过期")
            if ver["verified_at"] is not None:
                if same_active_phone and self.cipher.verify_code_hash(code, f"smsv:{user_id}:{ver['phone_hash']}",ver["code_hash"]):
                    return {"subscription_id":int(prior["id"]),"status":"ACTIVE","unlock_date":prior["unlock_date"].isoformat(),"idempotent":True}
                raise HTTPException(400,"验证码错误或已过期")
            if int(ver["attempts"]) >= MAX_VERIFY_ATTEMPTS:
                code_locked=True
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
                code_locked=new_att>=MAX_VERIFY_ATTEMPTS
                wrong_code_error = "验证码错误" if new_att < MAX_VERIFY_ATTEMPTS else "验证码错误次数过多，请重新获取验证码"
            else:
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
                        status = 'ACTIVE',
                        version = sms_subscriptions.version + 1,
                        attempts = 0,
                        query_attempts = 0,
                        provider_msg_id = '',
                        client_msg_ref = '',
                        send_started_at = NULL,
                        lease_until = NULL,
                        next_attempt_at = NULL,
                        consented_at = EXCLUDED.consented_at,
                        cancelled_at = NULL,
                        phone_purged_at = NULL,
                        updated_at = EXCLUDED.updated_at
                    WHERE sms_subscriptions.status NOT IN ('SENT', 'SENDING', 'UNKNOWN_PENDING_QUERY')
                      AND NOT (sms_subscriptions.status = 'CANCELLED' AND sms_subscriptions.send_started_at IS NOT NULL)
                    RETURNING id, status, unlock_date
                    """,
                    (experience_id, user_id, exp["unlock_date"], phone_hash, phone_enc, now, now, now),
                ).fetchone()
                if sub is None:
                    # Another authenticated device/worker finalized the row after
                    # lookup. The rejected attempt must not consume an OTP.
                    raise HTTPException(409,"原短信状态已变化，不会重复开启；验证码未使用",headers={"X-Hope-Error":"SMS_FINAL_OR_INFLIGHT"})
                conn.execute("UPDATE sms_verifications SET verified_at=%s WHERE id=%s",(now,ver["id"]))
                result_data = {
                    "subscription_id": int(sub["id"]),
                    "status": sub["status"],
                    "unlock_date": sub["unlock_date"].isoformat(),
                }

        if wrong_code_error is not None:
            raise HTTPException(400, wrong_code_error,headers={"X-Hope-Error":"SMS_CODE_LOCKED" if code_locked else "SMS_CODE_INCORRECT"})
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

    def _claim_due_reminder(self, worker_id: str, seen: list[int]) -> dict[str, Any] | None:
        now = self.clock.now_utc()
        with self.pg.transaction("worker") as conn:
            row = conn.execute(
                """
                SELECT * FROM sms_subscriptions
                WHERE unlock_date <= %s AND NOT (id = ANY(%s::bigint[]))
                  AND (
                      (status IN ('ACTIVE', 'UNKNOWN_PENDING_QUERY') AND (next_attempt_at IS NULL OR next_attempt_at <= %s))
                      OR (status = 'SENDING' AND lease_until <= %s)
                  )
                ORDER BY unlock_date ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                (now.astimezone(BJ_TZ).date(), seen, now, now),
            ).fetchone()
            if row is None:
                return None
            sub = dict(row)
            if not sub["phone_encrypted"] or not _user_has_unlockable_content(conn, sub["experience_id"], sub["user_id"]):
                conn.execute(
                    """
                    UPDATE sms_subscriptions SET status = 'PURGED', phone_encrypted = '', lease_until = NULL,
                        phone_purged_at = %s, last_error = 'NO_UNLOCKABLE_CONTENT', updated_at = %s
                    WHERE id = %s
                    """,
                    (now, now, sub["id"]),
                )
                sub["purged"] = True
                return sub

            # Claim one at a time. An expired claim that never crossed the dispatch boundary can be reclaimed.
            sub["query_only"] = sub["status"] == "UNKNOWN_PENDING_QUERY" or sub["send_started_at"] is not None or bool(sub["provider_msg_id"])
            sub["lease_version"] += 1
            sub["client_msg_ref"] = sub["client_msg_ref"] or f"sms_{sub['id']}_{secrets.token_hex(6)}"
            conn.execute(
                """
                UPDATE sms_subscriptions
                SET status = 'SENDING', lease_owner = %s, lease_until = %s,
                    lease_version = %s, client_msg_ref = %s, updated_at = %s
                WHERE id = %s
                """,
                (worker_id, now + SMS_CLAIM_LEASE, sub["lease_version"], sub["client_msg_ref"], now, sub["id"]),
            )
            return sub

    def _begin_reminder_io(self, sub: dict[str, Any], worker_id: str, *, sending: bool) -> bool:
        """Check consent, content and an unexpired lease on the exact row right before external I/O."""
        with self.pg.transaction("worker") as conn:
            fresh = conn.execute("SELECT * FROM sms_subscriptions WHERE id = %s FOR UPDATE", (sub["id"],)).fetchone()
            now = self.clock.now_utc()
            if (
                fresh is None or fresh["status"] != "SENDING" or fresh["version"] != sub["version"]
                or fresh["lease_version"] != sub["lease_version"] or fresh["lease_owner"] != worker_id
                or fresh["lease_until"] is None or fresh["lease_until"] <= now
                or not fresh["phone_encrypted"]
                or (sending and (fresh["send_started_at"] is not None or fresh["provider_msg_id"]))
                or not _user_has_unlockable_content(conn, sub["experience_id"], sub["user_id"])
            ):
                return False
            conn.execute(
                """
                UPDATE sms_subscriptions SET lease_until = %s,
                    send_started_at = CASE WHEN %s THEN %s ELSE send_started_at END, updated_at = %s
                WHERE id = %s
                """,
                (now + SMS_PROVIDER_LEASE, sending, now, now, sub["id"]),
            )
            # The committed marker is the boundary: a later recovery must not send twice.
            return True

    def dispatch_due_reminders(self, *, worker_id: str = "sms-worker-1", limit: int = 20) -> list[dict[str, Any]]:
        home_url = f"{self.cfg.public_base_url.rstrip('/')}/h5"
        seen: list[int] = []
        results: list[dict[str, Any]] = []
        for _ in range(max(0, limit)):
            sub = self._claim_due_reminder(worker_id, seen)
            if sub is None:
                break
            sub_id = sub["id"]
            seen.append(sub_id)
            if sub.get("purged"):
                continue
            lease_v = sub["lease_version"]
            consent_v = sub["version"]
            msg_id = sub["provider_msg_id"]
            query_only = sub["query_only"]

            def finish(label: str, **changes: Any) -> bool:
                changed = self._guarded_update(sub_id, lease_v, consent_v, now=self.clock.now_utc(), **changes)
                results.append({"subscription_id": sub_id, "status": label if changed else "ABORTED_CONSENT_OR_LEASE_CHANGED"})
                return changed

            if query_only and not msg_id:
                with self.pg.transaction("worker") as conn:
                    late = conn.execute(
                        """
                        SELECT status, provider_msg_id, provider
                        FROM sms_delivery_logs
                        WHERE subscription_id = %s AND client_msg_ref = %s AND client_msg_ref <> ''
                        ORDER BY id DESC LIMIT 1
                        """,
                        (sub_id, sub["client_msg_ref"]),
                    ).fetchone()
                # A recovered Tencent SendSms log only proves submission, even after a crash.
                if late is not None and late["status"] == "SENT" and late["provider"] != "tencent":
                    finish("SENT_RECOVERED_FROM_RECEIPT", status="SENT", msg_id=late["provider_msg_id"], error="", purge_phone=True)
                    continue
                if late is not None and late["status"] == "FAILED":
                    # A definite late result may be recorded, but don't restart an uncertain send.
                    finish("FAILED_FINAL", status="FAILED_FINAL", msg_id=late["provider_msg_id"], error="LATE_PROVIDER_REPORTED_FAIL", purge_phone=True)
                    continue
                if late is not None:
                    msg_id = late["provider_msg_id"]
            if (query_only and msg_id and sub["send_started_at"] is not None
                    and self.clock.now_utc() >= sub["send_started_at"] + SMS_UNCONFIRMED_RETENTION):
                # The receipt lookup only covers the past day. Do not reuse the phone beyond it.
                finish("FAILED_FINAL", status="FAILED_FINAL", msg_id=msg_id,
                       error="UNKNOWN_QUERY_WINDOW_EXPIRED", purge_phone=True)
                continue
            if query_only and not msg_id:
                # Missing a provider ID is not a failed delivery. Leave time for review, keep the local
                # correlation ref, and never resend automatically. Purge the number after the review window.
                now = self.clock.now_utc()
                review_until = (sub["send_started_at"] or now) + SMS_UNCONFIRMED_RETENTION
                if now < review_until:
                    finish(
                        "UNKNOWN_PENDING_QUERY", status="UNKNOWN_PENDING_QUERY", msg_id="",
                        error="SUBMISSION_UNCONFIRMED_NO_PROVIDER_ID",
                        purge_phone=False, next_attempt_at=min(review_until, now + timedelta(minutes=5)),
                    )
                elif finish(
                    "FAILED_FINAL_CRASH_UNKNOWN", status="FAILED_FINAL", msg_id="",
                    error="SUBMISSION_UNCONFIRMED_NO_RESEND", purge_phone=True,
                ):
                    with self.pg.transaction("worker") as conn:
                        conn.execute(
                            """
                            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, created_at)
                            VALUES ('WORKER', %s, 'SMS_CRASH_UNKNOWN_NO_RESEND', 'SMS_SUBSCRIPTION', %s, %s, %s)
                            """,
                            (worker_id, str(sub_id), f"client_msg_ref={sub['client_msg_ref']}", now),
                        )
                continue

            phone = self.cipher.decrypt_text(
                sub["phone_encrypted"], aad=f"sms_subscriptions:{sub['experience_id']}:{sub['user_id']}:phone",
            )
            if not self._begin_reminder_io(sub, worker_id, sending=not query_only):
                results.append({"subscription_id": sub_id, "status": "ABORTED_CONSENT_OR_LEASE_CHANGED"})
                continue

            if query_only:
                queried = self.provider.query_delivery_status(provider_msg_id=msg_id, phone=phone)
                new_q_att = sub["query_attempts"] + 1
                if queried == "SENT":
                    finish("SENT_CONFIRMED_BY_QUERY", status="SENT", msg_id=msg_id, error="", purge_phone=True,
                           query_attempts=new_q_att)
                elif queried == "FAILED" or new_q_att >= MAX_SMS_QUERY_ATTEMPTS:
                    err_code = "PROVIDER_REPORTED_FAIL" if queried == "FAILED" else "UNKNOWN_QUERY_BUDGET_EXHAUSTED"
                    finish("FAILED_FINAL", status="FAILED_FINAL", msg_id=msg_id, error=err_code, purge_phone=True, query_attempts=new_q_att)
                else:
                    finish(
                        "UNKNOWN_PENDING_QUERY", status="UNKNOWN_PENDING_QUERY", msg_id=msg_id,
                        error="UNKNOWN_QUERY_BACKOFF", purge_phone=False, query_attempts=new_q_att,
                        next_attempt_at=self.clock.now_utc() + timedelta(seconds=30 * new_q_att),
                    )
                continue

            res = self.provider.send_unlock_reminder(phone, sub["unlock_date"].isoformat(), home_url)
            now2 = self.clock.now_utc()
            with self.pg.transaction("worker") as conn:
                conn.execute(
                    """
                    INSERT INTO sms_delivery_logs (subscription_id, purpose, provider, provider_msg_id, status, response_body, created_at, client_msg_ref)
                    VALUES (%s, 'UNLOCK_REMINDER', %s, %s, %s, %s, %s, %s)
                    """,
                    (sub_id, self.provider.name, res.provider_msg_id, res.status, res.sanitized_meta[:500], now2, sub["client_msg_ref"]),
                )

            new_attempts = sub["attempts"] + 1
            # Tencent can accept a submission and subsequently report delivery failure.
            # Keep the existing bounded query-only path until a matching receipt arrives.
            if res.status == "SENT" and self.provider.name != "tencent":
                finish("SENT", status="SENT", msg_id=res.provider_msg_id, error="", purge_phone=True, attempts=new_attempts)
            elif res.status != "FAILED":
                finish(
                    "UNKNOWN_PENDING_QUERY", status="UNKNOWN_PENDING_QUERY", msg_id=res.provider_msg_id,
                    error="UNKNOWN_STATUS_PENDING_QUERY", purge_phone=False, attempts=new_attempts,
                    next_attempt_at=now2 + timedelta(seconds=30),
                )
            elif new_attempts >= MAX_SMS_SEND_ATTEMPTS:
                finish("FAILED_FINAL", status="FAILED_FINAL", msg_id=res.provider_msg_id,
                       error="REMINDER_SEND_FAILED", purge_phone=True, attempts=new_attempts, clear_send_marker=True)
            else:
                finish(
                    "RETRY", status="ACTIVE", msg_id="", error=res.sanitized_meta[:300], purge_phone=False,
                    attempts=new_attempts, next_attempt_at=now2 + timedelta(seconds=60 * new_attempts), clear_send_marker=True,
                )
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
        clear_send_marker: bool = False,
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
                    send_started_at = CASE WHEN %s THEN NULL ELSE send_started_at END,
                    client_msg_ref = CASE WHEN %s = 'ACTIVE' THEN '' ELSE client_msg_ref END,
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
                    clear_send_marker,
                    status,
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
