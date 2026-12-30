from __future__ import annotations

import os
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import HTTPException

from app.hope.auth import activate_vendor_code, issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.config import FIXED_COMMISSION_FEN, HopeSettings
from app.hope.jobs import claim_due_jobs
from app.hope.orders import (
    confirm_payment_from_wx_payload,
    create_order,
    expire_and_close_order_job,
    get_checkout_quote,
)
from app.hope.pg import PgDatabase
from app.hope.profit_sharing import (
    complete_manual_offline_refund,
    execute_profit_share_job,
    execute_refund_job,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from app.wechat_pay import PayResult, WeChatPayGateway
from tests.pg_test_helper import create_historical_order, isolated_test_schema, make_test_hope_settings


def _setup_env(dsn: str, start_bj: datetime) -> tuple[PgDatabase, WeChatPayGateway, HopeSettings, Clock]:
    clock = Clock(start_bj)
    cfg = make_test_hope_settings(dsn)
    pg = PgDatabase(cfg, clock=clock)
    pay_gw = WeChatPayGateway(cfg.base)
    return pg, pay_gw, cfg, clock


from contextlib import contextmanager


@contextmanager
def _env(start_bj: datetime):
    with isolated_test_schema() as dsn:
        pg, pay_gw, cfg, clock = _setup_env(dsn, start_bj)
        try:
            yield pg, pay_gw, cfg, clock
        finally:
            pg.close()


def _seed_bound_vendor(pg: PgDatabase, pay_gw: WeChatPayGateway, cfg: HopeSettings, clock: Clock, openid: str, code: str) -> dict[str, Any]:
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        user = resolve_or_create_user(conn, cfg, openid=openid, now=now)
        act_token = f"act_{code}"
        conn.execute(
            """
            INSERT INTO promo_codes (code, label, batch_name, activation_token, status, created_at, updated_at)
            VALUES (%s, %s, 'BATCH1', %s, 'UNBOUND', %s, %s)
            """,
            (code, f"摊位{code}", act_token, now, now),
        )
    cipher = cfg.build_cipher()
    res = activate_vendor_code(
        pg,
        pay_gw,
        cipher,
        clock,
        identity_verified=True, activation_token=act_token,
        user_id=user["id"],
        openid=openid,
        display_name="张摊主",
        phone="13800138001",
        real_name="张三",
    )
    return {"user": user, "promo": res}


def _wx_paid_payload(order: dict[str, Any], cfg: HopeSettings, buyer_openid: str, paid_at_bj: datetime, *, tx_id: str | None = None, payer_total: int | None = None) -> dict[str, Any]:
    return {
        "appid": cfg.wx_appid,
        "mchid": cfg.wxpay_mchid,
        "out_trade_no": order["out_trade_no"],
        "transaction_id": tx_id or f"420000{order['out_trade_no']}",
        "trade_state": "SUCCESS",
        "payer": {"openid": buyer_openid},
        "amount": {
            "total": order["amount_fen"],
            "payer_total": payer_total if payer_total is not None else order["amount_fen"],
            "currency": "CNY",
        },
        "success_time": paid_at_bj.replace(microsecond=0).isoformat(),
    }


def test_pricing_fixed_300_split_and_single_use_entitlement():
    start = datetime(2026, 12, 24, 21, 30, 0, tzinfo=BJ_TZ)
    with _env(start) as (pg, pay_gw, cfg, clock):
        # Cover exactly the seats in this multi-order test.
        cfg = replace(cfg, ai_day_attempt_budget=(2 + 6 + 3 * 3 + 2) * 52)
        vendor = _seed_bound_vendor(pg, pay_gw, cfg, clock, "wx_vendor_1", "HOPE001_ABCDEFGHJK")
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_buyer_1", now=clock.now_utc())
            ent1, err_c, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code="HOPE001_ABCDEFGHJK", now=clock.now_utc()
            )
            assert err_c is None and ent1

        # 1) 2-seat (¥10) promo order -> commission fixed 300 fen
        o10 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_10",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent1,
        )
        assert o10["amount_fen"] == 1000
        assert o10["commission_fen"] == 300
        assert o10["profit_sharing_enabled"] is True

        # Idempotent retry with same checkout_intent returns same order
        o10_dup = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_10",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent1,
        )
        assert o10_dup["out_trade_no"] == o10["out_trade_no"]

        # Confirm payment with WeChat coupon (payer_total=900, total=1000 -> fixed 300 unchanged!)
        paid = confirm_payment_from_wx_payload(
            pg, cfg, clock, resource=_wx_paid_payload(o10, cfg, buyer["openid"], start, payer_total=900)
        )
        assert paid["pay_status"] == "PAID"
        assert paid["experience_id"] is not None

        # Duplicate notify is idempotent
        paid2 = confirm_payment_from_wx_payload(
            pg, cfg, clock, resource=_wx_paid_payload(o10, cfg, buyer["openid"], start, payer_total=900)
        )
        assert paid2["idempotent"] is True

        # Pre-upgrade eligibility must still reject a consumed qualification.
        with pytest.raises(HTTPException) as ei:
            create_historical_order(
                pg, pay_gw, cfg, clock,
                buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                seat_count=6, unlock_date_str="2027-12-24", checkout_intent="ci_reuse",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent1,
                confirm_duplicate_purchase=True,
            )
        assert ei.value.status_code == 409

        # New buyer for 6-seat (¥30) -> commission STILL fixed 300 fen!
        with pg.transaction("api") as conn:
            buyer30 = resolve_or_create_user(conn, cfg, openid="wx_buyer_30", now=clock.now_utc())
            ent2, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer30["id"], buyer_openid=buyer30["openid"], promo_code="HOPE001_ABCDEFGHJK", now=clock.now_utc()
            )
            duplicate, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code="HOPE001_ABCDEFGHJK", now=clock.now_utc()
            )
            assert ent2 and duplicate

        # Pre-upgrade direct re-purchases warned unless explicitly confirmed.
        with pytest.raises(HTTPException) as ei_dup:
            create_historical_order(
                pg, pay_gw, cfg, clock,
                buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                seat_count=6, unlock_date_str="2027-12-24", checkout_intent="ci_30",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=duplicate,
                confirm_duplicate_purchase=False,
            )
        assert ei_dup.value.status_code == 409

        o30 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer30["id"], buyer_openid=buyer30["openid"],
            seat_count=6, unlock_date_str="2027-12-24", checkout_intent="ci_30",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent2,
            confirm_duplicate_purchase=True,
        )
        assert o30["amount_fen"] == 3000
        assert o30["commission_fen"] == 300
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o30, cfg, buyer30["openid"], start))

        # Organic / Share / Renewal / Vendor self-purchase have 0 commission & profit_sharing_enabled=False
        for src in ("ORGANIC", "SHARE", "RENEWAL"):
            with pg.transaction("api") as conn:
                customer = buyer if src == "RENEWAL" else resolve_or_create_user(
                    conn, cfg, openid=f"wx_{src}", now=clock.now_utc())
            o_free = create_order(
                pg, pay_gw, cfg, clock,
                buyer_user_id=customer["id"], buyer_openid=customer["openid"],
                seat_count=3, unlock_date_str="2027-12-24", checkout_intent=f"ci_{src}",
                agreed_after_sales=True, entry_source=src, gift_only=src == "RENEWAL",
            )
            assert o_free["amount_fen"] == 1500
            assert o_free["gift_only"] == (src == "RENEWAL") and o_free["entry_source"] == src
            assert o_free["commission_fen"] == 0
            assert o_free["profit_sharing_enabled"] is False

        # Vendor self-purchase via own QR -> 0 commission
        with pg.transaction("api") as conn:
            ent_self, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=vendor["user"]["id"], buyer_openid=vendor["user"]["openid"],
                promo_code="HOPE001_ABCDEFGHJK", now=clock.now_utc(),
            )
            assert ent_self
        o_self = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=vendor["user"]["id"], buyer_openid=vendor["user"]["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_self",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent_self,
        )
        assert o_self["commission_fen"] == 0
        assert o_self["profit_sharing_enabled"] is False

        # Before 65s: no split jobs due yet
        clock.advance(seconds=60)
        assert claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w1", clock=clock) == []

        # At +65s: both ¥10 and ¥30 splits execute for exact 300 fen!
        clock.advance(seconds=5)
        jobs = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w1", clock=clock, limit=10)
        assert len(jobs) == 2
        for j in jobs:
            res = execute_profit_share_job(pg, pay_gw, cfg, clock, j)
            assert res["outcome"] == "SUCCESS"

        with pg.transaction("api") as conn:
            intents = conn.execute("SELECT amount_fen, status, wx_detail_id FROM profit_sharing_intents").fetchall()
            assert len(intents) == 2
            assert all(r["amount_fen"] == 300 and r["status"] == "SUCCESS" and r["wx_detail_id"] for r in intents)


