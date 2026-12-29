from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request

from ..wechat_auth import AuthError, issue_token, verify_token
from .clock import Clock
from .config import HopeSettings, PROMO_ENTITLEMENT_TTL_SECONDS, SESSION_TTL_SECONDS
from .crypto import FieldCipher
from .pg import PgDatabase

H5_SESSION_COOKIE = "hope_v1_session"
H5_OAUTH_COOKIE = "hope_v1_oauth"


def h5_session_cookie_name(cfg):
    return H5_SESSION_COOKIE if cfg.mock_mode else "__Host-hope_v1_session"


def h5_oauth_cookie_name(cfg):
    return H5_OAUTH_COOKIE if cfg.mock_mode else "__Host-hope_v1_oauth"


ALLOWED_ENTRIES = {
    "DIRECT_SCAN",
    "ORGANIC",
    "SHARE",
    "RENEWAL",
    "INVITE",
    "VENDOR_ACTIVATE",
}

PROMO_CODE_RE = re.compile(r"^[A-Z0-9_-]{4,64}$", re.ASCII)
SAFE_RETURN_RE = re.compile(r"^/h5(?:/[A-Za-z0-9._~/?=&%-]*)?$")

SECURITY_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def validate_return_path(raw: str | None) -> str:
    if not raw:
        return "/h5/app"
    path = raw.strip()
    if path.startswith("//") or "\\" in path or "\r" in path or "\n" in path:
        return "/h5/app"
    if not SAFE_RETURN_RE.fullmatch(path):
        return "/h5/app"
    return path


def set_secure_cookie(response: Any, name: str, value: str, max_age: int, cfg: HopeSettings) -> None:
    response.set_cookie(
        name,
        value,
        httponly=True,
        secure=not cfg.mock_mode or cfg.public_base_url.startswith("https://"),
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def build_oauth_redirect(
    cfg: HopeSettings,
    *,
    entry: str,
    promo_code: str = "",
    return_to: str = "/h5/app",
    mock_openid: str = "",
    activation_terms_version: str = "",
) -> tuple[str, str]:
    if entry not in ALLOWED_ENTRIES:
        raise HTTPException(400, "无效的入口来源")
    normalized_code = promo_code.strip().upper()
    if entry == "DIRECT_SCAN" and not PROMO_CODE_RE.fullmatch(normalized_code):
        raise HTTPException(400, "推广码格式不正确，请重新扫码")
    safe_return = validate_return_path(return_to)

    nonce = secrets.token_urlsafe(24)
    flow_payload: dict[str, Any] = {
        "role": "hope_oauth",
        "appid": cfg.wx_appid,
        "state": nonce,
        "entry": entry,
        "promo": normalized_code,
        "return_to": safe_return,
    }
    if activation_terms_version:
        flow_payload["activation_terms_version"] = activation_terms_version
    if cfg.mock_mode and mock_openid:
        flow_payload["mock_openid"] = mock_openid.strip()
    flow_cookie = issue_token(flow_payload, cfg.app_secret, ttl_seconds=300)

    callback_url = f"{cfg.public_base_url.rstrip('/')}/h5/oauth/callback"
    if cfg.mock_mode:
        redirect_url = "/h5/oauth/callback?" + urlencode({"code": "mock_local", "state": nonce})
    else:
        redirect_url = (
            "https://open.weixin.qq.com/connect/oauth2/authorize?"
            + urlencode(
                {
                    "appid": cfg.wx_appid,
                    "redirect_uri": callback_url,
                    "response_type": "code",
                    "scope": "snsapi_base",
                    "state": nonce,
                }
            )
            + "#wechat_redirect"
        )
    return redirect_url, flow_cookie


async def exchange_wechat_oauth_code(cfg: HopeSettings, code: str) -> str:
    """Exchange WeChat Official Account snsapi_base code for openid without leaking secrets."""
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=False, follow_redirects=False) as client:
            resp = await client.get(
                "https://api.weixin.qq.com/sns/oauth2/access_token",
                params={
                    "appid": cfg.wx_appid,
                    "secret": cfg.base.wx_appsecret,
                    "code": code,
                    "grant_type": "authorization_code",
                },
            )
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict) and not payload.get("errcode"):
                openid = payload.get("openid")
                if isinstance(openid, str) and openid.strip():
                    return openid.strip()
    except (ValueError, httpx.HTTPError):
        pass
    raise HTTPException(502, "微信网页授权未完成，请重新扫码或重新进入")


