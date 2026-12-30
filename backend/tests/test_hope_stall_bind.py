"""Local-only regression for the shared printed QR and private six-character activation."""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

import psycopg
import pytest

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.hope import codes_ops
from app.hope.admin import create_promo_batch
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.router import create_hope_app
from app.wechat_pay import PayResult
from tests.pg_test_helper import invite_test_friend, isolated_test_schema, make_test_hope_settings
from tests.test_hope_h5_browser_smoke import local_browser_server


BIND = "/api/hope/vendor/bind"


def batch(pg, clock, count=1):
    return codes_ops.make_batch(
        pg,
        clock,
        request_id="binding-code-check",
        name="摊位绑定测试",
        location="测试市集",
        prefix="HP",
        count=count,
        actor="fixture",
    )["items"]


@pytest.mark.skipif(
    os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="local Chromium required"
)
def test_mobile_scan_bind_and_rescan():
    with local_browser_server() as (clock, run):
        app = run.app.state
        code = batch(app.hope_pg, clock)[0]["code"]
        run(
            "hope_stall_bind.cjs",
            HOPE_TEST_CODE=code,
            HOPE_OPS_PASS=app.hope_cfg.admin_password,
        )
        with app.hope_pg.transaction("api") as conn:
            visits = conn.execute(
                "SELECT buyer_openid FROM promo_entitlements"
            ).fetchall()
            assert visits == [{"buyer_openid": "binding-buyer"}]
            assert not conn.execute("SELECT 1 FROM orders").fetchone()
            assert conn.execute(
                "SELECT state FROM code_activation_applications"
            ).fetchall() == [{"state": "BOUND"}]


@pytest.fixture
def stall():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 29, 14, 0, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as client:
            assert cfg.mock_mode
            pg = app.state.hope_pg
            records = batch(pg, clock, count=2)
            yield client, app.state, clock, records[0]["code"], records[1]["code"]


def _login_admin(client, cfg):
    response = client.post(
        "/api/hope/admin/login",
        headers={"Origin": cfg.public_base_url},
        json={"password": cfg.admin_password},
    )
    assert response.status_code == 200
    return {
        "Origin": cfg.public_base_url,
        "X-CSRF-Token": response.json()["csrf_token"],
    }


def _scan(client, code, who):
    page = client.get("/q/" + code, params={"mock_openid": who})
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert page.url.path == "/h5/bind"
    status = client.get(BIND)
    assert status.status_code == 200 and "no-store" in status.headers["cache-control"]
    assert status.json()["state"] == "READY"
    return {"X-Hope-CSRF": status.json()["csrf"]}


def _issue(client, code, headers, version=1):
    response = client.post(
        f"/api/hope/admin/codes/{code}/activation-code",
        headers=headers,
        json={"version": version},
    )
    assert (
        response.status_code == 200 and "no-store" in response.headers["cache-control"]
    )
    issued = response.json()
    assert "private_activation_url" not in issued and "activation_token" not in issued
    assert re.fullmatch(r"[A-Z0-9]{6}", issued["activation_code"]) is not None
    return issued["activation_code"]


def _submit(client, headers, pin, agreed=True):
    return client.post(
        BIND, headers=headers, json={"activation_code": pin, "agreed": agreed, "terms_version":"HOPE_VENDOR_V3_2026"}
    )


