"""Return entry, server-side isolation and draft lifecycle. Synthetic identities only."""
from datetime import datetime

from fastapi.testclient import TestClient

from app.hope.clock import BJ_TZ, Clock
from app.hope.experiences import cleanup_expired_experience
from app.hope.orders import _prepay_args
from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_m5_http_e2e import _csrf, _enter


def test_require_confirmation_and_keep_unsent_drafts_private():
    with isolated_test_schema() as dsn:
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as client:
            session = _enter(client, "/h5", "return-entry-writer")
            headers = _csrf(session)
            quote = client.get("/api/hope/checkout/quote").json()
            req = dict(quote_day=quote["quote_day"], terms_version=quote["after_sales_terms_version"],
                       displayed_terms_version=AFTER_SALES_TERMS_VERSION,
                       checkout_intent="save_entry", seat_count=2, agreed_after_sales=True,
                       unlock_date=quote["unlock_date_default"])
            qr = client.get("/api/hope/cards/qr.png?kind=return_entry")
            assert qr.status_code == 200 and qr.content.startswith(b"\x89PNG")
            for ack in ({}, {"return_entry_saved": False}, {"return_entry_saved": "true"}):
                result = client.post("/api/hope/orders", headers=headers, json=req | ack)
                assert result.status_code in (400, 422)
            assert client.get("/api/hope/orders/mine").json()["items"] == []
            req["return_entry_saved"] = True
            order = client.post("/api/hope/orders", headers=headers, json=req).json()
            number = order["out_trade_no"]
            home = "/api/hope/wishes/mine?purchase=all"
            assert client.get(home).json()["pending_orders"][0]["out_trade_no"] == number
            with app.state.hope_pg.transaction() as conn:
                row = conn.execute("SELECT * FROM orders WHERE out_trade_no=%s", (number,)).fetchone()
                assert row["return_entry_confirmed_at"] is not None
                assert "时光存折" in _prepay_args(row)["description"]
                assert "HOPE跨年愿望" in _prepay_args(dict(row, return_entry_confirmed_at=None))["description"]
            paid = client.post("/api/hope/mock/pay-success/" + number, headers=headers, json={}).json()
            eid = paid["experience_id"]
            mine = client.get(home).json()
            assert not mine["pending_orders"]
            seat = mine["items"][0]["my_seat_id"]
            draft_url = f"/api/hope/seats/{seat}/draft"
            draft = client.get(draft_url).json()
            unsent = dict(stage="opening", text="未发送的想法", expected_step=0,
                          expected_draft_version=draft["draft_version"], revision=0)
            url = f"/api/hope/seats/{seat}/unsent"
            assert client.put(url, json=unsent, headers=headers).status_code == 200
            assert client.put(url, json=unsent, headers=headers).status_code == 409
            unsent["previous"] = {"stage": unsent["stage"], "text": unsent["text"]}
            unsent["text"] += "，最后一句"
            assert client.put(url, json=unsent, headers=headers).json()["revision"] == 2
            sent = f"/api/hope/experiences/{eid}/sent"
            gift = client.get(sent).json()["seats"][0]
            invitation = f"/api/hope/seats/{gift['seat_id']}/invitation-draft"
            body = dict(body="没有制卡的祝愿", sender="小林", recipient="阿宁",
                        version=gift["seat_version"], revision=0)
            assert client.put(invitation, json=body, headers=headers).status_code == 200
            assert client.put(invitation, json=body, headers=headers).status_code == 409
            body["previous"] = {k: body[k] for k in ("body", "sender", "recipient")}
            body["body"] += "，最后一句"
            assert client.put(invitation, json=body, headers=headers).json()["revision"] == 2
            assert body["body"] not in client.get(sent).text
            assert client.get(sent).json()["seats"][0]["available"]
            other = _enter(client, "/h5", "return-different-person")
            assert not client.get(home).json()["items"]
            assert client.get(invitation).status_code == 403
            assert client.put(invitation, headers=_csrf(other), json=body).status_code == 403
            assert client.get(draft_url).status_code == 403
            _enter(client, "/h5", "return-entry-writer")
            assert client.get(invitation).json()["draft"]["body"] == body["body"]
            restored = client.get(draft_url).json()
            assert restored["unsent"]["text"] == unsent["text"]
            assert not restored["current_wish"] and not restored["recent_guide_history"]
            with app.state.hope_pg.transaction() as conn:
                for value, sql in [(body["body"], "SELECT invitation_draft_encrypted FROM seats WHERE id=%s"),
                                   (unsent["text"], "SELECT unsent_encrypted FROM wish_drafts WHERE seat_id=%s")]:
                    ident = gift["seat_id"] if value == body["body"] else seat
                    encrypted = next(iter(conn.execute(sql, (ident,)).fetchone().values()))
                    assert encrypted and value not in encrypted
            clock.advance(days=30)
            cleanup_expired_experience(app.state.hope_pg, clock, experience_id=eid)
            with app.state.hope_pg.transaction() as conn:
                assert not conn.execute("SELECT 1 FROM seats WHERE experience_id=%s AND invitation_draft_encrypted<>''", (eid,)).fetchone()
                assert not conn.execute("SELECT 1 FROM wish_drafts WHERE experience_id=%s AND unsent_encrypted<>''", (eid,)).fetchone()


def test_closed_webview_recovers_payment_and_autosaves():
    import os

    import pytest
    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE") != "1":
        pytest.skip("requires loopback Chromium")
    with local_browser_server() as (_, run):
        run("hope_return_entry.cjs")


def test_pagehide_only_supersedes_the_exact_pending_edit():
    from tests.test_hope_frontend_receipts import pair

    with isolated_test_schema() as dsn:
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as client:
            _, receiver, _, seat, invite, version = pair(app.state, clock)
            session = _enter(client, "/h5", receiver["openid"])
            headers = _csrf(session)
            path = f"/api/hope/seats/{seat}"
            url = path + "/draft"
            base = dict(expected_draft_version=version, mode="HANDWRITTEN")
            first = dict(base, wish_text="写到一半")
            last = dict(base, wish_text="写完了", previous_text="写到一半")
            assert client.put(url, json=first, headers=headers).status_code == 200
            assert client.put(url, json=dict(last, previous_text="另一页"), headers=headers).status_code == 409
            assert client.put(url, json=last, headers=headers).json()["draft_version"] == version + 2
            assert client.put(url, json=dict(last, previous_text="写完了"), headers=headers).status_code == 409
            # Reversed arrival: undo back to the original must still block the older PUT.
            first["expected_draft_version"] = last["expected_draft_version"] = version + 2
            assert client.put(url, json=last, headers=headers).json()["draft_version"] == version + 3
            assert client.put(url, json=first, headers=headers).status_code == 409
            assert client.get(url).json()["current_wish"] == "写完了"
            reply = dict(partial=True, invite_id=invite, expected_draft_version=version + 3,
                         expected_reply_version=0, body="回赠", signature="小林")
            previous = {"body": "回赠", "signature": "小林"}
            assert client.put(path + "/reply", json=reply, headers=headers).json()["reply_version"] == 1
            final = dict(reply, body="回赠的最后一句", previous=previous)
            assert client.put(path + "/reply", json=final, headers=headers).json()["reply_version"] == 2
            assert client.get(url).json()["reply"]["body"] == final["body"]