def resolve_or_create_user(
    conn: Any,
    cfg: HopeSettings,
    *,
    openid: str,
    now: datetime,
) -> dict[str, Any]:
    env_mode = "mock" if cfg.mock_mode else "live"
    appid = cfg.wx_appid or "mock_appid"
    row = conn.execute(
        """
        INSERT INTO users (env_mode, appid, openid, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (env_mode, appid, openid) DO UPDATE
        SET updated_at = EXCLUDED.updated_at
        RETURNING id, env_mode, appid, openid, display_alias
        """,
        (env_mode, appid, openid, now, now),
    ).fetchone()
    assert row is not None
    return dict(row)


def reserved_pilot_code(conn, batch_id, label):
    """Only the recorded pilot identities are excluded from new retail purchases."""
    from .code_inventory_facts import RESERVED_PILOT_SQL
    if (batch_id,label) not in ((1,"HP1-051"),(2,"HP2-001")):
        return False
    return bool(conn.execute("SELECT 1 FROM promo_codes p WHERE p.inventory_batch_id=%s AND p.label=%s AND "+RESERVED_PILOT_SQL,
                             (batch_id,label)).fetchone())



def stall_scan_destination(conn, code, openid, now):
    """A public QR selects a screen. Only a separate activation code can authorize binding."""
    row = conn.execute("""
        SELECT inventory_batch_id,label,status FROM promo_codes
        WHERE code=%s AND paused_at IS NULL AND (expires_at IS NULL OR expires_at>%s)
          AND (status='UNBOUND' OR (status='BOUND' AND distributor_openid=%s))
        FOR UPDATE""", (code, now, openid)).fetchone()
    if not row or reserved_pilot_code(conn, row["inventory_batch_id"], row["label"]):
        return None
    if row["status"] == "UNBOUND":
        return "/h5/bind"
    return "/h5/app?view=vendor"


def issue_promo_entitlement_for_scan(
    conn: Any,
    *,
    buyer_user_id: int,
    buyer_openid: str,
    promo_code: str,
    now: datetime,
) -> tuple[str | None, str | None, str | None]:
    """
    Create a 30-minute one-time promo entitlement bound to (buyer, DIRECT_SCAN, promo_code, distributor).
    Returns (entitlement_token, error_code, error_message).
    Public /q/{code} NEVER activates unbound codes and NEVER downgrades invalid codes to organic.
    """
    normalized = promo_code.strip().upper()
    row = conn.execute(
        """
        SELECT p.id, p.code, p.label, p.status,p.paused_at,p.inventory_batch_id,p.delivered_at,p.expires_at, p.distributor_id, p.distributor_openid,
               d.status AS dist_status, d.receiver_added, d.identity_verified
        FROM promo_codes p
        LEFT JOIN distributors d ON d.id = p.distributor_id
        WHERE p.code = %s FOR UPDATE OF p
        """,
        (normalized,),
    ).fetchone()

    if row is None:
        return None, "PROMO_NOT_FOUND", "推广码不存在或已失效，请重新扫描有效摊位码（本次不会扣款）"
    if reserved_pilot_code(conn, row["inventory_batch_id"], row["label"]):
        return None, "PROMO_DISABLED", "该码不用于购买，请重新扫描有效摊位码"
    if row["status"] == "DISABLED":
        return None, "PROMO_DISABLED", "二维码已失效，请联系工作人员。"
    if row["paused_at"]:
        return None, "PROMO_DISABLED", "该推广码已停用，请联系工作人员。"
    if row["expires_at"] is not None and row["expires_at"] <= now:
        return None, "PROMO_EXPIRED", "该推广码已过期，请重新扫描有效摊位码（本次不会扣款）"
    if row["status"] == "UNBOUND":
        return None, "PROMO_UNBOUND", "尚未绑定应用，请重新扫码。"
    if row["status"] != "BOUND" or (row["inventory_batch_id"] and not row["delivered_at"]):
        return None, "PROMO_DISABLED", "该推广码已停用，请重新扫描有效摊位码（本次不会扣款）"
    if (
        row["distributor_id"] is None
        or row["dist_status"] != "ACTIVE"
        or not row["receiver_added"]
        or not row["identity_verified"]
    ):
        return None, "PROMO_RECEIVER_NOT_READY", "该摊主收款授权暂未就绪，请暂停扫码购买并联系工作人员"

    token = "pe_" + secrets.token_urlsafe(24)
    expires_at = now + timedelta(seconds=PROMO_ENTITLEMENT_TTL_SECONDS)
    conn.execute(
        """
        INSERT INTO promo_entitlements (
            token, buyer_user_id, buyer_openid, entry_type,
            promo_code_id, promo_code, distributor_id, distributor_openid,
            status, expires_at, created_at, updated_at
        )
        VALUES (%s, %s, %s, 'DIRECT_SCAN', %s, %s, %s, %s, 'ACTIVE', %s, %s, %s)
        """,
        (
            token,
            buyer_user_id,
            buyer_openid,
            row["id"],
            row["code"],
            row["distributor_id"],
            row["distributor_openid"],
            expires_at,
            now,
            now,
        ),
    )
    return token, None, None