def test_midnight_crossing_and_delayed_notify_immediate_split():
    # Scenario A: Paid 2026-12-24 23:59:00, notify arrives 2026-12-25 00:02:00 (+180s)
    # -> write_deadline = 2027-01-23 23:59:00, unlock = 2027-12-24, split queued IMMEDIATELY (no extra 65s wait!)
    t_create = datetime(2026, 12, 24, 23, 58, 0, tzinfo=BJ_TZ)
    with _env(t_create) as (pg, pay_gw, cfg, clock):
        _seed_bound_vendor(pg, pay_gw, cfg, clock, "wx_v_mid", "MID001_ABCDEFGHJK")
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_mid", now=clock.now_utc())
            ent, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code="MID001_ABCDEFGHJK", now=clock.now_utc()
            )
            assert ent

        # Scenario B check: 23:59:30 checkout rejects 2027-06-24 (fixed anniversary only)
        clock.set(datetime(2026, 12, 24, 23, 59, 30, tzinfo=BJ_TZ))
        q = get_checkout_quote(pg, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], entry_source="DIRECT_SCAN", promo_entitlement_token=ent)
        assert q["spans_midnight"] is True
        assert q["unlock_date_min"] == q["unlock_date_max"] == "2027-12-24"
        with pytest.raises(HTTPException) as ei:
            create_order(
                pg, pay_gw, cfg, clock,
                buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                seat_count=2, unlock_date_str="2027-06-24", checkout_intent="ci_bad_mid",
                agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
            )
        assert ei.value.status_code == 409

        # Valid 2027-12-24 order created at 23:58:00
        clock.set(t_create)
        o1 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_mid_ok",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
        )

        # Paid at 23:59:00, notify arrives at 00:02:00 next day
        t_paid = datetime(2026, 12, 24, 23, 59, 0, tzinfo=BJ_TZ)
        t_notify = datetime(2026, 12, 25, 0, 2, 0, tzinfo=BJ_TZ)
        clock.set(t_notify)
        res = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o1, cfg, buyer["openid"], t_paid))
        assert res["pay_status"] == "PAID"
        assert datetime.fromisoformat(res["write_deadline_at"]).astimezone(BJ_TZ) == t_paid + timedelta(days=30)

        # Because paid_at + 65s is ALREADY in the past at 00:02:00, split job is claimable IMMEDIATELY!
        due = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_mid", clock=clock)
        assert len(due) == 1
        assert execute_profit_share_job(pg, pay_gw, cfg, clock, due[0])["outcome"] == "SUCCESS"