def test_one_time_code_is_bound_to_qr_and_wechat(stall):
    client, app, clock, code, other = stall
    ops = _login_admin(client, app.hope_cfg)
    stem = "/api/hope/admin/codes/" + code
    assert (
        client.post(stem + "/invite", headers=ops, json={"version": 1}).status_code
        == 404
    )
    assert (
        client.post(stem + "/activation-code", json={"version": 1}).status_code == 403
    )
    pin = _issue(client, code, ops)
    assert client.get(BIND).status_code == 401
    inventory = client.get("/api/hope/admin/codes", headers=ops)
    assert pin not in inventory.text
    assert not any(r["delivered_at"] for r in inventory.json()["items"])
    wrong_stall = _scan(client, other, "shopkeeper")
    assert _submit(client, wrong_stall, pin).status_code == 400
    owner = _scan(client, code, "shopkeeper")
    assert _submit(client, wrong_stall, pin).status_code == 403
    for stale in ("", "previous", "HOPE_VENDOR_V2_2026"):
        assert client.post(BIND, headers=owner, json={"activation_code":pin, "agreed":True,
                           "terms_version":stale}).status_code == 409
    assert _submit(client, owner, pin, False).status_code == 400
    assert _submit(client, owner, pin, "yes").status_code == 422
    for malformed in ("a", "1234567", "12中文34", "ABCDE!", " A2345"):
        rejected = _submit(client, owner, malformed)
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": "输入格式不正确，请检查后重试"}
    with app.hope_pg.transaction() as conn:
        invite = conn.execute(
            "SELECT token_digest,attempts FROM code_activation_invites"
        ).fetchone()
        assert invite["attempts"] == 0 and invite["token_digest"] != pin
        assert not conn.execute("SELECT 1 FROM code_activation_applications").fetchone()
    second = _issue(client, code, ops, 2)
    assert second != pin
    assert _submit(client, owner, pin).status_code == 400
    assert _submit(client, owner, second.swapcase()).json() == {"state": "BOUND"}
    assert _submit(client, owner, second).json() == {"state": "BOUND"}
    with app.hope_pg.transaction() as conn:
        proofs = conn.execute("SELECT metadata_json FROM audit_events WHERE event_type='TERMS_ACCEPTED'").fetchall()
        assert len(proofs) == 1
        assert proofs[0]["metadata_json"]["version"] == "HOPE_VENDOR_V3_2026"
        assert proofs[0]["metadata_json"]["action"] == "bind"
    assert (
        client.post(
            stem + "/activation-code", headers=ops, json={"version": 4}
        ).status_code
        == 409
    )
    assert client.get(BIND).json()["state"] == "BOUND"
    assert client.get("/q/" + code).url.params["view"] == "vendor"
    assert not client.get("/api/hope/session").json()["has_promo_entitlement"]
    customer = client.get("/q/" + code, params={"mock_openid": "shop-customer"})
    assert customer.url.params["view"] == "checkout"
    assert client.get("/api/hope/checkout/quote").json()["promo_status"] == "VALID"
    buyer_headers = {"X-Hope-CSRF": client.get("/api/hope/session").json()["csrf"]}
    assert _submit(client, buyer_headers, second).status_code == 403
    with app.hope_pg.transaction() as conn:
        events = conn.execute("SELECT * FROM audit_events").fetchall()
        assert (
            len(
                [
                    r
                    for r in events
                    if r["event_type"] == "CODE_BOUND" and r["actor_type"] == "USER"
                ]
            )
            == 1
        )
        assert all(value not in str(events) for value in (pin, second))
        assert conn.execute(
            "SELECT distributor_openid,delivered_at FROM promo_codes WHERE code=%s",
            (code,),
        ).fetchone() == {
            "distributor_openid": "shopkeeper",
            "delivered_at": clock.now_utc(),
        }


def _place_order(client, session, quote, intent):
    return client.post(
        "/api/hope/orders",
        headers={"X-Hope-CSRF": session["csrf"]},
        json={
            "quote_day": quote["quote_day"],
            "seat_count": 2,
            "unlock_date": quote["unlock_date_default"],
            "checkout_intent": intent,
            "terms_version": quote["after_sales_terms_version"],
            "displayed_terms_version": AFTER_SALES_TERMS_VERSION,
            "return_entry_saved": True,
            "agreed_after_sales": True,
        },
    )