def issue_h5_session_cookie(
    cfg: HopeSettings,
    *,
    user_id: int,
    openid: str,
    entry: str,
    promo_code: str = "",
    promo_entitlement_token: str = "",
    promo_error: str = "",
    session_ref: str = "",
) -> tuple[str, dict[str, Any]]:
    csrf = secrets.token_urlsafe(24)
    payload = {
        "role": "hope_h5_user",
        "uid": int(user_id),
        "openid": openid,
        "appid": cfg.wx_appid,
        "realm": cfg.realm_key,
        "csrf": csrf,
        "entry": entry,
        "promo": promo_code if entry == "DIRECT_SCAN" else "",
        "promo_entitlement": promo_entitlement_token if entry == "DIRECT_SCAN" else "",
        "promo_error": promo_error if entry == "DIRECT_SCAN" else "",
    }
    if session_ref:
        payload["sid"]=session_ref
    token = issue_token(payload, cfg.app_secret, ttl_seconds=SESSION_TTL_SECONDS)
    return token, payload


def require_h5_user(
    request: Request,
    cfg: HopeSettings,
    *,
    pg: PgDatabase | None = None,
    check_csrf: bool = True,
) -> dict[str, Any]:
    raw_cookie = request.cookies.get(h5_session_cookie_name(cfg), "")
    try:
        user = verify_token(raw_cookie, cfg.app_secret, "hope_h5_user")
    except AuthError as exc:
        raise HTTPException(401, "请从微信重新进入") from exc
    if user.get("appid") != cfg.wx_appid or user.get("realm") != cfg.realm_key:
        raise HTTPException(401, "授权身份与当前服务号或环境域不符，请重新进入")
    if pg is not None:
        env_mode = "mock" if cfg.mock_mode else "live"
        appid = cfg.wx_appid or "mock_appid"
        with pg.transaction("api") as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE id = %s AND openid = %s AND env_mode = %s AND appid = %s",
                (int(user["uid"]), str(user["openid"]), env_mode, appid),
            ).fetchone()
            if row is None:
                raise HTTPException(401, "登录会话已失效，请重新从微信进入")
            sid = user.get("sid")
            # Only direct legacy mock fixtures may omit the DB-backed reference.
            if (sid or not cfg.mock_mode) and not conn.execute(
                """SELECT 1 FROM hope_h5_sessions WHERE session_ref=%s AND user_id=%s
                       AND expires_at>%s""", (sid or "", row["id"], datetime.now(timezone.utc))
            ).fetchone():
                raise HTTPException(401,"登录会话已注销，请重新从微信进入")
    if check_csrf and request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get("X-Hope-CSRF", "")
        if not csrf or not csrf.isascii() or not secrets.compare_digest(csrf, str(user.get("csrf", ""))):
            raise HTTPException(403, "页面状态已过期，请刷新后重试",headers={"X-Hope-Error":"SESSION_CSRF_CHANGED"})
    return user