@pytest.mark.parametrize("interrupted_before_first_request", [False, True])
def test_split_receiver_verification_and_refund_lifecycle(interrupted_before_first_request):
    start = datetime(2026, 12, 24, 20, 0, 0, tzinfo=BJ_TZ)
    with _env(start) as (pg, pay_gw, cfg, clock):
        cfg = replace(cfg, ai_day_attempt_budget=4 * 2 * 52)
        _seed_bound_vendor(pg, pay_gw, cfg, clock, "wx_v_ref", "REF001_ABCDEFGHJK")
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_ref", now=clock.now_utc())
            second = resolve_or_create_user(conn, cfg, openid="wx_b_ref_second", now=clock.now_utc())
            third = resolve_or_create_user(conn, cfg, openid="wx_b_ref_third", now=clock.now_utc())
            organic = resolve_or_create_user(conn, cfg, openid="wx_b_ref_organic", now=clock.now_utc())
            ent1, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code="REF001_ABCDEFGHJK", now=clock.now_utc()
            )
            ent2, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=second["id"], buyer_openid=second["openid"], promo_code="REF001_ABCDEFGHJK", now=clock.now_utc()
            )
            ent3, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=third["id"], buyer_openid=third["openid"], promo_code="REF001_ABCDEFGHJK", now=clock.now_utc()
            )
            assert ent1 and ent2 and ent3

        # Order 1: Appeal BEFORE split -> pauses split, full refund cancels split
        o1 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_r1",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent1,
        )
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o1, cfg, buyer["openid"], start))
        ap1 = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=o1["out_trade_no"], appellant_user_id=buyer["id"],
            reason_code="DUPLICATE_CHARGE", reason_detail="重复扣款申请退款",
        )
        dec1 = review_appeal_and_decide(
            pg, pay_gw, cfg, clock, appeal_no=ap1["appeal_no"], reviewer_id="admin1",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=1000, resolution_note="核实重复扣款，全额退款",
        )
        assert dec1["refund"]["requested_fen"] == 1000
        assert dec1["refund"]["company_absorbed_commission_fen"] == 0

        from app.hope.admin import get_daily_reconciliation
        from app.hope.reporting import ReportQuery, read_report

        assert get_daily_reconciliation(pg,operator_id="test",clock=clock)["orders"]["expected_split_fen"] == 300
        report = read_report(pg,clock,ReportQuery(start=start.date()),"orders")
        assert report["summary"]["expected_fen"] == report["summary"]["verify_fen"] == 300
        assert report["items"][0]["payout"] == "VERIFY"
        from app.hope.admin import get_vendor_dashboard
        seller_report = get_vendor_dashboard(pg, clock=clock, vendor_openid="wx_v_ref")
        assert seller_report["summary"]["pending_verify_fen"] == report["summary"]["verify_fen"]
        assert seller_report["orders"][0]["payout_status"] == "待核实"

        # Refund job step 1: create_refund returns PROCESSING -> NOT terminal yet!
        rj1 = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w_rf", clock=clock)
        assert len(rj1) == 1
        if interrupted_before_first_request:
            # Durable DB snapshot after dispatch marker commit, before first provider call.
            with pg.transaction("api") as conn:
                conn.execute("UPDATE refunds SET status='PROCESSING',external_dispatched=TRUE WHERE out_refund_no=%s", (dec1["refund"]["out_refund_no"],))
            assert dec1["refund"]["out_refund_no"] not in pay_gw._mock_refund_records
        r1_step1 = execute_refund_job(pg, pay_gw, clock, rj1[0])
        if interrupted_before_first_request:
            # A marker plus a query 404 cannot prove that the first send was
            # rejected. Never create again, reserve the same refund until the
            # mock provider finally supplies evidence for the original id.
            assert r1_step1['outcome']=='RETRY'
            assert dec1["refund"]["out_refund_no"] not in pay_gw._mock_refund_records
            with pg.transaction("api") as conn:
                order=conn.execute("SELECT * FROM orders WHERE out_trade_no=%s",(o1["out_trade_no"],)).fetchone()
            fact=dict(mchid=cfg.wxpay_mchid,out_trade_no=o1["out_trade_no"],transaction_id=order["transaction_id"],
                      out_refund_no=dec1["refund"]["out_refund_no"],refund_id="synthetic-late-refund",
                      status="SUCCESS",amount=dict(total=1000,refund=1000,currency="CNY"))
            original_query=pay_gw.query_refund
            pay_gw.query_refund=lambda **kw: PayResult(200,"{}",fact) if kw["out_refund_no"]==fact["out_refund_no"] else original_query(**kw)
        else:
            assert r1_step1["outcome"] == "PROCESSING"

        # Refund job step 2: query_refund returns SUCCESS -> order marked REFUNDED
        clock.advance(seconds=15)
        rj2 = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="w_rf", clock=clock)
        assert len(rj2) == 1
        r1_step2 = execute_refund_job(pg, pay_gw, clock, rj2[0])
        assert r1_step2["outcome"] == "SUCCESS"

        with pg.transaction("api") as conn:
            row_o1 = conn.execute("SELECT pay_status FROM orders WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()
            row_i1 = conn.execute("SELECT status FROM profit_sharing_intents WHERE out_trade_no = %s", (o1["out_trade_no"],)).fetchone()
            assert row_o1["pay_status"] == "REFUNDED"
            assert row_i1["status"] == "CANCELLED"

        assert get_daily_reconciliation(pg,operator_id="test",clock=clock)["orders"]["expected_split_fen"] == 0
        report = read_report(pg,clock,ReportQuery(start=start.date()),"orders")
        assert report["summary"]["expected_fen"] == report["summary"]["verify_fen"] == 0
        assert report["items"][0]["payout"] == "CANCELLED"
        seller_report = get_vendor_dashboard(pg, clock=clock, vendor_openid="wx_v_ref")
        assert seller_report["summary"]["expected_fen"] == report["summary"]["expected_fen"] == 0
        assert seller_report["orders"][0]["commission_fen"] == 0
        assert seller_report["orders"][0]["payout_status"] == "佣金已取消"

        # Order 2: Split SUCCEEDS first, then appeal & refund -> customer STILL receives full ¥10 (1000 fen),
        # company_absorbed_commission_fen = 300!
        o2 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=second["id"], buyer_openid=second["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_r2",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent2,
            confirm_duplicate_purchase=True,
        )
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o2, cfg, second["openid"], clock.now_bj()))
        clock.advance(seconds=70)
        sj2 = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_sp", clock=clock)
        assert len(sj2) == 1
        assert execute_profit_share_job(pg, pay_gw, cfg, clock, sj2[0])["outcome"] == "SUCCESS"

        ap2 = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=o2["out_trade_no"], appellant_user_id=second["id"],
            reason_code="SYSTEM_FAULT", reason_detail="系统异常全额退",
        )
        dec2 = review_appeal_and_decide(
            pg, pay_gw, cfg, clock, appeal_no=ap2["appeal_no"], reviewer_id="admin1",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=1000, resolution_note="全额退款，已分佣金公司承担",
        )
        assert dec2["refund"]["requested_fen"] == 1000
        assert dec2["refund"]["split_already_succeeded"] is True
        assert dec2["refund"]["company_absorbed_commission_fen"] == 0  # only booked on actual refund success
        assert dec2["refund"]["estimated_company_absorbed_commission_fen"] == FIXED_COMMISSION_FEN

        # Order 3: Unfreeze-only response (FINISHED without receiver detail) MUST NOT be treated as SUCCESS!
        o3 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=third["id"], buyer_openid=third["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_r3",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent3,
            confirm_duplicate_purchase=True,
        )
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o3, cfg, third["openid"], clock.now_bj()))
        clock.advance(seconds=70)
        sj3 = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="w_sp", clock=clock)
        assert len(sj3) == 1

        # Monkeypatch gateway to return FINISHED with unfreeze-only MERCHANT_ID detail (no PERSONAL_OPENID)
        orig_req = pay_gw.request_profitsharing
        pay_gw.request_profitsharing = lambda **kw: PayResult(  # type: ignore[assignment]
            200,
            '{"state":"FINISHED","receivers":[{"type":"MERCHANT_ID","account":"1600001234","amount":0,"result":"SUCCESS"}]}',
            {
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "state": "FINISHED",
                "receivers": [{"type": "MERCHANT_ID", "account": "1600001234", "amount": 0, "result": "SUCCESS"}],
            },
        )
        try:
            res3 = execute_profit_share_job(pg, pay_gw, cfg, clock, sj3[0])
            assert res3["outcome"] == "MISMATCH"
        finally:
            pay_gw.request_profitsharing = orig_req  # type: ignore[assignment]

        # > 365 days appeal on an organic order is still accepted and routed to MANUAL_OFFLINE with manual voucher!
        o4 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=organic["id"], buyer_openid=organic["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_r4_old",
            agreed_after_sales=True, entry_source="ORGANIC",
        )
        confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(o4, cfg, organic["openid"], clock.now_bj()))
        clock.advance(days=370)
        ap_old = submit_after_sales_appeal(
            pg, clock, order_out_trade_no=o4["out_trade_no"], appellant_user_id=organic["id"],
            reason_code="LONG_TERM_FULFILLMENT", reason_detail="超过 365 天仍需售后处理",
        )
        assert ap_old["exceeds_365_days"] is True
        dec_old = review_appeal_and_decide(
            pg, pay_gw, cfg, clock, appeal_no=ap_old["appeal_no"], reviewer_id="admin1",
            decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=1000, resolution_note="超期走人工渠道打款",
        )
        assert dec_old["appeal"]["status"] == "MANUAL_CHANNEL_REQUIRED"
        assert dec_old["refund"]["channel"] == "MANUAL_OFFLINE"
        done_manual = complete_manual_offline_refund(
            pg, clock, out_refund_no=dec_old["refund"]["out_refund_no"],
            actual_refund_fen=1000, manual_voucher="BANK_TX_20271230_001", operator_id="admin1",
        )
        assert done_manual["status"] == "MANUAL_COMPLETED"


