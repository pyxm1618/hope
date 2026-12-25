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
        for limit in (0, 22, 43):
            denied(fixture, limit)
        denied(fixture, 131, seats=6)
    with pg.transaction() as conn:
        assert not conn.execute("SELECT id FROM orders").fetchall()
        assert not conn.execute("SELECT attempts FROM ai_daily_budgets").fetchall()
    order = purchase(fixture, 132, seats=6)
    assert order["pay_params"]
    denied(fixture, 175, "second")
    clock.advance(minutes=15)
    denied(fixture, 44, "second")
    cfg = fixture[2]
    confirm_payment_from_wx_payload(pg, cfg, clock, resource={
        "trade_state": "CLOSED", "out_trade_no": order["out_trade_no"],
        "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid,
    })
    assert purchase(fixture, 44, "second")["pay_params"]


def test_payment_before_expiry_with_delayed_notification(fixture):
    pg, _, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 44)
    clock.advance(minutes=14, seconds=59)
    paid = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    clock.advance(minutes=2)
    denied(fixture, 44, "second")
    result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
    assert result["pay_status"] == "PAID" and result["experience_id"]
    denied(fixture, 87, "second")
    assert purchase(fixture, 88, "second")["pay_params"]


def test_independent_buyers_compete_for_one_order(fixture):
    pg, _, cfg, clock, buyer, _ = fixture
    with pg.transaction() as conn:
        other = resolve_or_create_user(conn, cfg, openid="mock_other", now=clock.now_utc())
    barrier = Barrier(2)

    def compete(user):
        barrier.wait(timeout=5)
        try:
            return bool(purchase(fixture, 44, buyer=user)["pay_params"])
        except HTTPException as exc:
            assert exc.status_code == 503 and "满额" in exc.detail
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(compete, (buyer, other))) == [False, True]
    with pg.transaction() as conn:
        assert len(conn.execute("SELECT id FROM orders").fetchall()) == 1


def test_exhaustion_blocks_cached_payment_but_not_callback(fixture):
    pg, gw, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 44)
    cfg = replace(cfg, ai_day_attempt_budget=44)
    owner = dict(out_trade_no=order["out_trade_no"], buyer_user_id=buyer["id"],
                 buyer_openid=buyer["openid"])
    with pg.transaction() as conn:
        conn.execute("INSERT INTO ai_daily_budgets VALUES (%s,44)", (clock.today_bj(),))
    denied(fixture, 44, "second")
    for view in (purchase(fixture, 44), buyer_checkout_view(pg, gw, cfg, clock, **owner),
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
            purchase(fixture, 44)
        assert exc.value.status_code == 502
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"}))
    with monkeypatch.context() as patch:
        patch.setattr(gw, "create_miniprogram_payment", lambda **kw: pytest.fail("prepay"))
        blocked = purchase(fixture, 43)
        assert blocked["prepay_stage"] == "AI_CAPACITY"
        assert not prepare_existing_order(
            pg, gw, replace(cfg, ai_day_attempt_budget=43), clock, out_trade_no=blocked["out_trade_no"],
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        )["pay_params"]
    if expired:
        clock.advance(minutes=15)
        assert purchase(fixture, 44, "next")["pay_params"]
        return
    resumed = purchase(fixture, 44)
    assert resumed["pay_params"] and resumed["order_id"] == blocked["order_id"]


@pytest.mark.parametrize("sealed", [False, True])
def test_midnight_keeps_unclaimed_friend_and_remaining_buyer_attempts(fixture, sealed):
    pg, _, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 44)
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj()))
    with pg.transaction() as conn:
        seat = conn.execute("SELECT id,experience_id FROM seats WHERE role='BUYER'").fetchone()
    if sealed:
        seal_test_buyer(pg, cfg, clock, buyer["id"], seat["experience_id"])
    else:
        guide_test_wish(pg, cfg, clock, buyer["id"], seat["id"])
    needed = 44 + 22 + (0 if sealed else 21)
    denied(fixture, needed, "second")
    clock.advance(hours=3)
    denied(fixture, needed - 1, "second")
    assert purchase(fixture, needed, "second")["pay_params"]
    clock.advance(hours=69)
    # First order's writing window ended. Second order still awaits channel closure.
    denied(fixture, 87, "third")
    assert purchase(fixture, 88, "third")["pay_params"]


def test_worker_reconciliation_and_notifications_do_not_read_capacity(fixture, monkeypatch):
    from app.hope.orders import sync_order_with_wechat

    pg, gw, cfg, clock, buyer, _ = fixture
    order = purchase(fixture, 44)
    monkeypatch.setattr("app.hope.orders._has_wish_capacity",
                        lambda *args: pytest.fail("non-cashier path requested AI capacity"))
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"}))
    result = sync_order_with_wechat(pg, gw, cfg, clock, out_trade_no=order["out_trade_no"], pool_name="worker")
    assert result["pay_status"] == "UNPAID" and not result["pay_params"]
    paid = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["pay_status"] == "PAID"
    assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["idempotent"]