def activate_vendor_code(
    pg: PgDatabase,
    pay_gw: Any,
    cipher: FieldCipher,
    clock: Clock,
    *,
    activation_token: str,
    user_id: int,
    openid: str,
    display_name: str,
    phone: str,
    real_name: str,
    identity_verified: bool = False,
) -> dict[str, Any]:
    """
    Private vendor activation flow (separate from public /q/{code}).
    Commit-before-external-call:
    1) Validate unbound promo + upsert distributor in short TX (no external call while holding DB lock).
    2) Call WeChat add_profitsharing_receiver outside DB TX.
    3) Bind promo_code to distributor in short TX with unique active-code constraint.
    """
    now = clock.now_utc()
    display_name = display_name.strip()[:40]
    phone = phone.strip()[:20]
    real_name = real_name.strip()[:40]
    if not display_name:
        raise HTTPException(400, "请填写摊主称呼")

    with pg.transaction("api") as conn:
        promo = conn.execute(
            """
            SELECT id, code, label, status, expires_at
            FROM promo_codes
            WHERE activation_token = %s
            """,
            (activation_token.strip(),),
        ).fetchone()
        if promo is None:
            raise HTTPException(404, "激活链接无效")
        if promo["status"] != "UNBOUND":
            raise HTTPException(409, "该推广码已被绑定或已停用")
        if promo["expires_at"] is not None and promo["expires_at"] <= now:
            raise HTTPException(410, "该推广码已过期")

        existing_bound = conn.execute(
            "SELECT code FROM promo_codes WHERE distributor_openid = %s AND status = 'BOUND'",
            (openid,),
        ).fetchone()
        if existing_bound:
            raise HTTPException(409, "当前微信已绑定有效摊主码，每人仅可持有一个有效推广码")

        phone_enc = cipher.encrypt_text(phone, aad=f"dist:{openid}:phone") if phone else ""
        name_enc = cipher.encrypt_text(real_name, aad=f"dist:{openid}:name") if real_name else ""
        dist = conn.execute(
            """
            INSERT INTO distributors (
                user_id, openid, display_name, phone_encrypted, real_name_encrypted,
                identity_verified, status, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE', %s, %s)
            ON CONFLICT (openid) DO UPDATE
            SET user_id = EXCLUDED.user_id,
                display_name = EXCLUDED.display_name,
                phone_encrypted = CASE WHEN EXCLUDED.phone_encrypted <> '' THEN EXCLUDED.phone_encrypted ELSE distributors.phone_encrypted END,
                real_name_encrypted = CASE WHEN EXCLUDED.real_name_encrypted <> '' THEN EXCLUDED.real_name_encrypted ELSE distributors.real_name_encrypted END,
                identity_verified = distributors.identity_verified,
                updated_at = EXCLUDED.updated_at
            RETURNING id, receiver_added
            """,
            (user_id, openid, display_name, phone_enc, name_enc, identity_verified, now, now),
        ).fetchone()
        assert dist is not None
        dist_id = int(dist["id"])
        promo_id = int(promo["id"])
        promo_code = str(promo["code"])
        promo_label = str(promo["label"])

    # External WeChat call OUTSIDE DB transaction
    receiver_ok = False
    receiver_err = ""
    try:
        pay_gw.add_profitsharing_receiver(openid=openid, real_name=real_name or None)
        receiver_ok = True
    except Exception as exc:
        receiver_err = str(exc)[:500]

    now2 = clock.now_utc()
    with pg.transaction("api") as conn:
        conn.execute(
            """
            UPDATE distributors
            SET receiver_added = %s,
                receiver_add_error = %s,
                receiver_verified_at = CASE WHEN %s THEN %s ELSE receiver_verified_at END,
                updated_at = %s
            WHERE id = %s
            """,
            (receiver_ok, receiver_err, receiver_ok, now2, now2, dist_id),
        )
        if not receiver_ok:
            raise HTTPException(502, f"微信分账接收方授权失败：{receiver_err}")

        cur = conn.execute(
            """
            UPDATE promo_codes
            SET status = 'BOUND',
                distributor_id = %s,
                distributor_openid = %s,
                bound_at = %s,
                updated_at = %s
            WHERE id = %s AND status = 'UNBOUND'
            """,
            (dist_id, openid, now2, now2, promo_id),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, "该推广码已被他人绑定")

        conn.execute(
            """
            INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, metadata_json, created_at)
            VALUES ('USER', %s, 'VENDOR_CODE_ACTIVATED', 'PROMO_CODE', %s, %s::jsonb, %s)
            """,
            (str(user_id), promo_code, f'{{"distributor_id":{dist_id}}}', now2),
        )

    return {
        "status": "BOUND",
        "code": promo_code,
        "label": promo_label,
        "distributor_id": dist_id,
        "receiver_added": True,
    }
