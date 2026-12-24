"""Local PostgreSQL only. All payment and AI calls use the test providers."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from fastapi import HTTPException

from app.hope.auth import resolve_or_create_user
from app.hope.clock import anniversary
from app.hope.orders import (
    buyer_checkout_view, confirm_payment_from_wx_payload, create_order,
    prepare_existing_order, recover_checkout_intent,
)
from app.wechat_pay import PayResult, WeChatPayError
from pg_test_helper import guide_test_wish, seal_test_buyer
from test_hope_final_checkout import fixture
from test_hope_review_regressions import _wx_paid


def purchase(fixture, limit, intent="orig", seats=2, buyer=None):
    pg, gw, cfg, clock, first, _ = fixture
    buyer = buyer or first
    return create_order(
        pg, gw, replace(cfg, ai_day_attempt_budget=limit), clock,
        buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        seat_count=seats, unlock_date_str=anniversary(clock.now_utc()).isoformat(),
        checkout_intent=intent, agreed_after_sales=True, entry_source="ORGANIC",
    )


def denied(fixture, *args, **kwargs):
    with pytest.raises(HTTPException, match="许愿服务暂时满额") as exc:
        purchase(fixture, *args, **kwargs)
    assert exc.value.status_code == 503


def test_budget_boundaries_and_expiry(fixture, monkeypatch):
    pg, gw, _, clock, _, _ = fixture
    with monkeypatch.context() as patch:
        patch.setattr(gw, "create_miniprogram_payment", lambda **kw: pytest.fail("prepay"))
        for limit in (0, 12, 23):
            denied(fixture, limit)
        denied(fixture, 71, seats=6)
    with pg.transaction() as conn:
        assert not conn.execute("SELECT id FROM orders").fetchall()
        assert not conn.execute("SELECT attempts FROM ai_daily_budgets").fetchall()
    order = purchase(fixture, 72, seats=6)
    assert order["pay_params"]
    denied(fixture, 95, "second")
    clock.advance(minutes=15)
    denied(fixture, 24, "second")
    cfg = fixture[2]
    confirm_payment_from_wx_payload(pg, cfg, clock, resource={
        "trade_state": "CLOSED", "out_trade_no": order["out_trade_no"],
        "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid,
    })
    assert purchase(fixture, 24, "second")["pay_params"]


def test_payment_before_expiry_with_delayed_notification(fixture):
    pg, _, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 24)
    clock.advance(minutes=14, seconds=59)
    paid = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    clock.advance(minutes=2)
    denied(fixture, 24, "second")
    result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
    assert result["pay_status"] == "PAID" and result["experience_id"]
    denied(fixture, 47, "second")
    assert purchase(fixture, 48, "second")["pay_params"]


def test_independent_buyers_compete_for_one_order(fixture):
    pg, _, cfg, clock, buyer, _ = fixture
    with pg.transaction() as conn:
        other = resolve_or_create_user(conn, cfg, openid="mock_other", now=clock.now_utc())
    barrier = Barrier(2)

    def compete(user):
        barrier.wait(timeout=5)
        try:
            return bool(purchase(fixture, 24, buyer=user)["pay_params"])
        except HTTPException as exc:
            assert exc.status_code == 503 and "满额" in exc.detail
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(compete, (buyer, other))) == [False, True]
    with pg.transaction() as conn:
        assert len(conn.execute("SELECT id FROM orders").fetchall()) == 1


def test_exhaustion_blocks_cached_payment_but_not_callback(fixture):
    pg, gw, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 24)
    cfg = replace(cfg, ai_day_attempt_budget=24)
    owner = dict(out_trade_no=order["out_trade_no"], buyer_user_id=buyer["id"],
                 buyer_openid=buyer["openid"])
    with pg.transaction() as conn:
        conn.execute("INSERT INTO ai_daily_budgets VALUES (%s,24)", (clock.today_bj(),))
    denied(fixture, 24, "second")
    for view in (purchase(fixture, 24), buyer_checkout_view(pg, gw, cfg, clock, **owner),
                 prepare_existing_order(pg, gw, cfg, clock, **owner),
                 recover_checkout_intent(pg, cfg, buyer_user_id=buyer["id"], checkout_intent="orig")["order"]):
        assert view["prepay_stage"] == "AI_CAPACITY" and not view["pay_params"]
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj()))
    assert purchase(fixture, 0)["pay_status"] == "PAID"
    with pg.transaction() as conn:
        assert len(conn.execute("SELECT id FROM seats").fetchall()) == 2


@pytest.mark.parametrize("expired", [False, True])
def test_failed_prepay_waits_for_capacity_then_reuses_order(fixture, monkeypatch, expired):
    pg, gw, cfg, clock, buyer, _ = fixture
    with monkeypatch.context() as patch:
        def fail(**kw):
            raise WeChatPayError("unavailable", status_code=503, raw_body="", retryable=True)

        patch.setattr(gw, "create_miniprogram_payment", fail)
        with pytest.raises(HTTPException) as exc:
            purchase(fixture, 24)
        assert exc.value.status_code == 502
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"}))
    with monkeypatch.context() as patch:
        patch.setattr(gw, "create_miniprogram_payment", lambda **kw: pytest.fail("prepay"))
        blocked = purchase(fixture, 23)
        assert blocked["prepay_stage"] == "AI_CAPACITY"
        assert not prepare_existing_order(
            pg, gw, replace(cfg, ai_day_attempt_budget=23), clock, out_trade_no=blocked["out_trade_no"],
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        )["pay_params"]
    if expired:
        clock.advance(minutes=15)
        assert purchase(fixture, 24, "next")["pay_params"]
        return
    resumed = purchase(fixture, 24)
    assert resumed["pay_params"] and resumed["order_id"] == blocked["order_id"]


@pytest.mark.parametrize("sealed", [False, True])
def test_midnight_keeps_unclaimed_friend_and_remaining_buyer_attempts(fixture, sealed):
    pg, _, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 24)
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj()))
    with pg.transaction() as conn:
        seat = conn.execute("SELECT id,experience_id FROM seats WHERE role='BUYER'").fetchone()
    if sealed:
        seal_test_buyer(pg, cfg, clock, buyer["id"], seat["experience_id"])
    else:
        guide_test_wish(pg, cfg, clock, buyer["id"], seat["id"])
    needed = 24 + 12 + (0 if sealed else 11)
    denied(fixture, needed, "second")
    clock.advance(hours=3)
    denied(fixture, needed - 1, "second")
    assert purchase(fixture, needed, "second")["pay_params"]
    clock.advance(hours=69)
    # First order's writing window ended. Second order still awaits channel closure.
    denied(fixture, 47, "third")
    assert purchase(fixture, 48, "third")["pay_params"]


def test_worker_reconciliation_and_notifications_do_not_read_capacity(fixture, monkeypatch):
    from app.hope.orders import sync_order_with_wechat

    pg, gw, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 24)
    monkeypatch.setattr("app.hope.orders._has_wish_capacity",
                        lambda *args: pytest.fail("non-cashier path requested AI capacity"))
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"}))
    result = sync_order_with_wechat(pg, gw, cfg, clock, out_trade_no=order["out_trade_no"], pool_name="worker")
    assert result["pay_status"] == "UNPAID" and not result["pay_params"]
    paid = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["pay_status"] == "PAID"
    assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["idempotent"]