def test_unpaid_expiry_releases_entitlement_within_ttl():
    start = datetime(2026, 12, 24, 21, 0, 0, tzinfo=BJ_TZ)
    with _env(start) as (pg, pay_gw, cfg, clock):
        _seed_bound_vendor(pg, pay_gw, cfg, clock, "wx_v_exp", "EXP001_ABCDEFGHJK")
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_exp", now=clock.now_utc())
            ent, _, _ = issue_promo_entitlement_for_scan(
                conn, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], promo_code="EXP001_ABCDEFGHJK", now=clock.now_utc()
            )
            assert ent

        o1 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_exp1",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
        )
        # Advance 16 minutes (past 15m order_expire_minutes, still within 30m entitlement TTL!)
        clock.advance(minutes=16)
        st = expire_and_close_order_job(pg, pay_gw, cfg, clock, out_trade_no=o1["out_trade_no"])
        assert st == "CLOSED"

        # Entitlement is released back to ACTIVE so buyer can retry within original 30m TTL
        o2 = create_order(
            pg, pay_gw, cfg, clock,
            buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            seat_count=2, unlock_date_str="2027-12-24", checkout_intent="ci_exp2",
            agreed_after_sales=True, entry_source="DIRECT_SCAN", promo_entitlement_token=ent,
        )
        assert o2["commission_fen"] == 300