def test_admin_capacity_immediately_controls_existing_instances_and_honors_commitments(fixture):
    from app.hope.ai_capacity import CapacityChange, capacity_report
    from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
    from app.hope.experiences import get_or_init_draft

    pg, _, cfg, clock, buyer, _ = fixture
    disabled = replace(cfg, ai_day_attempt_budget=0)
    service = AIGuideService(pg, cfg.build_cipher(), disabled, clock, provider=MockAIGuideProvider())

    def save(people, revision):
        req = CapacityChange(people=people, revision=revision, day=clock.today_bj())
        return capacity_report(pg, disabled, clock, req, "admin")

    denied(fixture, 0)
    with ThreadPoolExecutor(2) as pool:
        saves = [pool.submit(save, 2, 0) for _ in range(2)]
    assert sorted(200 if not save.exception() else save.exception().status_code for save in saves) == [200, 409]
    order = purchase(fixture, 0)
    denied(fixture, 10000, "second")
    current = capacity_report(pg, cfg, clock)
    assert current["protected"] == 44 and current["available"] == 0
    revision = current["revision"]
    with pytest.raises(HTTPException, match="至少填写 2 人"):
        save(1, revision)
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj()))
    with pg.transaction() as conn:
        seat = conn.execute("SELECT id FROM seats WHERE role='BUYER'").fetchone()["id"]
    who = dict(user_id=buyer["id"], seat_id=seat)
    assert get_or_init_draft(pg, cfg.build_cipher(), clock, **who, guide_day_budget=0)["guide_runtime_available"]
    assert service.submit_turn(**who, request_id="first", user_input="每周散步")["type"] == "ask"
    with pytest.raises(HTTPException, match="至少填写 2 人"):
        save(0, revision)
    report = save(1000, revision)
    assert report["available_seats"] == 998
    assert (report["day_limit"], report["used"], report["protected"], report["available"]) == (22000, 1, 43, 21956)
    with pg.transaction() as conn:
        assert conn.execute("SELECT previous_limit,day_limit FROM ai_capacity_changes ORDER BY revision").fetchall() == [
            {"previous_limit": 0, "day_limit": 44}, {"previous_limit": 44, "day_limit": 22000}]
    report = save(2, report["revision"])
    assert report["used"] == 1 and report["available"] == 0
    clock.advance(hours=24)
    tomorrow = capacity_report(pg, disabled, clock)
    assert tomorrow["available_seats"] == 0
    assert tomorrow["used"] == 0 and tomorrow["protected"] == 43 and tomorrow["day_limit"] == 44


@pytest.mark.parametrize("claim", [True, False], ids=["read-only-claim", "reusable-vacancy"])
def test_scoped_deletion_releases_only_a_permanently_unusable_pair(fixture, claim):
    from app.hope import experiences as ex
    from app.hope.ai_capacity import capacity_report
    from app.hope.privacy_cases import scoped_delete

    pg, gw, settings, clock, buyer, _ = fixture
    cfg = replace(settings, ai_day_attempt_budget=66)
    cipher = cfg.build_cipher()
    order = purchase(fixture, 66)
    exp = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj()),
    )["experience_id"]
    seal_test_buyer(pg, cfg, clock, buyer["id"], exp)  # One actual AI call today.
    with pg.transaction() as conn:
        guest, other = [resolve_or_create_user(conn, cfg, openid=k, now=clock.now_utc())
                        for k in ("capacity-guest", "capacity-competitor")]
    seat = ex.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"][0]
    sid = seat["seat_id"]
    invite = ex.create_self_write_invite(
        pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=sid,
        expected_seat_version=seat["seat_version"], sender_display_name="甲", recipient_label="乙",
        attached_note_body="一起看花", confirmed_explicitly=True,
    )
    if claim:
        ex.confirm_claim_invite(pg, cipher, clock, token=invite["token"],
                                claimer_user_id=guest["id"], claimer_display_name="乙")

    def balance():
        row = capacity_report(pg, cfg, clock)
        return row["used"], row["protected"], row["available"]

    assert balance() == (1, 22, 43)
    denied(fixture, 66, "before-approval", buyer=other)
    req = ex.delete_own_private_content(pg, clock, user_id=buyer["id"],
                                        impact_acknowledged=True, experience_id=exp)
    assert balance() == (1, 22, 43)  # A pending deletion is not a tombstone.
    with pg.transaction() as conn:
        assert scoped_delete(conn, uid=buyer["id"], eid=exp, request_no=req["request_no"],
                             now=clock.now_utc(), actor="test-admin")["status"] == "COMPLETED"
    if not claim:
        assert balance() == (1, 22, 43)  # Revoked unopened invitation: vacant seat may be reused.
        denied(fixture, 66, "still-reserved", buyer=other)
        return
    with pytest.raises(HTTPException) as exc:
        guide_test_wish(pg, cfg, clock, guest["id"], sid)
    assert exc.value.status_code == 409 and exc.value.headers["X-Hope-Error"] == "PAIR_UNAVAILABLE"
    assert balance() == (1, 0, 65)

    # Exactly one two-seat order fits, even when two new buyers arrive together.
    start = Barrier(2)
    def buy(user):
        start.wait(timeout=5)
        try:
            return bool(purchase(fixture, 66, "after-erasure", buyer=user)["pay_params"])
        except HTTPException as error:
            assert error.status_code == 503 and "满额" in error.detail
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(buy, (guest, other))) == [False, True]
    assert balance() == (1, 44, 21)
