"""First purchase and gift-only payment contracts, local PostgreSQL and simulated payments."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Barrier

from fastapi import HTTPException
import psycopg
import pytest

from app.hope.ai_capacity import commitments
from app.hope.auth import issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock, anniversary
from app.hope.config import ATTEMPTS_PER_PERSON
from app.hope.experiences import confirm_claim_invite
from app.hope.orders import (
    confirm_payment_from_wx_payload, create_order, get_checkout_quote,
    has_paid_order, recover_checkout_intent,
)
from app.hope.pg import MIGRATIONS_DIR, PgDatabase
from app.wechat_pay import WeChatPayGateway
from tests.pg_test_helper import invite_test_friend, isolated_test_schema, make_test_hope_settings
from tests.test_hope_desk import _settle
from tests.test_hope_final_checkout import fixture as fixture
from tests.test_hope_m2_commerce import _seed_bound_vendor, _wx_paid_payload
from tests.test_hope_refund_access import approve


def checkout(f, key, seats, *, gift_only=False, source="ORGANIC", token=""):
    pg, gw, cfg, clock, buyer, _ = f
    return create_order(
        pg, gw, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        gift_only=gift_only, seat_count=seats, unlock_date_str=anniversary(clock.now_utc()).isoformat(),
        checkout_intent=key, entry_source=source, promo_entitlement_token=token,
        agreed_after_sales=True, return_entry_saved=True,
    )


def pay(f, order):
    pg, _, cfg, clock, buyer, _ = f
    payment = _wx_paid_payload(order, cfg, buyer["openid"], clock.now_bj())
    return confirm_payment_from_wx_payload(pg, cfg, clock, resource=payment)


def quote(f, buyer=None, source="ORGANIC", token=""):
    pg, _, cfg, clock, owner, _ = f
    who = buyer or owner
    return get_checkout_quote(pg, cfg, clock, buyer_user_id=who["id"], buyer_openid=who["openid"],
                              entry_source=source, promo_entitlement_token=token)


@pytest.mark.parametrize("gift_only", [False, True])
def test_one_pending_order_even_for_competing_intents(fixture, gift_only):
    pg, _, cfg, _, buyer, _ = fixture
    if gift_only:
        pay(fixture, checkout(fixture, "initial", 2))
    barrier = Barrier(2)

    def race(key):
        barrier.wait(timeout=10)
        try:
            return checkout(fixture, key, 2, gift_only=gift_only)
        except HTTPException as exc:
            assert exc.status_code == 409 and "原单" in exc.detail
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(race, ["intent-1", "intent-2"]))
    winner, = [r for r in results if r]
    with pg.transaction() as c:
        row, = c.execute("SELECT checkout_intent,gift_only FROM orders WHERE pay_status='UNPAID'").fetchall()
        assert row["gift_only"] is gift_only
    key = row["checkout_intent"]
    replay = checkout(fixture, key, 2, gift_only=gift_only)
    recovered = recover_checkout_intent(pg, cfg, buyer_user_id=buyer["id"], checkout_intent=key)["order"]
    assert replay["out_trade_no"] == recovered["out_trade_no"] == winner["out_trade_no"]
    assert recovered["gift_only"] is gift_only
    with pytest.raises(HTTPException) as conflict:
        checkout(fixture, key, 2, gift_only=not gift_only)
    assert conflict.value.headers["X-Hope-Error"] == "CHECKOUT_QUOTE_CHANGED"
    pay(fixture, winner)
    assert checkout(fixture, key, 2, gift_only=gift_only)["pay_status"] == "PAID"
    assert checkout(fixture, "immediate-extra", 1, gift_only=True)["amount_fen"] == 500
    with pg.transaction() as c:
        assert c.execute("SELECT count(*) AS n FROM seats WHERE role='BUYER'").fetchone()["n"] == 1


def test_500_gifts_both_price_ranges_independent_dates_and_only_first_split(fixture):
    pg, gw, cfg, clock, buyer, _ = fixture
    limit = 1001 * ATTEMPTS_PER_PERSON
    cfg = replace(cfg, ai_day_attempt_budget=limit)
    f = pg, gw, cfg, clock, buyer, None
    code = "SYNTHETIC_GIFT_ONLY"
    _seed_bound_vendor(pg, gw, cfg, clock, "gift-shop", code)

    def scan():
        with pg.transaction() as c:
            token, error, _ = issue_promo_entitlement_for_scan(
                c, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code=code, now=clock.now_utc())
            assert not error and token
            return token

    initial = scan()
    q = quote(f, source="DIRECT_SCAN", token=initial)
    assert not q["gift_only"] and q["entry_source"] == "DIRECT_SCAN"
    assert [(t["giftable_count"], t["seat_count"], t["amount_fen"]) for t in q["tiers"]] == [
        (g, g + 1, 500 * (g + 1)) for g in range(1, 501)]
    with pytest.raises(HTTPException) as stale:
        checkout(f, "not-eligible", 1, gift_only=True)
    assert stale.value.headers["X-Hope-Error"] == "CHECKOUT_QUOTE_CHANGED"
    first = checkout(f, "first", 501, source="DIRECT_SCAN", token=initial)
    assert not first["gift_only"] and first["amount_fen"] == 250500 and first["commission_fen"] == 300
    original = pay(f, first)
    assert not original["gift_only"]
    with pytest.raises(HTTPException) as stale:
        checkout(f, "stale", 501)
    assert stale.value.headers["X-Hope-Error"] == "CHECKOUT_QUOTE_CHANGED"

    clock.advance(days=1)
    extra = scan()
    for token in (initial, extra, "not-a-promo"):
        q = quote(f, source="DIRECT_SCAN", token=token)
        assert q["gift_only"] and q["entry_source"] == "RENEWAL" and q["promo_status"] == "NONE"
        assert [(t["giftable_count"], t["seat_count"], t["amount_fen"]) for t in q["tiers"]] == [
            (g, g, g * 500) for g in range(1, 501)]
    with pytest.raises(HTTPException):
        checkout(f, "too-many", 501, gift_only=True)
    gifts = checkout(f, "gifts", 500, gift_only=True, source="DIRECT_SCAN", token=extra)
    assert gifts["gift_only"] and gifts["entry_source"] == "RENEWAL" and gifts["amount_fen"] == 250000
    assert gifts["commission_fen"] == 0 and not gifts["profit_sharing_enabled"]
    assert checkout(f, "gifts", 500, gift_only=True)["out_trade_no"] == gifts["out_trade_no"]
    result = pay(f, gifts)
    assert result["gift_only"] and pay(f, gifts)["idempotent"]
    assert result["unlock_date"] == "2027-12-25" and original["unlock_date"] == "2027-12-24"
    assert result["write_deadline_at"] == (clock.now_utc() + timedelta(days=30)).isoformat()
    with pg.transaction() as c:
        assert commitments(c, clock.now_utc())["protected"] == limit
        assert c.execute("SELECT amount_fen FROM profit_sharing_intents").fetchall() == [{"amount_fen":300}]
        assert c.execute("SELECT status FROM promo_entitlements WHERE token=%s", (extra,)).fetchone()["status"] == "ACTIVE"
        assert c.execute("""SELECT experience_id, count(*) AS n, min(seat_index) AS low, max(seat_index) AS high
                            FROM seats WHERE role='COMPANION' GROUP BY experience_id ORDER BY experience_id""").fetchall() == [
            {"experience_id": original["experience_id"], "n": 500, "low": 2, "high": 501},
            {"experience_id": result["experience_id"], "n": 500, "low": 1, "high": 500},
        ]
    with pytest.raises(HTTPException, match="满额"):
        checkout(f, "over-budget", 1, gift_only=True)
    with pytest.raises(psycopg.errors.RaiseException, match="role"):
        with pg.transaction() as c:
            c.execute("""UPDATE seats SET role='BUYER',mode='SELF_WRITE',status='CLAIMED',holder_user_id=%s
                       WHERE experience_id=%s AND seat_index=1""", (buyer["id"], result["experience_id"]))


def test_claiming_does_not_count_as_purchase_and_gift_refund_stays_separate(fixture):
    pg, _, cfg, clock, buyer, _ = fixture
    first = checkout(fixture, "first", 2)
    eid = pay(fixture, first)["experience_id"]
    with pg.transaction() as c:
        friend = resolve_or_create_user(c, cfg, openid="gift-friend", now=clock.now_utc())
    card = invite_test_friend(pg, cfg, clock, buyer["id"], eid)
    confirm_claim_invite(pg, cfg.build_cipher(), clock, token=card["token"], claimer_user_id=friend["id"])
    assert not quote(fixture, friend)["gift_only"]
    extra = checkout(fixture, "second", 1, gift_only=True)
    other = pay(fixture, extra)["experience_id"]
    approve(fixture, extra["out_trade_no"], 500)
    _settle(fixture)
    with pg.transaction() as c:
        assert c.execute("SELECT status FROM seats WHERE experience_id=%s", (other,)).fetchall() == [{"status":"EXPIRED"}]
        assert c.execute("SELECT status FROM seats WHERE experience_id=%s", (eid,)).fetchall() == [{"status":"CLAIMED"}] * 2
    approve(fixture, first["out_trade_no"], 1000)
    _settle(fixture)
    assert quote(fixture)["gift_only"]
    assert checkout(fixture, "third", 1, gift_only=True)["amount_fen"] == 500


def test_0054_pending_v5_order_stays_full_on_upgrade(tmp_path):
    for migration in MIGRATIONS_DIR.glob("*.sql"):
        if migration.name < "0055_":
            (tmp_path / migration.name).symlink_to(migration)
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ))
        pg = PgDatabase(cfg, clock=clock, migrations_dir=tmp_path)
        try:
            now = clock.now_utc()
            with pg.transaction() as c:
                buyer = resolve_or_create_user(c, cfg, openid="legacy-buyer", now=now)
                c.execute("""INSERT INTO orders (out_trade_no,buyer_user_id,buyer_openid,checkout_intent,
                    entry_source,after_sales_terms_version,after_sales_agreed_at,seat_count,amount_fen,
                    payment_appid,payment_mchid,unlock_date,quote_valid_until,order_expires_at,created_at,updated_at)
                    VALUES ('OLD_BUY',%s,%s,'old-intent','ORGANIC','HOPE_AFTERSALES_V5_2026',%s,
                        2,1000,%s,%s,'2027-12-24',%s,%s,%s,%s)""",
                          (buyer["id"], buyer["openid"], now, cfg.wx_appid, cfg.wxpay_mchid, now + timedelta(hours=3),
                           now + timedelta(minutes=15), now, now))
            assert pg.migrate() == ["0055_gift_only_orders.sql"]
            assert pg.migrate() == []
            f = pg, WeChatPayGateway(cfg.base), cfg, clock, buyer, None
            old = recover_checkout_intent(pg, cfg, buyer_user_id=buyer["id"], checkout_intent="old-intent")["order"]
            assert old["purchase_edition"] == "purchase-v5" and not old["gift_only"]
            assert old["claim_write_days"] == 7 and old["amount_fen"] == 1000
            with pytest.raises(HTTPException, match="原单"):
                checkout(f, "duplicate", 2)
            pay(f, old)
            with pg.transaction() as c:
                assert has_paid_order(c, buyer["id"])
                assert c.execute("SELECT role FROM seats ORDER BY seat_index").fetchall() == [
                    {"role":"BUYER"}, {"role":"COMPANION"}]
            assert quote(f)["gift_only"]
        finally:
            pg.close()