def test_new_checkout_crosses_midnight_before_insert_but_not_at_entry(monkeypatch):
    start = datetime(2026, 12, 24, 23, 59, 59, tzinfo=BJ_TZ)
    with _env(start) as (pg, gw, cfg, clock):
        before = clock.now_utc()
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_quote_gap", now=before)
        times = iter([before, before + timedelta(seconds=2)])
        monkeypatch.setattr(clock, "now_utc", lambda: next(times, before + timedelta(seconds=2)))
        with pytest.raises(HTTPException, match="报价日期"):
            create_order(pg, gw, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                         seat_count=2, unlock_date_str="2027-12-24", checkout_intent="midnight_lock_wait",
                         quote_day="2026-12-24", agreed_after_sales=True, entry_source="ORGANIC")
        with pg.transaction("api") as conn:
            assert not conn.execute("SELECT id FROM orders WHERE checkout_intent='midnight_lock_wait'").fetchone()


def test_checkout_crosses_into_leap_day_preserves_order_contract():
    hours, unlock = 720, "2029-02-28"
    start = datetime(2028, 2, 28, 23, 58, tzinfo=BJ_TZ)
    with _env(start) as (pg, gateway, cfg, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_leap", now=clock.now_utc())
        order = create_order(pg, gateway, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                             seat_count=2, unlock_date_str="2029-02-28", checkout_intent="leap",
                             agreed_after_sales=True, entry_source="ORGANIC")
        assert order["product_version"] == 2
        paid = start + timedelta(minutes=3)
        clock.set(paid + timedelta(hours=hours - 1))
        result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=_wx_paid_payload(order, cfg, buyer["openid"], paid))
        assert result["unlock_date"] == unlock
        assert datetime.fromisoformat(result["write_deadline_at"]) == paid + timedelta(hours=hours)