def test_scan_lands_on_the_authenticated_customers_existing_wishes(stall):
    client, app, clock, code, unbound = stall
    pin = _issue(client, code, _login_admin(client, app.hope_cfg))
    assert _submit(client, _scan(client, code, "seller"), pin).json()["state"] == "BOUND"

    def scan(who):
        page = client.get("/q/" + code, params={"mock_openid": who})
        assert page.status_code == 200
        return page.url.params["view"]

    assert scan("buyer") == "checkout"
    session = client.get("/api/hope/session").json()
    quote = client.get("/api/hope/checkout/quote").json()
    assert not quote["has_records"] and not quote["has_paid_order"]
    order = _place_order(client, session, quote, "scan-return-test").json()
    assert scan("buyer") == "home"
    pending = client.get("/api/hope/wishes/mine?purchase=all").json()["pending_orders"]
    assert [row["out_trade_no"] for row in pending] == [order["out_trade_no"]]
    for query in ("purchase=gift", "purchase=all&offset=40"):
        filtered = client.get("/api/hope/wishes/mine?" + query).json()
        assert filtered["has_pending_order"] and filtered["has_records"]
        assert not filtered["pending_orders"] and not filtered["items"]
    paid = client.post(
        "/api/hope/mock/pay-success/" + order["out_trade_no"], json={},
        headers={"X-Hope-CSRF": client.get("/api/hope/session").json()["csrf"]},
    ).json()
    assert paid["pay_status"] == "PAID"
    assert scan("buyer") == "home"
    assert client.get("/api/hope/checkout/quote").json()["has_paid_order"]
    gifts = client.get("/api/hope/wishes/mine?purchase=gift").json()
    assert gifts["has_records"] and not gifts["has_pending_order"] and not gifts["items"]
    assert client.get("/h5/renew").url.params["view"] == "checkout"
    assert client.get("/q/" + unbound).url.path == "/h5/bind"

    invite = invite_test_friend(app.hope_pg, app.hope_cfg, clock, session["user_id"], paid["experience_id"])
    client.get("/h5/c/" + invite["token"], params={"mock_openid": "friend"})
    claim_url = "/api/hope/invites/" + invite["token"] + "/claim"
    headers = {"X-Hope-CSRF": client.get("/api/hope/session").json()["csrf"]}
    assert client.post(claim_url, json={}, headers=headers).status_code == 409
    claim = client.post(claim_url, json={"terms_version": AFTER_SALES_TERMS_VERSION}, headers=headers)
    assert claim.status_code == 200
    assert scan("friend") == "home"
    quote = client.get("/api/hope/checkout/quote").json()
    assert quote["has_records"] and not quote["has_paid_order"]
    own = client.get("/api/hope/wishes/mine?purchase=own").json()
    assert own["has_records"] and not own["has_pending_order"] and not own["items"]
    assert scan("new-customer") == "checkout"
    empty = client.get("/api/hope/wishes/mine?purchase=gift").json()
    assert not empty["has_records"] and not empty["has_pending_order"]
    assert scan("seller") == "vendor"
    with app.hope_pg.transaction() as conn:
        assert conn.execute("SELECT out_trade_no,commission_fen FROM orders").fetchall() == [
            {"out_trade_no": order["out_trade_no"], "commission_fen": order["commission_fen"]}
        ]


def test_scan_history_timeout_keeps_a_retryable_archive_and_the_original_order(stall, monkeypatch):
    client, app, _, code, _ = stall
    pin = _issue(client, code, _login_admin(client, app.hope_cfg))
    assert _submit(client, _scan(client, code, "seller"), pin).json()["state"] == "BOUND"
    client.get("/q/" + code, params={"mock_openid": "buyer"})
    session = client.get("/api/hope/session").json()
    quote = client.get("/api/hope/checkout/quote").json()
    order = _place_order(client, session, quote, "scan-retry-original").json()

    execute = psycopg.Connection.execute
    def timeout_history(conn, query, *args, **kwargs):
        if "AS has_paid_order" in str(query):
            raise psycopg.errors.QueryCanceled("simulated history timeout")
        return execute(conn, query, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection, "execute", timeout_history)
        page = client.get("/q/" + code, params={"mock_openid": "buyer"})
        assert page.status_code == 200 and page.url.params["view"] == "home"
    resumed = client.get("/api/hope/session").json()
    assert resumed["user_id"] == session["user_id"] and resumed["has_promo_entitlement"]
    home = client.get("/api/hope/wishes/mine?purchase=all").json()
    assert [row["out_trade_no"] for row in home["pending_orders"]] == [order["out_trade_no"]]


