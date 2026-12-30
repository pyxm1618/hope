"""Offline business-state tests. All orders and merchant replies are synthetic."""
from datetime import datetime, timedelta

import pytest

from app.hope.admin import get_daily_reconciliation, get_vendor_dashboard
from app.hope.auth import issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.jobs import claim_due_jobs
from app.hope.orders import confirm_payment_from_wx_payload, expire_and_close_order_job
from app.hope.orders import create_order
from app.hope.reporting import ReportQuery, read_report
from app.hope.profit_sharing import (
    execute_residual_unfreeze_job,
    handle_refund_notify_resource,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from app.wechat_pay import PayResult
from tests.test_hope_m2_commerce import _env, _seed_bound_vendor, _wx_paid_payload

START = datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)


def _checkout(pg, gw, cfg, clock, buyer, key, entitlement=None):
    return create_order(
        pg, gw, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        seat_count=2, unlock_date_str="2027-12-24", checkout_intent=key,
        agreed_after_sales=True, entry_source="DIRECT_SCAN" if entitlement else "ORGANIC",
        promo_entitlement_token=entitlement,
    )


def _buyer(pg, gw, cfg, clock, *, promo=False):
    code = "FSTATE01_ABCDEFGHJK"
    if promo:
        _seed_bound_vendor(pg, gw, cfg, clock, "wx_fstate_vendor", code)
    with pg.transaction("api") as conn:
        buyer = resolve_or_create_user(conn, cfg, openid="wx_fstate_buyer", now=clock.now_utc())
        entitlement = None
        if promo:
            entitlement, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code=code, now=clock.now_utc(),
            )
            assert entitlement
        return buyer, entitlement


def test_closed_payment_fact_is_independent_of_successor_entitlement():
    with _env(START) as (pg, gw, cfg, clock):
        buyer, entitlement = _buyer(pg, gw, cfg, clock, promo=True)
        old = _checkout(pg, gw, cfg, clock, buyer, "financial-old", entitlement)
        clock.advance(seconds=cfg.order_expire_minutes * 60 + 1)
        assert expire_and_close_order_job(pg, gw, cfg, clock, out_trade_no=old["out_trade_no"]) == "CLOSED"
        next_order = _checkout(pg, gw, cfg, clock, buyer, "financial-next", entitlement)
        paid = _wx_paid_payload(old, cfg, buyer["openid"], START)
        result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
        assert result["pay_status"] == "ANOMALY_REVIEW"
        assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["idempotent"] is True
        result = confirm_payment_from_wx_payload(
            pg, cfg, clock, resource=_wx_paid_payload(next_order, cfg, buyer["openid"], clock.now_bj()),
        )
        assert result["experience_id"]
        with pg.transaction("api") as conn:
            order = conn.execute(
                "SELECT id, transaction_id, paid_at, promo_entitlement_detached FROM orders WHERE out_trade_no=%s",
                (old["out_trade_no"],),
            ).fetchone()
            assert order["transaction_id"] == paid["transaction_id"]
            assert order["paid_at"] == START
            assert order["promo_entitlement_detached"] is True
            assert conn.execute("SELECT id FROM experiences WHERE order_id=%s", (order["id"],)).fetchone() is None
            assert conn.execute(
                "SELECT id FROM profit_sharing_intents WHERE order_id=%s", (order["id"],),
            ).fetchone() is None
            assert conn.execute("SELECT count(*) AS n FROM experiences").fetchone()["n"] == 1
        finance = get_daily_reconciliation(pg, operator_id="test", clock=clock)
        assert finance["orders"]["gross_paid_fen"] == 2000
        assert finance["orders"]["expected_split_fen"] == 300
        seller = get_vendor_dashboard(pg, clock=clock, vendor_openid="wx_fstate_vendor")
        assert seller["summary"]["eligible_orders"] == 1
        assert seller["orders"][0]["commission_fen"] == 300

        from app.hope.admin import get_funnel_metrics

        with pg.transaction("api") as conn:
            seller_user = conn.execute(
                "SELECT id,openid FROM users WHERE openid=%s",("wx_fstate_vendor",),
            ).fetchone()
            seller_ent, _, _ = issue_promo_entitlement_for_scan(conn, buyer_user_id=seller_user["id"],
                buyer_openid=seller_user["openid"],promo_code="FSTATE01_ABCDEFGHJK",now=clock.now_utc())
        purchase = _checkout(pg, gw, cfg, clock, seller_user, "financial-self", seller_ent)
        assert _checkout(pg, gw, cfg, clock, seller_user, "financial-self", seller_ent)["out_trade_no"] == purchase["out_trade_no"]
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(purchase, cfg, seller_user["openid"], clock.now_bj()))
        q = ReportQuery(start=START.date())
        seller_identity = {"uid": seller_user["id"], "openid": seller_user["openid"]}
        codes, vendors, own_codes = (read_report(pg, clock, q, view, user=who)
            for view, who in (("codes",None),("vendors",None),("codes",seller_identity)))
        for r in (codes, vendors, own_codes):
            assert r["items"][0]["paid_count"] == 1 and r["items"][0]["gross_fen"] == 1000
        assert read_report(pg,clock,q,"orders",user=seller_identity)["summary"]["paid_count"] == 1
        assert read_report(pg,clock,q,"funds",user=seller_identity)["summary"]["payment_fen"] == 1000
        assert read_report(pg,clock,q,"funds")["summary"]["payment_fen"] == 3000
        funnel = get_funnel_metrics(pg,clock)["funnel"]
        assert funnel["promo_scans"] == 1 and funnel["qualified_scan_paid_orders"] == 1

        # When a fulfilled sale transitions to human review, the sale is still
        # an evidenced historical fact rather than an unfulfilled cash-only row.
        with pg.transaction("api") as conn:
            conn.execute("""UPDATE orders SET pay_status='ANOMALY_REVIEW',
                anomaly_reason='REFUND_STATE_CONFLICT' WHERE out_trade_no=%s""", (next_order["out_trade_no"],))
        after_review = get_funnel_metrics(pg,clock)["funnel"]
        assert after_review["qualified_scan_paid_orders"] == 1
        assert after_review["paid_orders"] == 3  # fulfilled, self-purchase, and verified quarantined cash
        assert read_report(pg,clock,q,"codes")["items"][0]["paid_count"] == 1