def test_new_year_cashier_updates_order_and_experience_and_replays_original_quote():
    start = datetime(2026, 12, 31, 23, 58, tzinfo=BJ_TZ)
    with _env(start) as (pg, gateway, cfg, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="wx_b_year", now=clock.now_utc())
        args = dict(buyer_user_id=buyer["id"], buyer_openid=buyer["openid"], seat_count=2,
                    unlock_date_str="2027-12-31", checkout_intent="year", quote_day="2026-12-31",
                    agreed_after_sales=True, entry_source="ORGANIC")
        order = create_order(pg, gateway, cfg, clock, **args)
        paid = start + timedelta(minutes=3)
        clock.set(paid + timedelta(hours=26))
        payload = _wx_paid_payload(order, cfg, buyer["openid"], paid)
        result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=payload)
        assert result["unlock_date"] == "2028-01-01"
        replay = create_order(pg, gateway, cfg, clock, **args)
        assert replay["out_trade_no"] == order["out_trade_no"]
        assert replay["pay_status"] == "PAID" and replay["unlock_date"] == result["unlock_date"]
        assert datetime.fromisoformat(replay["write_deadline_at"]) == paid + timedelta(days=30)
        with pg.transaction("api") as conn:
            rows = conn.execute("""SELECT e.unlock_date,e.write_deadline_at FROM orders o JOIN experiences e
                ON e.order_id=o.id WHERE o.checkout_intent='year' AND e.unlock_date=o.unlock_date
                AND e.write_deadline_at=o.write_deadline_at""").fetchall()
        assert rows == [{"unlock_date": date(2028, 1, 1), "write_deadline_at": paid + timedelta(days=30)}]


