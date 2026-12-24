from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from .config import Settings
from .log_sanitize import install_httpx_redaction, redact_secrets

install_httpx_redaction()


class AuthError(Exception):
    pass


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def issue_token(payload: dict[str, Any], secret: str, ttl_seconds: int = 86400 * 7) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + ttl_seconds
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded = _b64url_encode(raw)
    sig = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(sig)}"


def verify_token(token: str, secret: str, expected_role: str | None = None) -> dict[str, Any]:
    if not token or not token.isascii() or "." not in token:
        raise AuthError("无效的登录凭证")
    encoded, sig_part = token.split(".", 1)
    expected_sig = _b64url_encode(
        hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_part, expected_sig):
        raise AuthError("登录凭证签名无效")
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise AuthError("登录凭证解析失败") from exc
    if int(payload.get("exp", 0)) < int(time.time()):
        raise AuthError("登录已过期，请重新登录")
    if expected_role and payload.get("role") != expected_role:
        raise AuthError("无权限访问")
    return payload


async def code2session(
    code: str,
    settings: Settings,
    mock_openid: str | None = None,
) -> dict[str, str]:
    """将小程序 wx.login 获取的临时 code 换取微信 openid。"""
    if settings.mock_mode:
        if mock_openid:
            openid = mock_openid.strip()
        else:
            digest = hashlib.sha256((code or "default").encode("utf-8")).hexdigest()[:16]
            openid = f"mock_openid_{digest}"
        return {"openid": openid, "session_key": "mock_session_key"}

    if not settings.wx_appid or not settings.wx_appsecret:
        raise AuthError("服务端未配置 WX_APPID 或 WX_APPSECRET")
    if not code:
        raise AuthError("缺少微信登录 code")

    url = "https://api.weixin.qq.com/sns/jscode2session"
    params = {
        "appid": settings.wx_appid,
        "secret": settings.wx_appsecret,
        "js_code": code,
        "grant_type": "authorization_code",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AuthError(f"连接微信登录服务失败，请稍后重试: {redact_secrets(str(exc))}") from exc

    if data.get("errcode"):
        raise AuthError(f"微信登录失败({data.get('errcode')}): {data.get('errmsg')}")
    openid = data.get("openid")
    if not openid:
        raise AuthError("微信登录未返回 openid")
    return {
        "openid": openid,
        "session_key": data.get("session_key", ""),
        "unionid": data.get("unionid", ""),
    }