@pytest.mark.parametrize("reopen", ["bound", "rescan", "vendor"])
def test_owner_home_and_order_are_organic_without_promotion(stall, reopen):
    client, app, _, code, _ = stall
    admin = _login_admin(client, app.hope_cfg)
    pin = _issue(client, code, admin)
    owner = _scan(client, code, "owner-home")
    assert _submit(client, owner, pin).json() == {"state": "BOUND"}
    if reopen != "bound":
        page = client.get("/q/" + code if reopen == "rescan" else "/vendor")
        assert page.url.params["view"] == "vendor"
    session = client.get("/api/hope/session").json()
    assert session["entry"] == "ORGANIC" and session["is_vendor"]
    assert not session["promo_error"] and not session["has_promo_entitlement"]
    quote = client.get("/api/hope/checkout/quote").json()
    assert quote["entry_source"] == "ORGANIC" and quote["promo_status"] == "NONE"
    order = _place_order(client, session, quote, "owner-home-checkout")
    assert order.status_code == 200
    with app.hope_pg.transaction() as conn:
        assert not conn.execute("SELECT 1 FROM promo_entitlements").fetchone()
        assert conn.execute(
            """SELECT entry_source,commission_fen,profit_sharing_enabled,distributor_id,
                      promo_entitlement_id FROM orders WHERE buyer_openid='owner-home'"""
        ).fetchall() == [
            {
                "entry_source": "ORGANIC",
                "commission_fen": 0,
                "profit_sharing_enabled": False,
                "distributor_id": None,
                "promo_entitlement_id": None,
            }
        ]


def test_only_the_active_owner_of_the_scanned_code_gets_organic_checkout(stall):
    from app.hope.orders import confirm_payment_from_wx_payload

    client, app, clock, code, other = stall
    admin = _login_admin(client, app.hope_cfg)
    pin = _issue(client, code, admin)
    owner = _scan(client, code, "owner")
    assert _submit(client, owner, pin).json()["state"] == "BOUND"
    for target in (other, "UNKNOWN_ABCDEF"):
        client.get("/q/" + target)
        assert (
            client.get("/api/hope/checkout/quote").json()["promo_status"] == "INVALID"
        )
    # An existing seller buying through another seller's QR still counts as a customer.
    headers = _scan(client, other, "another-owner")
    second_pin = _issue(client, other, admin)
    assert _submit(client, headers, second_pin).json()["state"] == "BOUND"
    client.get("/q/" + other, params={"mock_openid": "owner"})
    quote = client.get("/api/hope/checkout/quote").json()
    assert quote["entry_source"] == "DIRECT_SCAN" and quote["promo_status"] == "VALID"
    session = client.get("/api/hope/session").json()
    order = _place_order(client, session, quote, "another-stall")
    assert order.status_code == 200
    with app.hope_pg.transaction() as conn:
        assert conn.execute(
            """SELECT distributor_openid,commission_fen FROM orders
               WHERE buyer_openid='owner' AND entry_source='DIRECT_SCAN'"""
        ).fetchall() == [{"distributor_openid": "another-owner", "commission_fen": 300}]
    # Resolve this cashier first, so a duplicate-order check cannot hide
    # acceptance of a paused or revoked promotion by the original owner.
    cfg = app.hope_cfg
    closed = confirm_payment_from_wx_payload(app.hope_pg, cfg, clock, resource={
        "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid,
        "out_trade_no": order.json()["out_trade_no"], "trade_state": "CLOSED",
    })
    assert closed["pay_status"] == "CLOSED"
    for version, action in ((3, "pause"), (4, "revoke")):
        changed = client.post(
            f"/api/hope/admin/codes/{code}/{action}",
            headers=admin,
            json={"version": version, "reason": "现场停止推广"},
        )
        assert changed.status_code == 200
        client.get("/q/" + code)
        session = client.get("/api/hope/session").json()
        assert session["entry"] == "DIRECT_SCAN" and session["promo_error"]
        blocked = client.get("/api/hope/checkout/quote").json()
        assert blocked["promo_status"] == "INVALID"
        assert _place_order(client, session, blocked, "blocked-" + action).status_code == 400


