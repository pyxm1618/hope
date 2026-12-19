"""WeChat in-app web checkout. A deployment serves one immutable payment realm."""
from __future__ import annotations

import re
import secrets
from pathlib import Path
from urllib.parse import urlencode
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from .config import Settings
from .wechat_auth import AuthError, issue_token, verify_token

COOKIE = "hope_h5_session"
FLOW = "hope_h5_oauth"
CODE = re.compile(r"[A-Z0-9_-]{1,64}", re.ASCII)
ENTRIES = {"DIRECT_SCAN", "ORGANIC", "SHARE", "RENEWAL"}
HERE = Path(__file__).resolve().parent
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}


def _cookie(response, name, value, max_age, cfg):
    response.set_cookie(name, value, httponly=True, secure=not cfg.mock_mode or cfg.public_base_url.startswith("https://"),
                        samesite="lax", max_age=max_age, path="/")


def identity_from_cookie(request: Request, cfg: Settings) -> dict:
    try:
        user = verify_token(request.cookies.get(COOKIE, ""), cfg.app_secret, "h5_user")
    except AuthError as exc:
        raise HTTPException(401, "请从微信重新进入") from exc
    if user.get("appid") != cfg.wx_appid or user.get("entry") not in ENTRIES:
        raise HTTPException(401, "授权身份与当前服务号不符")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get("X-Hope-CSRF", "")
        if not csrf or not secrets.compare_digest(csrf, user["csrf"]):
            raise HTTPException(403, "页面已过期，请刷新后重试")
    return user


def entry_response(cfg: Settings, entry: str, code: str = ""):
    normalized = code.strip().upper()
    if entry not in ENTRIES or (entry == "DIRECT_SCAN" and not CODE.fullmatch(normalized)):
        raise HTTPException(400, "推广码格式不正确，请重新扫码")
    nonce = secrets.token_urlsafe(24)
    state = issue_token({"role": "h5_oauth", "appid": cfg.wx_appid, "state": nonce,
                         "entry": entry, "promo": normalized}, cfg.app_secret, 300)
    callback = f"{cfg.public_base_url}/h5/oauth/callback"
    if cfg.mock_mode:
        url = "/h5/oauth/callback?" + urlencode({"code": "local", "state": nonce})
    else:
        url = "https://open.weixin.qq.com/connect/oauth2/authorize?" + urlencode({
            "appid": cfg.wx_appid, "redirect_uri": callback, "response_type": "code",
            "scope": "snsapi_base", "state": nonce}) + "#wechat_redirect"
    response = RedirectResponse(url, 303, headers=HEADERS)
    _cookie(response, FLOW, state, 300, cfg)
    return response


async def exchange_web_code(cfg: Settings, code: str) -> str:
    # Never include the access token, OAuth code, secret or upstream URL in errors.
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            res = await client.get("https://api.weixin.qq.com/sns/oauth2/access_token",
                                   params={"appid": cfg.wx_appid, "secret": cfg.wx_appsecret,
                                           "code": code, "grant_type": "authorization_code"})
            res.raise_for_status()
            payload = res.json()
            openid = payload.get("openid") if isinstance(payload, dict) and not payload.get("errcode") else None
            if isinstance(openid, str) and openid:
                return openid
    except (ValueError, httpx.HTTPError):
        pass
    raise HTTPException(502, "微信网页授权未完成，请重新进入")


def install_h5(app: FastAPI, cfg: Settings) -> None:
    @app.get("/h5")
    def natural():
        return entry_response(cfg, "ORGANIC")

    @app.get("/h5/share")
    def share():
        # Public acquisition link, not a gift redemption or vendor commission.
        return entry_response(cfg, "SHARE")

    @app.get("/h5/renew")
    def renew():
        return entry_response(cfg, "RENEWAL")

    @app.get("/h5/oauth/callback")
    async def callback(request: Request, state: str = "", code: str = ""):
        try:
            flow = verify_token(request.cookies.get(FLOW, ""), cfg.app_secret, "h5_oauth")
        except AuthError as exc:
            raise HTTPException(400, "网页授权已过期，请重新扫码") from exc
        if (not code or not state or not secrets.compare_digest(flow["state"], state)
                or flow["appid"] != cfg.wx_appid):
            raise HTTPException(400, "微信授权状态不一致，请重新进入")
        if cfg.mock_mode:
            # Stable local-only identity per browser. Never supplied by URL.
            try:
                previous = verify_token(request.cookies.get(COOKIE, ""), cfg.app_secret, "h5_user")
                openid = previous["openid"] if previous.get("appid") == cfg.wx_appid else None
            except AuthError:
                openid = None
            openid = openid or "mock_web_" + secrets.token_hex(12)
        else:
            openid = await exchange_web_code(cfg, code)
        page = secrets.token_urlsafe(12)
        token = issue_token({"role": "h5_user", "openid": openid, "appid": cfg.wx_appid,
                             "csrf": secrets.token_urlsafe(24), "page": page, "entry": flow["entry"],
                             "promo": flow["promo"]}, cfg.app_secret, 1800)
        response = RedirectResponse("/h5/home/" + page, 303, headers=HEADERS)
        response.delete_cookie(FLOW, path="/")
        _cookie(response, COOKIE, token, 1800, cfg)
        return response

    @app.get("/h5/home/{page}")
    def home(page: str, request: Request):
        def expired():
            return HTMLResponse('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                                '<title>入口已过期</title><h1>入口已过期</h1>'
                                '<p>请重新扫描原二维码，或重新打开原始链接。未发起新扣款。</p></html>',
                                status_code=409, headers=HEADERS)
        try:
            user = identity_from_cookie(request, cfg)
        except HTTPException:
            return expired()
        if page != user["page"]:
            return expired()
        return FileResponse(HERE / "h5.html", media_type="text/html", headers=HEADERS)

    @app.get("/h5/app.js")
    def script():
        return FileResponse(HERE / "h5.js", media_type="application/javascript", headers=HEADERS)

    @app.get("/api/h5/session")
    def session(request: Request):
        user = identity_from_cookie(request, cfg)
        return JSONResponse({"entry": user["entry"], "promo": user["promo"], "csrf": user["csrf"],
                             "appid": cfg.wx_appid, "mock": cfg.mock_mode, "page": user["page"]}, headers=HEADERS)
