from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .auth import SECURITY_HEADERS
from .clock import Clock
from .config import HopeSettings
from .pg import PgDatabase

ADMIN_API = "/api/hope/admin"
ADMIN_COOKIE = "__Host-hope-admin"
LOCAL_ADMIN_COOKIE = "hope_admin_local"
CSRF_HEADER = "X-CSRF-Token"
ADMIN_SESSION_SECONDS = 1800
LOGIN_WINDOW_SECONDS = 300
LOGIN_ATTEMPTS = 10
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ADMIN_ACTOR = "admin"


def _fail(status: int, message: str, **headers: str) -> HTTPException:
    return HTTPException(status, message, headers={**SECURITY_HEADERS, **headers})


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    port = parsed.port
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default_port = (parsed.scheme == "https" and port == 443) or (parsed.scheme == "http" and port == 80)
    return f"{parsed.scheme}://{host}" + (f":{port}" if port and not default_port else "")


def _session_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AdminSessions:
    def __init__(self, pg: PgDatabase, cfg: HopeSettings, clock: Clock):
        self.pg = pg
        self.cfg = cfg
        self.clock = clock
        self.origin = _origin(cfg.public_base_url)
        parsed = urlsplit(self.origin)
        # Plain HTTP is a local mock convenience only. It never authenticates a production request.
        self.secure = not (
            cfg.mock_mode and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        )
        self.cookie_name = ADMIN_COOKIE if self.secure else LOCAL_ADMIN_COOKIE

    def check_transport(self, request: Request) -> None:
        if self.secure and request.url.scheme != "https":
            raise _fail(403, "管理端仅通过 HTTPS 提供")

    def check_mutation_source(self, request: Request) -> None:
        # Neither Host nor a client-supplied X-Forwarded-Host chooses the trusted origin.
        self.check_transport(request)
        site = request.headers.get("Sec-Fetch-Site")
        if site is not None and site != "same-origin":
            raise _fail(403, "管理请求来源无效")
        seen = request.headers.get("Origin")
        if seen is None and request.headers.get("Referer"):
            try:
                seen = _origin(request.headers["Referer"])
            except ValueError:
                pass
        if seen != self.origin:
            raise _fail(403, "管理请求来源无效")

    def cookie_digest(self, request: Request) -> str | None:
        token = request.cookies.get(self.cookie_name, "")
        return _session_digest(token) if (len(token) == 43 and token.isascii()) else None

    @staticmethod
    def public(session: dict[str, Any]) -> dict[str, str]:
        return {"sub": ADMIN_ACTOR, "csrf_token": session["csrf_token"], "expires_at": session["expires_at"].astimezone(timezone.utc).isoformat()}

    @staticmethod
    def _audit(conn: Any, kind: str, now: Any) -> None:
        # No cookie, CSRF token, credentials, IP or request data in the audit log.
        conn.execute(
            """INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, created_at)
               VALUES ('ADMIN', %s, %s, 'ADMIN_ACCOUNT', %s, %s)""",
            (ADMIN_ACTOR, kind, ADMIN_ACTOR, now),
        )

    def login(self, request: Request, password: str) -> JSONResponse:
        self.check_mutation_source(request)
        now = self.clock.now_utc()
        oldest = now - timedelta(seconds=LOGIN_WINDOW_SECONDS)
        client = request.client.host if request.client else "unknown"
        client_key = hmac.digest(self.cfg.app_secret.encode("utf-8"), client.encode("utf-8"), "sha256").hex()
        expected = self.cfg.admin_password
        try:
            matches = bool(expected) and hmac.compare_digest(password.encode("utf-8"), expected.encode("utf-8"))
        except UnicodeEncodeError:
            matches = False
        expires_at = now + timedelta(seconds=ADMIN_SESSION_SECONDS)
        with self.pg.transaction("api") as conn:
            active = conn.execute("SELECT enabled FROM hope_admin_access WHERE id=1 FOR SHARE").fetchone()
            if not active or not active["enabled"]:
                raise _fail(403, "运营账号未启用")
            # The single atomic reservation applies across workers and survives restarts.
            attempt = conn.execute(
                """INSERT INTO hope_admin_login_limits (client_key, window_started_at, attempts)
                   VALUES (%s, %s, 1)
                   ON CONFLICT (client_key) DO UPDATE SET
                       window_started_at=CASE WHEN hope_admin_login_limits.window_started_at<=%s
                                             THEN EXCLUDED.window_started_at ELSE hope_admin_login_limits.window_started_at END,
                       attempts=CASE WHEN hope_admin_login_limits.window_started_at<=%s
                                     THEN 1 ELSE hope_admin_login_limits.attempts+1 END
                   WHERE hope_admin_login_limits.window_started_at<=%s OR hope_admin_login_limits.attempts<%s
                   RETURNING attempts""",
                (client_key, now, oldest, oldest, oldest, LOGIN_ATTEMPTS),
            ).fetchone()
            # Keep a bounded audit signal: one failure and one limit event per
            # client/window. The durable counter already records attempt count.
            if attempt and not matches and attempt["attempts"] in (1,LOGIN_ATTEMPTS):
                self._audit(conn,"ADMIN_LOGIN_FAILED" if attempt["attempts"]==1 else "ADMIN_LOGIN_LIMIT_REACHED",now)
            if attempt and matches:
                token = secrets.token_urlsafe(32)
                csrf = secrets.token_urlsafe(32)
                conn.execute("DELETE FROM hope_admin_login_limits WHERE client_key=%s", (client_key,))
                conn.execute("DELETE FROM hope_admin_sessions WHERE expires_at<=%s", (now,))
                prior = self.cookie_digest(request)
                if prior:
                    conn.execute("DELETE FROM hope_admin_sessions WHERE cookie_digest=%s", (prior,))
                conn.execute(
                    "INSERT INTO hope_admin_sessions (cookie_digest, csrf_token, created_at, expires_at) VALUES (%s,%s,%s,%s)",
                    (_session_digest(token), csrf, now, expires_at),
                )
                self._audit(conn, "ADMIN_LOGIN", now)
                conn.execute(
                    """DELETE FROM hope_admin_login_limits WHERE client_key IN (
                           SELECT client_key FROM hope_admin_login_limits WHERE window_started_at<=%s
                           ORDER BY window_started_at LIMIT 100 FOR UPDATE SKIP LOCKED
                       )""",
                    (oldest,),
                )
        if not attempt:
            raise _fail(429, "管理员登录失败次数过多，请稍后再试", **{"Retry-After": str(LOGIN_WINDOW_SECONDS)})
        if not matches:
            raise _fail(401, "管理员密码错误")
        response = JSONResponse({**self.public({"csrf_token": csrf, "expires_at": expires_at}),"mock":self.cfg.mock_mode}, headers=SECURITY_HEADERS)
        response.set_cookie(
            self.cookie_name, token, max_age=ADMIN_SESSION_SECONDS, httponly=True,
            secure=self.secure, samesite="strict", path="/",
        )
        return response

    def require(self, request: Request) -> dict[str, Any]:
        self.check_transport(request)
        digest = self.cookie_digest(request)
        if not digest:
            raise _fail(401, "需要管理员登录")
        with self.pg.transaction("api") as conn:
            session = conn.execute(
                """SELECT s.cookie_digest,s.csrf_token,s.expires_at FROM hope_admin_sessions s
                   JOIN hope_admin_access a ON a.id=1 AND a.enabled
                   WHERE s.cookie_digest=%s AND s.expires_at>%s""",
                (digest, self.clock.now_utc()),
            ).fetchone()
        if session is None:
            raise _fail(401, "管理员会话已失效，请重新登录")
        if request.method not in SAFE_METHODS:
            self.check_mutation_source(request)
            presented = request.headers.get(CSRF_HEADER, "")
            if not presented.isascii() or not hmac.compare_digest(presented, session["csrf_token"]):
                raise _fail(403, "管理请求安全凭证无效")
        return {**session, "sub": ADMIN_ACTOR}

    def logout(self, session: dict[str, Any]) -> JSONResponse:
        with self.pg.transaction("api") as conn:
            removed = conn.execute(
                "DELETE FROM hope_admin_sessions WHERE cookie_digest=%s", (session["cookie_digest"],),
            ).rowcount
            if removed:
                self._audit(conn, "ADMIN_LOGOUT", self.clock.now_utc())
        response = JSONResponse({"signed_out": True}, headers=SECURITY_HEADERS)
        response.delete_cookie(self.cookie_name, path="/", httponly=True, secure=self.secure, samesite="strict")
        return response