@pytest.mark.parametrize("offset,expected", [(10, "PAID"), (61, "ANOMALY_REVIEW"), (-86400, "ANOMALY_REVIEW"), (-259200, "ANOMALY_REVIEW")])
def test_first_confirmation_skew_never_extends_original_30_day_window(offset, expected):
    with _env(START) as (pg, gw, cfg, clock):
        buyer, _ = _buyer(pg, gw, cfg, clock)
        order = _checkout(pg, gw, cfg, clock, buyer, "financial-clock")
        paid_at = START + timedelta(seconds=offset)
        result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(order, cfg, buyer["openid"], paid_at))
        assert result["pay_status"] == expected
        if expected == "PAID":
            assert datetime.fromisoformat(result["write_deadline_at"]) == paid_at + timedelta(days=30)
        elif offset > 0:
            assert "PAYMENT_CLOCK_AHEAD_OF_CONFIRMATION" in result["anomaly_reason"]
        else:
            assert "PAYMENT_CLOCK_BEFORE_ORDER" in result["anomaly_reason"]


@pytest.mark.parametrize("status", ["CLOSED", "SUCCESS"])
def test_full_refund_approval_pauses_until_verified_channel_outcome(status, monkeypatch):
    with _env(START) as (pg, gw, cfg, clock):
        buyer, entitlement = _buyer(pg, gw, cfg, clock, promo=True)
        order = _checkout(pg, gw, cfg, clock, buyer, "financial-refund", entitlement)
        paid = _wx_paid_payload(order, cfg, buyer["openid"], START)
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
        appeal = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=order["out_trade_no"], appellant_user_id=buyer["id"],
            reason_code="DUPLICATE_CHARGE", reason_detail="请求全额退单",
        )
        review = review_appeal_and_decide(
            pg, gw, cfg, clock, appeal_no=appeal["appeal_no"], reviewer_id="test",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=order["amount_fen"],
        )
        with pg.transaction("api") as conn:
            assert conn.execute("SELECT status FROM profit_sharing_intents").fetchone()["status"] == "PAUSED"
        fact = {
            "mchid": cfg.wxpay_mchid, "out_trade_no": order["out_trade_no"],
            "transaction_id": paid["transaction_id"], "out_refund_no": review["refund"]["out_refund_no"],
            "refund_id": "mock-refund-state", "refund_status": status,
            "amount": {"total": order["amount_fen"], "refund": order["amount_fen"]},
        }
        assert handle_refund_notify_resource(pg, cfg, clock, resource=fact)["outcome"] == status
        with pg.transaction("api") as conn:
            intent = conn.execute("SELECT status FROM profit_sharing_intents").fetchone()
            assert conn.execute("SELECT status FROM after_sales_appeals").fetchone()["status"] == ("APPROVED_REFUND" if status == "CLOSED" else "COMPLETED")
            assert intent["status"] == ("PAUSED" if status == "CLOSED" else "CANCELLED")
        jobs = claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="unfreeze-test", clock=clock)
        if status == "SUCCESS":
            assert len(jobs) == 1
            # The legacy mock fabricates a successful merchant detail on every
            # unknown UF query. Simulate a normal new channel order instead.
            absent = {"code": "RESOURCE_NOT_EXISTS"}
            monkeypatch.setattr(gw, "query_profitsharing", lambda **_: PayResult(404, "{}", absent))
            assert execute_residual_unfreeze_job(pg, gw, clock, jobs[0])["outcome"] == "UNFROZEN"
            with pg.transaction("api") as conn:
                assert conn.execute(
                    "SELECT status,unfreeze_executed FROM profit_sharing_intents",
                ).fetchone() == {"status": "UNFROZEN", "unfreeze_executed": True}
        else:
            assert not jobs