@pytest.mark.parametrize("batch,label", [(1,"HP1-051"),(2,"HP2-001")])
def test_registered_pilot_cannot_issue_or_spend_old_qualification(batch, label):
    start = datetime(2026,12,24,21,30,tzinfo=BJ_TZ)
    with _env(start) as (pg, gateway, cfg, clock):
        code = "SYNTHETIC_ONLY_ABCDE"
        _seed_bound_vendor(pg, gateway, cfg, clock, "scope-vendor", code)
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn,cfg,openid="scope-buyer",now=clock.now_utc())
            other = resolve_or_create_user(conn,cfg,openid="scope-other",now=clock.now_utc())
            conn.execute("""INSERT INTO code_batches(id,request_id,name,created_by,created_at)
                VALUES(%s,'independent-fixture','isolated','test',%s)""",(batch,clock.now_utc()))
            conn.execute("UPDATE promo_codes SET label=%s,inventory_batch_id=%s,delivered_at=%s WHERE code=%s",
                         (label,batch,clock.now_utc(),code))
        identity = dict(buyer_user_id=buyer["id"],buyer_openid=buyer["openid"])
        new_buyer = dict(buyer_user_id=other["id"], buyer_openid=other["openid"])
        def scan(who=identity):
            with pg.transaction("api") as conn:
                return issue_promo_entitlement_for_scan(conn,**who,promo_code=code,now=clock.now_utc())[0]
        first, unused = scan(), scan(new_buyer)
        assert first and unused
        def purchase(token, intent, who=identity):
            return create_order(pg,gateway,cfg,clock,**who,seat_count=2,unlock_date_str="2027-12-24",
                                checkout_intent=intent,agreed_after_sales=True,entry_source="DIRECT_SCAN",
                                promo_entitlement_token=token)
        original = purchase(first,"independent-scope")
        confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid_payload(original,cfg,buyer["openid"],start))
        with pg.transaction("api") as conn:
            if batch == 1:
                conn.execute("UPDATE orders SET pricing_version='HOPE_051_ONCE' WHERE id=%s",(original["order_id"],))
            else:
                conn.execute("UPDATE code_batches SET request_id='stall-pilot-20261222-b' WHERE id=%s",(batch,))
        assert not scan()
        quote = get_checkout_quote(pg,cfg,clock,**new_buyer,entry_source="DIRECT_SCAN",promo_entitlement_token=unused)
        assert quote["promo_status"] == "INVALID"
        with pytest.raises(HTTPException, match="不用于购买"):
            purchase(unused,"blocked-scope",new_buyer)
        assert purchase(first,"independent-scope")["pay_status"] == "PAID"
        with pg.transaction("api") as conn:
            assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 1
            conn.execute("UPDATE promo_codes SET label='HP1-050' WHERE code=%s",(code,))
        assert scan()
