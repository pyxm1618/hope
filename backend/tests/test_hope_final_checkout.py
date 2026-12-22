"""Regression cases use only isolated PostgreSQL and an in-memory payment gateway."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from app.hope.pg import PgDatabase
from app.wechat_pay import PayResult, WeChatPayGateway, WeChatPayError
from pg_test_helper import isolated_test_schema, make_test_hope_settings
from test_hope_review_regressions import _wx_paid


@pytest.fixture
def fixture():
    with isolated_test_schema() as dsn:
        clock = Clock(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ))
        cfg = make_test_hope_settings(dsn)
        pg = PgDatabase(cfg, clock=clock)
        try:
            with pg.transaction("api") as con:
                b = resolve_or_create_user(
                    con, cfg, openid="mock_buyer", now=clock.now_utc()
                )
            gw = WeChatPayGateway(cfg.base)

            def create(intent="orig", **extra):
                return create_order(
                    pg,
                    gw,
                    cfg,
                    clock,
                    buyer_user_id=b["id"],
                    buyer_openid=b["openid"],
                    seat_count=2,
                    unlock_date_str="2027-12-24",
                    checkout_intent=intent,
                    agreed_after_sales=True,
                    **({"entry_source": "ORGANIC"} | extra),
                )

            yield pg, gw, cfg, clock, b, create
        finally:
            pg.close()


def test_same_intent_prepay_failure_recovers_same_order(fixture, monkeypatch):
    pg, gw, cfg, clock, b, create = fixture
    sent = []
    original = gw.create_miniprogram_payment

    def send(**kw):
        sent.append(kw)
        if len(sent) == 1:
            raise WeChatPayError(
                "unavailable", status_code=503, raw_body="", retryable=True
            )
        return original(**kw)

    monkeypatch.setattr(gw, "create_miniprogram_payment", send)
    monkeypatch.setattr(
        gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"})
    )
    monkeypatch.setattr(
        gw, "close_order", lambda **kw: pytest.fail("same choices prematurely closed")
    )
    with pytest.raises(HTTPException) as error:
        create()
    assert error.value.status_code == 502
    recovered = create()
    assert (
        recovered["pay_params"] and recovered["out_trade_no"] == sent[0]["out_trade_no"]
    )
    assert len(sent) == 2 and sent[0] == sent[1]
    assert create()["pay_params"] == recovered["pay_params"] and len(sent) == 2


def test_closed_payment_without_replacement_is_verified_but_not_fulfilled(fixture):
    pg, gw, cfg, clock, b, create = fixture
    o = create()
    confirm_payment_from_wx_payload(
        pg,
        cfg,
        clock,
        resource={"trade_state": "CLOSED", "out_trade_no": o["out_trade_no"]},
    )
    verified = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    for _ in range(2):
        result = confirm_payment_from_wx_payload(pg, cfg, clock, resource=verified)
        assert (
            result["pay_status"] == "ANOMALY_REVIEW" and result["experience_id"] is None
        )
    with pg.transaction("api") as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE id=%s", (o["order_id"],)
        ).fetchone()
        assert (
            row["channel_payment_verified"]
            and row["transaction_id"] == verified["transaction_id"]
        )
        assert (
            "PAYMENT_AFTER_LOCAL_CLOSE" in row["anomaly_reason"]
            and row["write_deadline_at"] is None
        )
        assert not conn.execute(
            "SELECT id FROM profit_sharing_intents WHERE order_id=%s", (o["order_id"],)
        ).fetchone()


@pytest.mark.parametrize(
    "block",
    [
        "none",
        "duplicate",
        "refund",
        "expired",
        "wrong_buyer",
        "no_request",
        "unverified",
    ],
)
def test_late_delivery_requires_explicit_verified_unambiguous_original(fixture, block):
    from app.hope.profit_sharing import (
        submit_after_sales_appeal,
        review_appeal_and_decide,
    )

    pg, gw, cfg, clock, b, create = fixture
    o = create()
    no = o["out_trade_no"]
    confirm_payment_from_wx_payload(
        pg, cfg, clock, resource={"out_trade_no": no, "trade_state": "REVOKED"}
    )
    fact = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    if block == "unverified":
        fact["payer"] = {"openid": "mismatch"}
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=fact)
    with pg.transaction() as c:
        other = resolve_or_create_user(c, cfg, openid="other", now=clock.now_utc())
    if block == "wrong_buyer":
        with pytest.raises(HTTPException, match="付款人"):
            submit_after_sales_appeal(
                pg,
                clock,
                order_out_trade_no=no,
                appellant_user_id=other["id"],
                reason_code="REQUEST_LATE_FULFILLMENT",
                reason_detail="补发",
            )
        return

    def appeal(reason):
        return submit_after_sales_appeal(
            pg,
            clock,
            order_out_trade_no=no,
            appellant_user_id=b["id"],
            reason_code=reason,
            reason_detail="请核实原单",
        )["appeal_no"]

    def decide(ap, decision):
        return review_appeal_and_decide(
            pg,
            gw,
            cfg,
            clock,
            appeal_no=ap,
            reviewer_id="operator",
            decision=decision,
            resolution_note="核实渠道记录与本人申请",
        )

    if block == "unverified":
        with pytest.raises(HTTPException):
            decide(appeal("REFUND"), "APPROVE_REFUND")
        return
    ap = appeal("OTHER" if block == "no_request" else "REQUEST_LATE_FULFILLMENT")
    if block == "duplicate":
        create("different")
    if block == "expired":
        clock.advance(hours=24)
    if block == "refund":
        ref = decide(appeal("REFUND"), "APPROVE_REFUND")["refund"]
        assert ref["out_refund_no"]
    if block != "none":
        with pytest.raises(HTTPException):
            decide(ap, "FULFILL_ORIGINAL")
        with pg.transaction() as c:
            assert not c.execute(
                "SELECT id FROM experiences WHERE order_id=%s", (o["order_id"],)
            ).fetchone()
        return
    assert appeal("REQUEST_LATE_FULFILLMENT") == ap
    clock.advance(hours=3)
    assert (
        not decide(ap, "FULFILL_ORIGINAL")["idempotent"]
        and decide(ap, "FULFILL_ORIGINAL")["idempotent"]
    )
    with pg.transaction() as c:
        row = c.execute("SELECT * FROM orders WHERE id=%s", (o["order_id"],)).fetchone()
        assert row["pay_status"] == "PAID" and row["write_deadline_at"] - row[
            "paid_at"
        ] == timedelta(hours=24)
        assert (
            c.execute(
                "SELECT count(*) n FROM experiences WHERE order_id=%s", (row["id"],)
            ).fetchone()["n"]
            == 1
        )
        assert (
            c.execute(
                "SELECT count(*) n FROM audit_events WHERE event_type='LATE_ORIGINAL_FULFILLED'"
            ).fetchone()["n"]
            == 1
        )


@pytest.mark.parametrize("self_purchase", [False, True])
def test_closed_scan_orders_never_automatically_issue_or_split(fixture, self_purchase):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from test_hope_review_regressions import _seed_vendor

    pg, gw, cfg, clock, b, create = fixture
    seller = _seed_vendor(pg, gw, cfg, clock)
    buyer = seller if self_purchase else b
    with pg.transaction() as c:
        tok, *_ = issue_promo_entitlement_for_scan(
            c,
            buyer_user_id=buyer["id"],
            buyer_openid=buyer["openid"],
            promo_code="RV001_ABCDEFGHJK",
            now=clock.now_utc(),
        )
    o = create_order(
        pg,
        gw,
        cfg,
        clock,
        buyer_user_id=buyer["id"],
        buyer_openid=buyer["openid"],
        seat_count=2,
        unlock_date_str="2027-12-24",
        checkout_intent="scan",
        agreed_after_sales=True,
        entry_source="DIRECT_SCAN",
        promo_entitlement_token=tok,
    )
    confirm_payment_from_wx_payload(
        pg,
        cfg,
        clock,
        resource={"out_trade_no": o["out_trade_no"], "trade_state": "CLOSED"},
    )
    if not self_purchase:
        replacement = create(
            "other", entry_source="DIRECT_SCAN", promo_entitlement_token=tok
        )
    verify = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(o, cfg, buyer["openid"], clock.now_bj())
    )
    assert verify["pay_status"] == "ANOMALY_REVIEW"
    with pg.transaction() as c:
        assert not c.execute(
            "SELECT id FROM experiences WHERE order_id=%s", (o["order_id"],)
        ).fetchone()
        assert not c.execute(
            "SELECT id FROM profit_sharing_intents WHERE order_id=%s", (o["order_id"],)
        ).fetchone()
        if not self_purchase:
            ent = c.execute(
                "SELECT status,locked_order_id FROM promo_entitlements WHERE token=%s",
                (tok,),
            ).fetchone()
            assert (
                ent["status"] == "LOCKED"
                and ent["locked_order_id"] == replacement["order_id"]
            )


def test_expiry_unknown_is_actionable_and_admin_only_rechecks_original(
    fixture, monkeypatch
):
    from app.hope.admin import get_financial_review_queue
    from app.hope.orders import retry_failed_close_review
    from app.hope.worker import run_worker_cycle
    from types import SimpleNamespace

    pg, gw, cfg, clock, b, create = fixture
    o = create()
    with pg.transaction() as c:
        c.execute(
            "UPDATE background_jobs SET max_attempts=1 WHERE job_type='ORDER_EXPIRE_SYNC'"
        )
    monkeypatch.setattr(
        gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"})
    )
    monkeypatch.setattr(
        gw, "close_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"})
    )
    clock.advance(minutes=16)
    run_worker_cycle(
        pg,
        gw,
        SimpleNamespace(dispatch_due_reminders=lambda **kw: []),
        cfg,
        clock,
        limit=1,
    )

    def active():
        q = get_financial_review_queue(pg, cfg, reason="ORDER_CLOSE_REVIEW")
        return [i for i in q["items"] if i["out_trade_no"] == o["out_trade_no"]]

    assert active()

    def retry():
        return retry_failed_close_review(
            pg, gw, cfg, clock, o["out_trade_no"], "admin"
        )["status"]

    assert retry() == "CLOSE_RETRY" and active()
    monkeypatch.setattr(gw, "close_order", lambda **kw: PayResult(204, "", {}))
    assert retry() == "CLOSED" and not active()


def test_real_split_worker_proof_and_statement_matching_keep_payouts_separate(
    fixture, monkeypatch
):
    from copy import deepcopy
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.bill_official_split import HEADER, SUMMARY, parse_official_split
    from app.hope.bill_reconcile import _detect
    from app.hope.jobs import claim_due_jobs
    from app.hope.profit_sharing import execute_profit_share_job
    from app.hope import unfreeze_evidence
    from tests.test_hope_operator_bills import _csv
    from test_hope_review_regressions import _seed_vendor

    pg, gw, cfg, clock, b, create = fixture
    seller = _seed_vendor(pg, gw, cfg, clock)
    with pg.transaction() as c:
        token, *_ = issue_promo_entitlement_for_scan(
            c,
            buyer_user_id=b["id"],
            buyer_openid=b["openid"],
            promo_code="RV001_ABCDEFGHJK",
            now=clock.now_utc(),
        )
    o = create(entry_source="DIRECT_SCAN", promo_entitlement_token=token)
    pay = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=pay)
    clock.advance(seconds=90)
    tx = pay["transaction_id"]
    out = "PS_" + o["out_trade_no"]
    mch = cfg.wxpay_mchid
    at = clock.now_bj()
    day = at.date()
    personal = {
        "type": "PERSONAL_OPENID",
        "account": seller["openid"],
        "amount": 300,
        "detail_id": "DL-A",
        "result": "SUCCESS",
        "finish_time": at.isoformat(),
    }
    merchant = {
        "type": "MERCHANT_ID",
        "account": mch,
        "amount": 691,
        "detail_id": "DL-B",
        "result": "SUCCESS",
        "finish_time": at.isoformat(),
    }
    data = {
        "transaction_id": tx,
        "order_id": "WX-A",
        "out_order_no": out,
        "state": "FINISHED",
        "receivers": [personal, merchant],
    }
    monkeypatch.setattr(
        gw, "request_profitsharing", lambda **kw: PayResult(200, "{}", data)
    )
    job = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="test", clock=clock)[
        0
    ]
    assert execute_profit_share_job(pg, gw, cfg, clock, job)["outcome"] == "SUCCESS"
    stamp = at.strftime("%Y-%m-%d %H:%M:%S")
    items = [
        [
            stamp,
            mch,
            mch,
            tx,
            "WX-A",
            "DL-A",
            out,
            "10.00",
            seller["openid"],
            "3.00",
            "分出",
            "成功",
            "",
            "",
        ],
        [
            stamp,
            mch,
            mch,
            tx,
            "WX-A",
            "DL-B",
            out,
            "10.00",
            mch,
            "6.91",
            "解冻",
            "成功",
            "",
            "",
        ],
    ]

    def parsed(rows, totals):
        return parse_official_split(
            _csv(HEADER, rows, SUMMARY, totals), day, mch, cfg.wx_appid
        ).rows

    rows = parsed(items, ["2.0", "3.00", "0.00", "6.91", "0.00"])
    with pg.transaction() as c:

        def compare(rows):
            return _detect(c, "SPLIT", day, mch, cfg.wx_appid, rows)

        assert compare(rows) == {}
        u = next(r for r in rows if r["kind"] == "SPLIT_UNFREEZE")
        assert ("SPLIT", "DL-A", "LOCAL_ONLY") in compare([u])
        row = c.execute("SELECT * FROM orders WHERE id=%s", (o["order_id"],)).fetchone()

        def intent():
            return c.execute(
                "SELECT * FROM profit_sharing_intents WHERE order_id=%s", (row["id"],)
            ).fetchone()

        s = intent()
        assert (
            s["status"] == "SUCCESS"
            and s["amount_fen"] == 300
            and s["wx_detail_id"] == "DL-A"
        )
        assert seller["openid"] not in repr(s["merchant_unfreeze_proofs"])
        for field, value in {
            "transaction_id": "another",
            "out_order_no": "other",
            "wx_order_id": "other-wx",
            "amount_fen": 700,
            "bill_order_amount_fen": 1500,
            "at": "2026-12-24T21:01:31+08:00",
            "bill_event": "EXPIRED_UNFREEZE",
        }.items():
            altered = {**u, field: value}
            assert ("SPLIT_UNFREEZE", "DL-B", "INSUFFICIENT_EVIDENCE") in compare(
                [altered]
            )
        contradiction = deepcopy(data)
        contradiction["receivers"][1]["amount"] = 690
        unfreeze_evidence.capture(c, row, s, contradiction)
        assert ("SPLIT_UNFREEZE", "DL-B", "INSUFFICIENT_EVIDENCE") in compare(rows)
        # Capturing an old good response doesn't erase a conflicting earlier observation.
        unfreeze_evidence.capture(c, row, intent(), data)
        assert ("SPLIT_UNFREEZE", "DL-B", "INSUFFICIENT_EVIDENCE") in compare(rows)
        assert intent()["amount_fen"] == 300 and intent()["status"] == "SUCCESS"


def test_residual_worker_does_not_count_unfreeze_as_commission(fixture, monkeypatch):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.bill_official_split import HEADER, SUMMARY, parse_official_split
    from app.hope.bill_reconcile import _detect
    from app.hope.jobs import enqueue_job, claim_due_jobs
    from app.hope.profit_sharing import execute_residual_unfreeze_job
    from tests.test_hope_operator_bills import _csv
    from test_hope_review_regressions import _seed_vendor

    pg, gw, cfg, clock, b, create = fixture
    _seed_vendor(pg, gw, cfg, clock)
    with pg.transaction() as c:
        tok, *_ = issue_promo_entitlement_for_scan(
            c,
            buyer_user_id=b["id"],
            buyer_openid=b["openid"],
            promo_code="RV001_ABCDEFGHJK",
            now=clock.now_utc(),
        )
    o = create(entry_source="DIRECT_SCAN", promo_entitlement_token=tok)
    p = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    tx = p["transaction_id"]
    out = "UF_" + o["out_trade_no"]
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=p)
    with pg.transaction() as c:
        c.execute(
            """UPDATE profit_sharing_intents SET status='CANCELLED',
            last_error='VERIFIED_WX_CLOSED:fixture' WHERE order_id=%s""",
            (o["order_id"],),
        )
        enqueue_job(
            c,
            job_type="PROFIT_SHARE_UNFREEZE",
            dedupe_key="split_unfreeze:" + o["out_trade_no"],
            payload={"order_id": o["order_id"]},
            run_after=clock.now_utc(),
            now=clock.now_utc(),
        )
    stamp = clock.now_bj()
    m = cfg.wxpay_mchid
    raw = _csv(
        HEADER,
        [
            [
                stamp.strftime("%Y-%m-%d %H:%M:%S"),
                m,
                m,
                tx,
                "WXUF",
                "UFDETAIL",
                out,
                "10.00",
                m,
                "9.91",
                "解冻",
                "成功",
                "",
                "",
            ]
        ],
        SUMMARY,
        ["1.0", "0.00", "0.00", "9.91", "0.00"],
    )
    rows = parse_official_split(raw, stamp.date(), m, cfg.wx_appid).rows

    def diff(c):
        return _detect(c, "SPLIT", stamp.date(), m, cfg.wx_appid, rows)

    with pg.transaction() as c:
        assert ("SPLIT_UNFREEZE", "UFDETAIL", "INSUFFICIENT_EVIDENCE") in diff(c)

    def respond(**kw):
        return PayResult(
            200,
            "{}",
            {
                "transaction_id": tx,
                "out_order_no": out,
                "order_id": "WXUF",
                "state": "FINISHED",
                "receivers": [
                    {
                        "type": "MERCHANT_ID",
                        "account": m,
                        "amount": 991,
                        "result": "SUCCESS",
                        "detail_id": "UFDETAIL",
                        "finish_time": stamp.isoformat(),
                    }
                ],
            },
        )

    monkeypatch.setattr(
        gw,
        "query_profitsharing",
        lambda **kw: PayResult(404, "", {"code": "RESOURCE_NOT_EXISTS"}),
    )
    monkeypatch.setattr(
        gw,
        "query_profitsharing_amounts",
        lambda **kw: PayResult(200, "", {"transaction_id": tx, "unsplit_amount": 991}),
    )
    monkeypatch.setattr(gw, "unfreeze_order", respond)
    job = claim_due_jobs(
        pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="res", clock=clock
    )[0]
    assert execute_residual_unfreeze_job(pg, gw, clock, job)["outcome"] == "UNFROZEN"
    with pg.transaction() as c:
        assert not diff(c)
        i = c.execute(
            "SELECT * FROM profit_sharing_intents WHERE order_id=%s", (o["order_id"],)
        ).fetchone()
        assert (
            i["status"] == "UNFROZEN"
            and i["unfreeze_executed"]
            and not i["receiver_success_at"]
        )