def test_complete_payment_query_upgrades_quarantined_cash_without_fulfilling(monkeypatch):
    from app.hope.orders import sync_order_with_wechat

    with _env(START) as (pg, gw, cfg, clock):
        buyer, entitlement = _buyer(pg, gw, cfg, clock, promo=True)
        order = _checkout(pg, gw, cfg, clock, buyer, "financial-evidence", entitlement)
        paid = _wx_paid_payload(order, cfg, buyer["openid"], START)
        initial = {**paid, "amount": {"total": order["amount_fen"]}}
        assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=initial)["pay_status"] == "ANOMALY_REVIEW"
        with pg.transaction("api") as conn:
            row = conn.execute("SELECT channel_payment_verified, transaction_id FROM orders").fetchone()
            assert row == {"channel_payment_verified": False, "transaction_id": None}
        before = get_daily_reconciliation(pg, operator_id="test", clock=clock)
        assert before["orders"]["gross_paid_fen"] == 0

        clock.advance(seconds=60)
        monkeypatch.setattr(gw, "query_order", lambda **_: PayResult(200, "{}", paid))
        result = sync_order_with_wechat(
            pg, gw, cfg, clock, out_trade_no=order["out_trade_no"], check_quarantined_payment=True,
        )
        assert result["pay_status"] == "ANOMALY_REVIEW"
        assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)["idempotent"] is True
        with pg.transaction("api") as conn:
            row = conn.execute(
                "SELECT channel_payment_verified, transaction_id, paid_at, first_confirmed_at FROM orders",
            ).fetchone()
            assert row == {
                "channel_payment_verified": True, "transaction_id": paid["transaction_id"],
                "paid_at": START, "first_confirmed_at": clock.now_utc(),
            }
            assert conn.execute("SELECT id FROM experiences").fetchone() is None
            assert conn.execute("SELECT id FROM profit_sharing_intents").fetchone() is None
            assert conn.execute(
                "SELECT count(*) AS n FROM audit_events WHERE event_type='ORDER_QUARANTINE_CASH_VERIFIED'",
            ).fetchone()["n"] == 1
        after = get_daily_reconciliation(pg, operator_id="test", clock=clock)
        assert after["orders"]["gross_paid_fen"] == order["amount_fen"]
        assert after["orders"]["expected_split_fen"] == 0

        appeal = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=order["out_trade_no"], appellant_user_id=buyer["id"],
            reason_code="REFUND", reason_detail="请求退回未交付订单",
        )
        decision = review_appeal_and_decide(
            pg, gw, cfg, clock, appeal_no=appeal["appeal_no"], reviewer_id="test",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=order["amount_fen"],
        )
        assert handle_refund_notify_resource(pg, cfg, clock, resource={
            "mchid": cfg.wxpay_mchid, "out_trade_no": order["out_trade_no"],
            "transaction_id": paid["transaction_id"], "out_refund_no": decision["refund"]["out_refund_no"],
            "refund_id": "mock-quarantined-cash-refund", "refund_status": "SUCCESS",
            "success_time": clock.now_bj().isoformat(),
            "amount": {"total": order["amount_fen"], "refund": order["amount_fen"]},
        })["outcome"] == "SUCCESS"
        admin_funds = read_report(pg, clock, ReportQuery(start=START.date()), "funds")
        assert {item["event_type"] for item in admin_funds["items"]} == {"PAYMENT", "REFUND"}
        with pg.transaction("api") as conn:
            vendor_user = conn.execute(
                "SELECT id AS uid, openid FROM users WHERE openid = %s", ("wx_fstate_vendor",),
            ).fetchone()
        vendor_funds = read_report(
            pg, clock, ReportQuery(start=START.date()), "funds", user=vendor_user,
        )
        assert vendor_funds["items"] == []