def test_first_delivery_requires_a_new_code_and_keeps_the_printed_qr(stall):
    client, app, clock, code, _ = stall
    admin = _login_admin(client, app.hope_cfg)
    previous = _issue(client, code, admin)
    owner = _scan(client, code, "delivery-owner")
    receipt = client.post(
        f"/api/hope/admin/codes/{code}/deliver",
        headers=admin,
        json={
            "version": 2,
            "name": "测试摊主",
            "delivered_at": clock.now_utc().isoformat(),
        },
    )
    assert receipt.status_code == 200
    assert _submit(client, owner, previous).status_code == 400
    replacement = _issue(client, code, admin, receipt.json()["version"])
    assert _submit(client, owner, previous).status_code == 400
    assert _submit(client, owner, replacement).json() == {"state": "BOUND"}
    assert client.get("/q/" + code).url.params["view"] == "vendor"


def test_expiry_during_self_binding_preserves_user_audit(stall, monkeypatch):
    client, app, clock, _, _ = stall
    code = create_promo_batch(
        app.hope_pg,
        app.hope_cfg,
        clock,
        batch_name="旧码",
        prefix="OLD",
        count=1,
        expires_in_days=1,
    )[0]["code"]
    clock.advance(seconds=86399)
    pin = _issue(client, code, _login_admin(client, app.hope_cfg))
    owner = _scan(client, code, "old-code-owner")
    actor = str(client.get("/api/hope/session").json()["user_id"])
    register = app.hope_pay_gw.add_profitsharing_receiver

    def late_receipt(**kwargs):
        clock.advance(seconds=2)
        return register(**kwargs)

    monkeypatch.setattr(app.hope_pay_gw, "add_profitsharing_receiver", late_receipt)
    assert _submit(client, owner, pin).json() == {"state": "VERIFIED_EXPIRED"}
    assert client.get("/api/hope/checkout/quote").json()["promo_status"] == "INVALID"
    with app.hope_pg.transaction() as conn:
        events = conn.execute(
            """SELECT event_type,actor_type,actor_id FROM audit_events
               WHERE resource_id=%s AND event_type IN
               ('CODE_RECEIVER_REGISTRATION_STARTED','CODE_EXPIRED_ORIGINAL_RECEIVER_CONFIRMED')
               ORDER BY id""",
            (code,),
        ).fetchall()
        assert [(e["event_type"], e["actor_type"], e["actor_id"]) for e in events] == [
            ("CODE_RECEIVER_REGISTRATION_STARTED", "USER", actor),
            ("CODE_EXPIRED_ORIGINAL_RECEIVER_CONFIRMED", "USER", actor),
        ]
        row = conn.execute(
            "SELECT status,distributor_id FROM promo_codes WHERE code=%s", (code,)
        ).fetchone()
        assert row == {"status": "UNBOUND", "distributor_id": None}


def test_expiry_attempt_limit_pause_and_revocation(stall):
    client, app, clock, code, _ = stall
    ops = _login_admin(client, app.hope_cfg)
    owner = _scan(client, code, "shop")
    stem = "/api/hope/admin/codes/" + code
    expired = _issue(client, code, ops)
    clock.advance(seconds=900)
    assert _submit(client, owner, expired).status_code == 400
    limited = _issue(client, code, ops, 2)
    for i in range(5):
        response = _submit(client, owner, "000000")
        assert response.status_code == 400
        assert ("上限" in response.text) == (i == 4)
    assert _submit(client, owner, limited).status_code == 400
    fresh = _issue(client, code, ops, 3)
    for action, version in (("pause", 4), ("resume", 5), ("revoke", 6)):
        assert (
            client.post(
                stem + "/" + action,
                headers=ops,
                json={"version": version, "reason": "现场测试"},
            ).status_code
            == 200
        )
        assert _submit(client, owner, fresh).status_code == (
            400 if action == "resume" else 409
        )
    assert client.get("/q/" + code).url.path != "/h5/bind"
    assert "已失效" in client.get("/api/hope/session").json()["promo_error"]
    with app.hope_pg.transaction() as conn:
        assert not conn.execute("SELECT 1 FROM code_activation_applications").fetchone()
        assert not conn.execute("SELECT 1 FROM promo_entitlements").fetchone()


