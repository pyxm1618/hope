"""Local-only regression for the shared printed QR and private six-character activation."""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

import pytest

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.hope import codes_ops
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from app.wechat_pay import PayResult
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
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
        BIND, headers=headers, json={"activation_code": pin, "agreed": agreed}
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