@pytest.mark.parametrize("terminal_receiver_result", ["SUCCESS", "CLOSED"])
def test_refund_approval_waits_for_attributed_residual_terminal_fact(terminal_receiver_result, monkeypatch):
    import json

    from fastapi import HTTPException
    from app.hope.profit_sharing import apply_profit_share_fact_in_tx

    with _env(START) as (pg, gw, cfg, clock):
        buyer, entitlement = _buyer(pg, gw, cfg, clock, promo=True)
        order = _checkout(pg, gw, cfg, clock, buyer, "financial-unfreeze-gate", entitlement)
        paid = _wx_paid_payload(order, cfg, buyer["openid"], START)
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
        with pg.transaction("worker") as conn:
            order_id = conn.execute("SELECT id FROM orders").fetchone()["id"]
            apply_profit_share_fact_in_tx(
                conn, order_id=order_id, source="APPEAL_REVIEW", outcome="FAILED", wx_order_id="WX-split-closed",
                detail_id="WX-closed-recipient", reason="RECEIVER_CLOSED", now=clock.now_utc(),
            )

        # A merchant can accept the independent release asynchronously.
        absent = {"code": "RESOURCE_NOT_EXISTS"}
        pending = {"state": "PROCESSING"}
        monkeypatch.setattr(gw, "query_profitsharing", lambda **_: PayResult(404, json.dumps(absent), absent))
        release_calls = []

        def accept_release(**kwargs):
            release_calls.append(kwargs["out_order_no"])
            return PayResult(200, json.dumps(pending), pending)

        monkeypatch.setattr(gw, "unfreeze_order", accept_release)
        job = claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="test", clock=clock)[0]
        assert execute_residual_unfreeze_job(pg, gw, clock, job)["outcome"] == "RETRY"
        with pg.transaction("api") as conn:
            stable_key = conn.execute(
                "SELECT unfreeze_out_order_no FROM profit_sharing_intents",
            ).fetchone()["unfreeze_out_order_no"]
            assert stable_key

        appeal = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=order["out_trade_no"], appellant_user_id=buyer["id"],
            reason_code="REFUND", reason_detail="请求复核退款",
        )

        def approve():
            return review_appeal_and_decide(
                pg, gw, cfg, clock, appeal_no=appeal["appeal_no"], reviewer_id="test",
                decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=order["amount_fen"],
            )

        with pytest.raises(HTTPException, match="解冻") as blocked:
            approve()
        assert blocked.value.status_code == 409
        with pg.transaction("api") as conn:
            assert not conn.execute("SELECT id FROM refunds").fetchall()

        clock.advance(seconds=30)
        job = claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="test", clock=clock)[0]
        assert execute_residual_unfreeze_job(pg, gw, clock, job)["outcome"] == "RETRY"
        assert release_calls == [stable_key, stable_key]

        provider_terminal = {
            "transaction_id": paid["transaction_id"], "out_order_no": stable_key, "state": "FINISHED",
            "order_id": "WX-release-order",
            "receivers": [{"type": "MERCHANT_ID", "account": cfg.wxpay_mchid, "amount": 80,
                           "detail_id": "WX-release", "result": terminal_receiver_result}],
        }
        monkeypatch.setattr(gw, "query_profitsharing",
                            lambda **_: PayResult(200, json.dumps(provider_terminal), provider_terminal))
        clock.advance(seconds=30)
        job = claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="test", clock=clock)[0]
        assert execute_residual_unfreeze_job(pg, gw, clock, job)["outcome"] in ("UNFROZEN", "UNFREEZE_CLOSED")
        assert approve()["refund"]["status"] == "PENDING"