def test_provider_uncertainty_keeps_same_applicant_until_reconciliation(
    stall, monkeypatch
):
    client, app, _, code, _ = stall
    ops = _login_admin(client, app.hope_cfg)
    owner = _scan(client, code, "intended-owner")
    pin = _issue(client, code, ops)
    gateway = app.hope_pay_gw
    actual = gateway.add_profitsharing_receiver
    delivered = []

    def uncertain(**kwargs):
        delivered.append(kwargs["openid"])
        return PayResult(
            200,
            "",
            {
                "type": "PERSONAL_OPENID",
                "account": "another",
                "relation_type": "DISTRIBUTOR",
            },
        )

    monkeypatch.setattr(gateway, "add_profitsharing_receiver", uncertain)
    assert _submit(client, owner, pin).json() == {"state": "UNKNOWN"}
    assert _submit(client, owner, pin).json() == {"state": "REVIEW"}
    assert client.get(BIND).json()["state"] == "REVIEW"
    stem = "/api/hope/admin/codes/" + code
    assert (
        client.post(
            stem + "/activation-code", headers=ops, json={"version": 2}
        ).status_code
        == 409
    )
    record = next(
        r
        for r in client.get("/api/hope/admin/codes", headers=ops).json()["items"]
        if r["code"] == code
    )
    assert not record["available"] and record["original_registration_id"]
    client.get("/q/" + code, params={"mock_openid": "second-owner"})
    other = {"X-Hope-CSRF": client.get("/api/hope/session").json()["csrf"]}
    assert _submit(client, other, pin).status_code == 409
    assert delivered == ["intended-owner"]
    monkeypatch.setattr(gateway, "add_profitsharing_receiver", actual)
    receipt = client.post(
        stem + "/recheck-registration",
        headers=ops,
        json={
            "version": 2,
            "original_registration_id": record["original_registration_id"],
            "evidence": "local-confirmation",
        },
    )
    assert receipt.json()["state"] == "BOUND"
    assert (
        client.get("/q/" + code, params={"mock_openid": "intended-owner"}).url.params[
            "view"
        ]
        == "vendor"
    )


def test_concurrent_binding_keeps_the_first_applicant_and_sends_one_registration(
    stall, monkeypatch
):
    client, app, clock, code, other = stall
    ops = _login_admin(client, app.hope_cfg)
    first = _issue(client, code, ops)
    second = _issue(client, other, ops)
    with app.hope_pg.transaction() as conn:
        a, b = (
            resolve_or_create_user(
                conn, app.hope_cfg, openid=name, now=clock.now_utc()
            )["id"]
            for name in ("owner-a", "owner-b")
        )
    started, finish = Event(), Event()
    gateway = app.hope_pay_gw
    original = gateway.add_profitsharing_receiver
    requests = []

    def slow(**kwargs):
        requests.append(kwargs["openid"])
        started.set()
        assert finish.wait(10)
        return original(**kwargs)

    def bind(who, target, pin):
        return codes_ops.bind_stall(
            app.hope_pg,
            clock,
            gateway,
            code=target,
            user_id=who,
            activation_code=pin,
            secret=app.hope_cfg.app_secret,
        )

    monkeypatch.setattr(gateway, "add_profitsharing_receiver", slow)
    with ThreadPoolExecutor(max_workers=1) as thread:
        task = thread.submit(bind, a, code, first)
        try:
            assert started.wait(5)
            assert bind(a, code, first)["state"] == "REGISTERING"
            for who, target, pin in ((b, code, first), (a, other, second)):
                with pytest.raises(HTTPException) as conflict:
                    bind(who, target, pin)
                assert conflict.value.status_code == 409
        finally:
            finish.set()
        assert task.result()["state"] == "BOUND"
    assert requests == ["owner-a"]
    with pytest.raises(HTTPException) as conflict:
        bind(a, other, second)
    assert conflict.value.status_code == 409
