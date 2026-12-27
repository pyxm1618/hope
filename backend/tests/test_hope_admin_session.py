from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.hope.admin_session import ADMIN_COOKIE
from app.hope.clock import Clock
from app.hope.router import create_hope_app

from pg_test_helper import isolated_test_schema, make_test_hope_settings

ORIGIN = "https://hope-admin.example"
API = "/api/hope/admin"
LOGIN_HEADERS = {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}


def test_https_cookie_session_source_checks_logout_and_safe_audit():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": ORIGIN})
        app = create_hope_app(cfg)
        with TestClient(app, base_url=ORIGIN) as client:
            for path in ("/admin", "/h5/admin"):
                assert client.get(path).status_code == 200
            anon = client.get(API + "/metrics")
            assert anon.status_code == 401 and "no-store" in anon.headers["Cache-Control"]
            assert client.post(API + "/login", json={"password": cfg.admin_password}).status_code == 403
            fixture = client.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password})
            assert fixture.status_code == 200
            session_cookie = fixture.cookies.get(ADMIN_COOKIE)
            assert session_cookie
            cookie_attrs = fixture.headers["Set-Cookie"].lower()
            assert "secure" in cookie_attrs and "httponly" in cookie_attrs
            assert "samesite=strict" in cookie_attrs and "path=/" in cookie_attrs and "domain=" not in cookie_attrs
            assert "max-age=1800" in cookie_attrs
            session = fixture.json()
            assert session["sub"] == "admin" and "token" not in session
            assert client.get(API + "/session").json() == session
            assert client.get(API + "/metrics").status_code == 200
            transfer = {"Cookie": f"{ADMIN_COOKIE}={session_cookie}"}
            assert client.post(API + "/logout", headers=LOGIN_HEADERS).status_code == 403
            assert client.get(API + "/session").status_code == 200
            auth = {**LOGIN_HEADERS, "X-CSRF-Token": session["csrf_token"]}
            denied = client.post(API + "/logout", headers={**auth, "Origin": "https://other.example"})
            assert denied.status_code == 403 and "no-store" in denied.headers["Cache-Control"]
            response = client.post(API + "/logout", headers=auth)
            assert response.status_code == 200 and "Max-Age=0" in response.headers["Set-Cookie"]
            assert client.get(API + "/session", headers=transfer).status_code == 401
            assert client.get(API + "/session", headers={"Authorization": "Bearer previous-interface-fixture"}).status_code == 401
            with app.state.hope_pg.transaction() as conn:
                rows = conn.execute(
                    "SELECT event_type,actor_type,actor_id,resource_type,resource_id,reason,metadata_json FROM audit_events ORDER BY id"
                ).fetchall()
                assert [r.pop("event_type") for r in rows] == ["ADMIN_LOGIN", "ADMIN_LOGOUT"]
                assert all(r == {"actor_type": "ADMIN", "actor_id": "admin", "resource_type": "ADMIN_ACCOUNT",
                                 "resource_id": "admin", "reason": "", "metadata_json": {}} for r in rows)


def test_sessions_expire_server_side_survive_worker_refresh_and_are_revoked_when_disabled():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": ORIGIN})
        clock = Clock(datetime(2026, 12, 20, 12, tzinfo=timezone.utc))
        app = create_hope_app(cfg, clock=clock)
        second = create_hope_app(cfg, clock=clock, run_migrations=False)
        with TestClient(app, base_url=ORIGIN) as client, TestClient(second, base_url=ORIGIN) as other:
            def sign_in() -> str:
                result = client.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password})
                assert result.status_code == 200
                return result.cookies.get(ADMIN_COOKIE)

            cookie = sign_in()
            header = {"Cookie": f"{ADMIN_COOKIE}={cookie}"}
            assert other.get(API + "/session", headers=header).status_code == 200

            rotated = sign_in()
            assert rotated != cookie
            assert other.get(API + "/session", headers=header).status_code == 401
            clock.advance(minutes=30)
            assert client.get(API + "/session").status_code == 401

            cookie = sign_in()
            header = {"Cookie": f"{ADMIN_COOKIE}={cookie}"}
            with app.state.hope_pg.transaction() as conn:
                conn.execute("UPDATE hope_admin_access SET enabled=FALSE WHERE id=1")
            assert other.get(API + "/session", headers=header).status_code == 401
            assert client.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password}).status_code == 403
            with app.state.hope_pg.transaction() as conn:
                conn.execute("UPDATE hope_admin_access SET enabled=TRUE WHERE id=1")
            assert other.get(API + "/session", headers=header).status_code == 401
            assert sign_in()


def test_rate_limit_is_shared_and_recovers_at_the_end_of_the_window():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": ORIGIN})
        clock = Clock(datetime(2026, 12, 20, 12, tzinfo=timezone.utc))
        app = create_hope_app(cfg, clock=clock)
        second = create_hope_app(cfg, clock=clock, run_migrations=False)
        with TestClient(app, base_url=ORIGIN) as a, TestClient(second, base_url=ORIGIN) as b:
            for n in range(10):
                assert (a if n % 2 else b).post(
                    API + "/login", headers=LOGIN_HEADERS, json={"password": "不正确的本地测试口令"}
                ).status_code == 401
            denied = b.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password})
            assert denied.status_code == 429 and denied.headers["Retry-After"] == "300"
            clock.advance(minutes=5)
            assert a.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password}).status_code == 200


def test_capacity_admin_only_csrf_stale_changes_and_limits():
    path = API + "/ai-capacity"
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": ORIGIN}, ai_day_attempt_budget=0)
        with TestClient(create_hope_app(cfg), base_url=ORIGIN) as client:
            assert client.get(path).status_code == 401
            login = client.post(API + "/login", headers=LOGIN_HEADERS, json={"password": cfg.admin_password})
            auth = {**LOGIN_HEADERS, "X-CSRF-Token": login.json()["csrf_token"]}
            report = client.get(path).json()
            assert report["day_limit"] == report["revision"] == 0
            req = dict(people=1000, day=report["day"], revision=0)
            assert client.post(path, headers=LOGIN_HEADERS, json=req).status_code == 403
            for value in (-1, True, 10001, "1000", 1.1):
                assert client.post(path, headers=auth, json={**req, "people": value}).status_code == 422
            assert client.post(path, headers=auth, json={**req, "day": "2000-01-01"}).status_code == 409
            result = client.post(path, headers=auth, json=req).json()
            assert result["day_limit"] == result["available"] == 52000
            assert result["available_seats"] == 1000
            assert client.post(path, headers=auth, json=req).status_code == 409
            req.update(people=0, revision=result["revision"])
            assert client.post(path, headers=auth, json=req).json()["day_limit"] == 0
