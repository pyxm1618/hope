"""Only the authenticated claim action may allocate an invitation."""
from datetime import datetime

from fastapi.testclient import TestClient

from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_m5_http_e2e import _enter


def test_invite_entry_requires_identity_and_preserves_private_handoff():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=Clock(datetime(2026,12,24,21,30,tzinfo=BJ_TZ)))
        with TestClient(app, base_url=cfg.public_base_url) as client:
            invitation = "/h5/c/sampleInviteHandOff"
            outside = client.get(invitation, follow_redirects=False)
            assert outside.status_code == 303
            assert outside.headers["location"] == "/h5/app#view=invite"
            assert "no-store" in outside.headers["cache-control"]
            wechat = client.get(invitation, headers={"User-Agent": "MicroMessenger/8.0"}, follow_redirects=False)
            assert wechat.headers["location"].startswith("/h5/oauth/callback?")
            assert "sampleInviteHandOff" not in wechat.headers["location"]
            session = _enter(client, "/h5", "local-browser-guest")
            existing = client.get(invitation, follow_redirects=False)
            assert existing.headers["location"] == "/h5/app#view=invite&token=sampleInviteHandOff"
            assert client.get("/api/hope/session").json()["user_id"] == session["user_id"]
            with app.state.hope_pg.transaction() as conn:
                assert conn.execute("SELECT count(*) AS n FROM seats").fetchone()["n"] == 0
