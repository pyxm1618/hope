"""Regression cases use only isolated PostgreSQL and an in-memory payment gateway."""

from datetime import datetime, timedelta

import pytest
from tests.pg_test_helper import historical_order, seal_test_buyer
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
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "trade_state": "CLOSED",
            "out_trade_no": o["out_trade_no"],
        },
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
        pg,
        cfg,
        clock,
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "out_trade_no": no,
            "trade_state": "REVOKED",
        },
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
        clock.advance(hours=72)
    if block == "refund":
        with pytest.raises(HTTPException, match="售后"):
            appeal("REFUND")
        # Represent a separately imported pending financial reservation. Leave
        # the actual delivery appeal SUBMITTED so its status check cannot hide
        # a broken refund mutual exclusion. No second appeal can satisfy it.
        with pg.transaction() as c:
            c.execute("""INSERT INTO refunds(out_refund_no,order_id,requested_fen,requested_at,created_at,updated_at)
                      VALUES('FIXTURE-ORIGINAL-REFUND',%s,300,%s,%s,%s)""",
                      (o["order_id"],clock.now_utc(),clock.now_utc(),clock.now_utc()))
            assert c.execute("SELECT status FROM after_sales_appeals WHERE appeal_no=%s",(ap,)).fetchone()["status"] == "SUBMITTED"
    if block != "none":
        def state():
            with pg.transaction() as c:
                return (
                    c.execute("SELECT pay_status,channel_payment_verified,write_deadline_at FROM orders ORDER BY id").fetchall(),
                    c.execute("SELECT appeal_no,status FROM after_sales_appeals ORDER BY id").fetchall(),
                    c.execute("SELECT out_refund_no,requested_fen,status,external_dispatched FROM refunds ORDER BY id").fetchall(),
                    c.execute("SELECT dedupe_key,status FROM background_jobs ORDER BY id").fetchall(),
                )
        before=state()
        message="存在其他交易、交付或售后记录" if block in {"refund","duplicate"} else None
        with pytest.raises(HTTPException, match=message) as halted:
            decide(ap, "FULFILL_ORIGINAL")
        assert halted.value.status_code==409 and state()==before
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
        ] == timedelta(hours=72)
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
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "out_trade_no": o["out_trade_no"],
            "trade_state": "CLOSED",
        },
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
    with pg.transaction() as c:
        assert c.execute("SELECT status,needs_escalation FROM background_jobs WHERE dedupe_key=%s",
                         ("order_expire:"+o["out_trade_no"],)).fetchone()=={"status":"SUCCEEDED","needs_escalation":False}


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
        "finish_time": at.replace(microsecond=120000).isoformat(
            timespec="milliseconds"
        ),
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
        assert s["merchant_unfreeze_proofs"]["split"]["at"].endswith(".120000+00:00")
        for delta in (-1, 1):
            adjacent = {**u, "at": (at + timedelta(seconds=delta)).isoformat()}
            assert ("SPLIT_UNFREEZE", "DL-B", "INSUFFICIENT_EVIDENCE") in compare(
                [adjacent]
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
        # Never infer a residual from the payout or save contradictory gross totals.
        c.execute(
            "UPDATE profit_sharing_intents SET merchant_unfreeze_proofs='{}'::jsonb WHERE id=%s",
            (s["id"],),
        )
        for unproven in [
            {**data, "state": "PROCESSING"},
            {
                **data,
                "receivers": [personal, {**merchant, "amount": row["amount_fen"]}],
            },
        ]:
            unfreeze_evidence.capture(c, row, intent(), unproven)
            assert intent()["merchant_unfreeze_proofs"] == {}
            assert ("SPLIT_UNFREEZE", "DL-B", "INSUFFICIENT_EVIDENCE") in compare(rows)
            assert intent()["status"] == "SUCCESS"
        unfreeze_evidence.capture(c, row, intent(), data)
        assert compare(rows) == {}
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


@pytest.mark.parametrize("path", ["resume", "expiry", "change", "buyer", "notice"])
@pytest.mark.parametrize(
    "identity", ["match", "no_app", "no_mch", "wrong_app", "wrong_mch"]
)
def test_close_evidence_requires_original_identity_in_every_path(
    fixture, monkeypatch, path, identity
):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.orders import expire_and_close_order_job, sync_order_with_wechat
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
    no = o["out_trade_no"]
    data = {
        "trade_state": "REVOKED" if path == "buyer" else "CLOSED",
        "out_trade_no": no,
        "mchid": cfg.wxpay_mchid,
        "appid": cfg.wx_appid,
    }
    if identity == "no_app":
        del data["appid"]
    if identity == "no_mch":
        del data["mchid"]
    if identity == "wrong_app":
        data["appid"] = "wx_other"
    if identity == "wrong_mch":
        data["mchid"] = "999"
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(200, "", data))
    monkeypatch.setattr(
        gw,
        "close_order",
        lambda **kw: pytest.fail("ambiguous terminal query must not close"),
    )
    monkeypatch.setattr(
        gw,
        "create_miniprogram_payment",
        lambda **kw: pytest.fail("terminal query must not prepay"),
    )
    if path == "resume":
        with pg.transaction() as c:
            c.execute(
                "UPDATE orders SET pay_params_json=NULL,prepay_error='PROVIDER_ERROR' WHERE id=%s",
                (o["order_id"],),
            )

    def go():
        if path == "resume":
            return create(entry_source="DIRECT_SCAN", promo_entitlement_token=tok)
        if path == "change":
            return create_order(
                pg,
                gw,
                cfg,
                clock,
                buyer_user_id=b["id"],
                buyer_openid=b["openid"],
                seat_count=3,
                unlock_date_str="2027-12-24",
                checkout_intent="orig",
                agreed_after_sales=True,
                entry_source="DIRECT_SCAN",
                promo_entitlement_token=tok,
            )
        if path == "expiry":
            clock.advance(minutes=16)
            return expire_and_close_order_job(pg, gw, cfg, clock, out_trade_no=no)
        if path == "buyer":
            return sync_order_with_wechat(pg, gw, cfg, clock, out_trade_no=no)
        return confirm_payment_from_wx_payload(pg, cfg, clock, resource=data)

    if path == "expiry":
        assert go() == ("CLOSED" if identity == "match" else "CLOSE_RETRY")
    elif identity != "match" or path == "change":
        with pytest.raises(HTTPException):
            go()
    else:
        assert go()["pay_status"] == "CLOSED"
    with pg.transaction() as c:
        row = c.execute(
            "SELECT pay_status FROM orders WHERE id=%s", (o["order_id"],)
        ).fetchone()
        ent = c.execute(
            "SELECT status,locked_order_id FROM promo_entitlements WHERE token=%s",
            (tok,),
        ).fetchone()
        assert row["pay_status"] == ("CLOSED" if identity == "match" else "UNPAID")
        assert ent["status"] == ("ACTIVE" if identity == "match" else "LOCKED")
        assert ent["locked_order_id"] == (
            None if identity == "match" else o["order_id"]
        )


@pytest.mark.parametrize("drift", ["config", "gateway"])
def test_scope_drift_does_not_query_close_or_issue_cashier(fixture, monkeypatch, drift):
    from dataclasses import replace
    from app.hope.orders import (
        expire_and_close_order_job,
        sync_order_with_wechat,
        retry_failed_close_review,
    )

    pg, gw, cfg, clock, b, create = fixture
    o = create()
    no = o["out_trade_no"]
    with pg.transaction() as c:
        c.execute(
            "UPDATE orders SET pay_params_json=NULL,prepay_error='PROVIDER_ERROR' WHERE id=%s",
            (o["order_id"],),
        )
    changed = replace(cfg.base, wxpay_mchid="999")
    if drift == "config":
        cfg = replace(cfg, base=changed)
    else:
        gw.settings = changed
    for method in ("query_order", "close_order", "create_miniprogram_payment"):
        monkeypatch.setattr(
            gw,
            method,
            lambda **kw: pytest.fail(
                "provider must not be contacted after scope drift"
            ),
        )
    with pytest.raises(HTTPException):
        sync_order_with_wechat(pg, gw, cfg, clock, out_trade_no=no)
    for seats in [2, 3]:
        with pytest.raises(HTTPException):
            create_order(
                pg,
                gw,
                cfg,
                clock,
                buyer_user_id=b["id"],
                buyer_openid=b["openid"],
                seat_count=seats,
                unlock_date_str="2027-12-24",
                checkout_intent="orig",
                agreed_after_sales=True,
                entry_source="ORGANIC",
            )
    clock.advance(minutes=16)
    assert (
        expire_and_close_order_job(pg, gw, cfg, clock, out_trade_no=no) == "CLOSE_RETRY"
    )
    with pg.transaction() as c:
        c.execute(
            "UPDATE background_jobs SET status='FAILED' WHERE job_type='ORDER_EXPIRE_SYNC'"
        )
    if drift == "config":
        with pytest.raises(HTTPException):
            retry_failed_close_review(pg, gw, cfg, clock, no, "test")
    else:
        assert (
            retry_failed_close_review(pg, gw, cfg, clock, no, "test")["status"]
            == "CLOSE_RETRY"
        )
    with pg.transaction() as c:
        assert (
            c.execute(
                "SELECT pay_status FROM orders WHERE id=%s", (o["order_id"],)
            ).fetchone()["pay_status"]
            == "UNPAID"
        )


@pytest.mark.parametrize("case", ["legacy", "callback", "channel"])
def test_retry_requires_original_full_prepay_contract(fixture, monkeypatch, case):
    from dataclasses import replace

    pg, gw, cfg, clock, b, _ = fixture

    def send(**kw):
        raise WeChatPayError(
            "unavailable", status_code=503, raw_body="", retryable=True
        )

    monkeypatch.setattr(gw, "create_miniprogram_payment", send)

    def create():
        return create_order(
            pg,
            gw,
            cfg,
            clock,
            buyer_user_id=b["id"],
            buyer_openid=b["openid"],
            seat_count=2,
            unlock_date_str="2027-12-24",
            checkout_intent="orig",
            agreed_after_sales=True,
            entry_source="ORGANIC",
        )

    with pytest.raises(HTTPException):
        create()
    if case == "legacy":
        with pg.transaction() as c:
            c.execute("UPDATE orders SET prepay_contract_sha256=NULL")
    else:
        base = (
            replace(cfg.base, public_base_url="https://replacement.invalid")
            if case == "callback"
            else replace(
                cfg.base, wx_channel="mini" if cfg.base.wx_channel == "h5" else "h5"
            )
        )
        cfg = replace(cfg, base=base)
        gw.settings = base
    monkeypatch.setattr(
        gw, "query_order", lambda **kw: PayResult(404, "", {"code": "ORDER_NOT_EXIST"})
    )
    monkeypatch.setattr(
        gw,
        "create_miniprogram_payment",
        lambda **kw: pytest.fail("changed request must not be resent"),
    )
    with pytest.raises(HTTPException, match="完整下单参数"):
        create()
    with pg.transaction() as c:
        assert list(c.execute("SELECT pay_status FROM orders").fetchone().values()) == [
            "UNPAID"
        ]


@pytest.mark.parametrize("path", ["buyer", "resume", "expiry"])
def test_wrong_scope_success_query_does_not_consume_promo(fixture, monkeypatch, path):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.orders import sync_order_with_wechat, expire_and_close_order_job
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
    no = o["out_trade_no"]
    d = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    d["appid"] = "another_app"
    monkeypatch.setattr(gw, "query_order", lambda **kw: PayResult(200, "", d))
    monkeypatch.setattr(
        gw,
        "close_order",
        lambda **kw: pytest.fail("wrong-scope receipt cannot prompt close"),
    )
    if path == "expiry":
        clock.advance(minutes=16)
        assert (
            expire_and_close_order_job(pg, gw, cfg, clock, out_trade_no=no)
            == "CLOSE_RETRY"
        )
    else:
        with pytest.raises(HTTPException):
            if path == "buyer":
                sync_order_with_wechat(pg, gw, cfg, clock, out_trade_no=no)
            else:
                with pg.transaction() as c:
                    c.execute(
                        "UPDATE orders SET pay_params_json=NULL,prepay_error='PROVIDER_ERROR' WHERE id=%s",
                        (o["order_id"],),
                    )
                create(entry_source="DIRECT_SCAN", promo_entitlement_token=tok)
    with pg.transaction() as c:
        assert (
            c.execute(
                "SELECT pay_status FROM orders WHERE id=%s", (o["order_id"],)
            ).fetchone()["pay_status"]
            == "UNPAID"
        )
        e = c.execute(
            "SELECT status,locked_order_id FROM promo_entitlements WHERE token=%s",
            (tok,),
        ).fetchone()
        assert e == {"status": "LOCKED", "locked_order_id": o["order_id"]}


def test_development_mock_accepts_matching_empty_identity_but_live_cannot(fixture):
    from dataclasses import replace
    from app.hope.orders import _require_frozen_channel

    pg, gw, cfg, clock, b, create = fixture
    empty = {"payment_appid": "", "payment_mchid": ""}
    settings = replace(cfg.base, wx_appid="", wxpay_mchid="", mock_mode=True)
    gw.settings = settings
    _require_frozen_channel(replace(cfg, base=settings), empty, gw)
    with pytest.raises(HTTPException):
        _require_frozen_channel(
            replace(cfg, base=replace(settings, mock_mode=False)), empty, gw
        )


def test_unverified_paid_anomaly_cannot_schedule_provider_refund(fixture):
    from app.hope.profit_sharing import (
        review_appeal_and_decide,
        submit_after_sales_appeal,
    )

    pg, gw, cfg, clock, b, create = fixture
    o = create()
    p = _wx_paid(o, cfg, b["openid"], clock.now_bj())
    p["payer"] = {"openid": "different-fixture-buyer"}
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=p)

    def appeal(evidence=None):
        return submit_after_sales_appeal(
            pg,
            clock,
            order_out_trade_no=o["out_trade_no"],
            appellant_user_id=b["id"],
            reason_code="OTHER",
            reason_detail="核实",
            evidence=evidence,
        )

    for evidence in (["a"] * 9, ["a" * 501]):
        with pytest.raises(HTTPException) as too_large:
            appeal(evidence)
        assert too_large.value.status_code == 422
    ap = appeal()
    assert appeal(["补充资料"])["appeal_no"] == ap["appeal_no"]
    with pytest.raises(HTTPException, match="实付"):
        review_appeal_and_decide(
            pg,
            gw,
            cfg,
            clock,
            appeal_no=ap["appeal_no"],
            reviewer_id="admin",
            decision="APPROVE_REFUND",
        )
    with pg.transaction() as c:
        assert (
            c.execute("SELECT COUNT(*) AS n FROM after_sales_appeals").fetchone()["n"]
            == 1
        )
        assert not c.execute("SELECT id FROM refunds").fetchone()


def test_gift_code_attempt_limit_is_committed_and_redisplay_stays_authorized(fixture):
    from app.hope.experiences import (
        seal_gifted_wish,
        apply_for_gift_claim,
        confirm_gift_claim,
    )

    pg, gw, cfg, clock, b, create = fixture
    o = historical_order(pg, create())
    result = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(o, cfg, b["openid"], clock.now_bj())
    )
    with pg.transaction() as c:
        recipient = resolve_or_create_user(
            c, cfg, openid="gift-code-recipient", now=clock.now_utc()
        )
        seat = c.execute(
            "SELECT id FROM seats WHERE experience_id=%s AND role='COMPANION'",
            (result["experience_id"],),
        ).fetchone()
    gift = seal_gifted_wish(
        pg,
        cfg.build_cipher(),
        clock,
        buyer_user_id=b["id"],
        seat_id=seat["id"],
        author_display_name="我",
        recipient_label="朋友",
        buyer_private_memo="",
        body="测试礼物",
    )

    def apply():
        return apply_for_gift_claim(
            pg, clock, card_token=gift["card_token"], applicant_user_id=recipient["id"]
        )

    def verify(receipt, code):
        return confirm_gift_claim(
            pg,
            clock,
            buyer_user_id=b["id"],
            claim_request_id=receipt["claim_request_id"],
            verify_code=code,
        )

    first = apply()
    assert apply()["verify_code"] == first["verify_code"]
    with pg.transaction() as c:
        raw = c.execute(
            "SELECT verify_code,verify_code_encrypted FROM gift_claim_requests"
        ).fetchone()
        assert raw["verify_code"].startswith("v1:")
        assert (
            first["verify_code"] != raw["verify_code"]
            and first["verify_code"] != raw["verify_code_encrypted"]
        )
    for n in range(1, 6):
        with pytest.raises(HTTPException) as denied:
            verify(first, "wrong")
        assert denied.value.status_code == (400 if n < 5 else 429)
    with pg.transaction() as c:
        r = c.execute(
            "SELECT status,failed_attempts,verify_code,verify_code_encrypted FROM gift_claim_requests"
        ).fetchone()
        assert r == {
            "status": "INVALIDATED",
            "failed_attempts": 5,
            "verify_code": "",
            "verify_code_encrypted": "",
        }
    with pytest.raises(HTTPException):
        verify(first, first["verify_code"])
    second = apply()
    assert second["claim_request_id"] != first["claim_request_id"]
    assert verify(second, second["verify_code"])["recipient_user_id"] == recipient["id"]


def test_current_browser_session_can_be_logged_out_and_not_reused(fixture):
    from fastapi.testclient import TestClient
    from app.hope.router import create_hope_app

    pg, gw, cfg, clock, _, _ = fixture
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    with TestClient(app) as first, TestClient(app) as separate:
        for browser in (first, separate):
            assert (
                browser.get(
                    "/h5",
                    params={"mock_openid": "two-session-user"},
                    follow_redirects=True,
                ).status_code
                == 200
            )
        assert first.get("/api/hope/session").status_code == 200
        token = first.cookies.get("hope_v1_session")
        csrf = first.get("/api/hope/session").json()["csrf"]
        assert (
            first.post(
                "/api/hope/session/logout", headers={"X-Hope-CSRF": csrf}
            ).status_code
            == 200
        )
        first.cookies.set("hope_v1_session", token)
        assert first.get("/api/hope/session").status_code == 401
        assert separate.get("/api/hope/session").status_code == 200


def test_old_unstarted_refund_converts_without_creating_new_reservation(
    fixture, monkeypatch
):
    from app.hope.jobs import claim_due_jobs
    from app.hope.profit_sharing import (
        execute_refund_job,
        review_appeal_and_decide,
        submit_after_sales_appeal,
    )

    pg, gw, cfg, clock, b, create = fixture
    o = create()
    confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(o, cfg, b["openid"], clock.now_bj())
    )
    ap = submit_after_sales_appeal(
        pg,
        clock,
        order_out_trade_no=o["out_trade_no"],
        appellant_user_id=b["id"],
        reason_code="OTHER",
        reason_detail="退款",
    )
    ref = review_appeal_and_decide(
        pg,
        gw,
        cfg,
        clock,
        appeal_no=ap["appeal_no"],
        reviewer_id="operator",
        decision="APPROVE_REFUND",
    )["refund"]
    clock.advance(days=366)
    for method in ("query_refund", "create_refund"):
        monkeypatch.setattr(
            gw,
            method,
            lambda **kw: pytest.fail("undispatched old refund must not touch provider"),
        )
    job = claim_due_jobs(
        pg, job_types=["REFUND_EXECUTE"], worker_id="fixture", clock=clock
    )[0]
    assert (
        execute_refund_job(pg, gw, clock, job, cfg=cfg)["outcome"]
        == "MANUAL_CHANNEL_REQUIRED"
    )
    with pg.transaction() as c:
        rows = c.execute(
            "SELECT out_refund_no,channel,external_dispatched,status FROM refunds"
        ).fetchall()
        assert rows == [
            {
                "out_refund_no": ref["out_refund_no"],
                "channel": "MANUAL_OFFLINE",
                "external_dispatched": False,
                "status": "PENDING",
            }
        ]


def test_api_only_operator_close_uses_api_pool(fixture, monkeypatch):
    from fastapi.testclient import TestClient
    from app.hope import router

    pg, gw, cfg, clock, b, create = fixture
    order = create()
    clock.advance(minutes=16)
    with pg.transaction() as c:
        c.execute(
            "UPDATE background_jobs SET status='FAILED' WHERE job_type='ORDER_EXPIRE_SYNC'"
        )
    original_cls = router.PgDatabase

    def api_only(*args, **kwargs):
        kwargs["role"] = "api"
        return original_cls(*args, **kwargs)

    monkeypatch.setattr(router, "PgDatabase", api_only)
    app = router.create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    assert app.state.hope_pg.worker_pool is None
    with TestClient(app, base_url=cfg.public_base_url) as client:
        login = client.post(
            "/api/hope/admin/login",
            headers={"Origin": cfg.public_base_url},
            json={"password": cfg.admin_password},
        )
        auth = {
            "Origin": cfg.public_base_url,
            "X-CSRF-Token": login.json()["csrf_token"],
        }
        close = client.post(
            f"/api/hope/admin/orders/{order['out_trade_no']}/recheck-close",
            headers=auth,
            json={},
        )
        assert close.status_code == 200
        assert close.json()["status"] == "CLOSED"


def test_exhausted_residual_query_precedes_same_reserved_refund(fixture, monkeypatch):
    from app.hope.auth import issue_promo_entitlement_for_scan
    from app.hope.jobs import enqueue_job
    from app.hope.profit_sharing import (
        review_appeal_and_decide,
        submit_after_sales_appeal,
        resume_original_refund,
        recheck_exhausted_residual_unfreeze,
    )
    from test_hope_review_regressions import _seed_vendor

    pg, gw, cfg, clock, b, create = fixture
    _seed_vendor(pg, gw, cfg, clock)
    with pg.transaction() as c:
        token, *_ = issue_promo_entitlement_for_scan(
            c,
            buyer_user_id=b["id"],
            buyer_openid=b["openid"],
            promo_code="RV001_ABCDEFGHJK",
            now=clock.now_utc(),
        )
    order = create(entry_source="DIRECT_SCAN", promo_entitlement_token=token)
    no = order["out_trade_no"]
    uf = "UF_" + no
    paid = _wx_paid(order, cfg, b["openid"], clock.now_bj())
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
    ap = submit_after_sales_appeal(
        pg,
        clock,
        order_out_trade_no=no,
        appellant_user_id=b["id"],
        reason_code="OTHER",
        reason_detail="退款",
    )
    ref = review_appeal_and_decide(
        pg,
        gw,
        cfg,
        clock,
        appeal_no=ap["appeal_no"],
        reviewer_id="ops",
        decision="APPROVE_REFUND",
    )["refund"]["out_refund_no"]
    with pg.transaction() as c:
        c.execute(
            "UPDATE profit_sharing_intents SET unfreeze_out_order_no=%s WHERE order_id=%s",
            (uf, order["order_id"]),
        )
        c.execute(
            "UPDATE refunds SET last_error='REFUND_WAITING_FOR_UNFREEZE' WHERE out_refund_no=%s",
            (ref,),
        )
        enqueue_job(
            c,
            job_type="PROFIT_SHARE_UNFREEZE",
            dedupe_key="split_unfreeze:" + no,
            payload={"order_id": order["order_id"]},
            run_after=clock.now_utc(),
            now=clock.now_utc(),
        )
        c.execute(
            """UPDATE background_jobs SET status='FAILED',
            last_error=CASE WHEN job_type='REFUND_EXECUTE' THEN 'REFUND_WAITING_FOR_UNFREEZE' ELSE last_error END
            WHERE job_type IN ('PROFIT_SHARE_UNFREEZE','REFUND_EXECUTE')"""
        )
    for method in ("query_profitsharing_amounts", "unfreeze_order", "create_refund"):
        monkeypatch.setattr(
            gw,
            method,
            lambda **kwargs: pytest.fail("operator must only query same original UF"),
        )

    def resume():
        return resume_original_refund(
            pg, gw, cfg, clock, out_refund_no=ref, operator_id="fixture"
        )

    def query():
        return recheck_exhausted_residual_unfreeze(
            pg, gw, cfg, clock, out_trade_no=no, operator_id="fixture"
        )

    with pytest.raises(HTTPException, match="解冻"):
        resume()
    good = {
        "transaction_id": paid["transaction_id"],
        "out_order_no": uf,
        "state": "FINISHED",
        "order_id": "WXUF-A",
        "receivers": [
            {
                "type": "MERCHANT_ID",
                "account": cfg.wxpay_mchid,
                "amount": 100,
                "result": "CLOSED",
                "detail_id": "WX-DR",
            }
        ],
    }
    for response in [
        PayResult(404, "", {}),
        PayResult(200, "", {**good, "mchid": "other-merchant"}),
        PayResult(200, "", {**good, "out_order_no": "other-order"}),
    ]:
        monkeypatch.setattr(gw, "query_profitsharing", lambda **kw: response)
        assert query()["outcome"] == "UNFREEZE_STILL_UNKNOWN"
        with pytest.raises(HTTPException, match="解冻"):
            resume()
        clock.advance(seconds=31)

    def same_original(**kw):
        assert kw == {"transaction_id": paid["transaction_id"], "out_order_no": uf}
        return PayResult(200, "{}", good)

    monkeypatch.setattr(gw, "query_profitsharing", same_original)
    assert query()["outcome"] == "UNFREEZE_CLOSED"
    assert resume()["outcome"] == "QUEUED_ORIGINAL_REFUND"
    with pg.transaction() as c:
        assert c.execute(
            "SELECT out_refund_no,external_dispatched FROM refunds"
        ).fetchall() == [{"out_refund_no": ref, "external_dispatched": False}]
        assert (
            c.execute(
                "SELECT status FROM background_jobs WHERE dedupe_key=%s",
                ("refund:" + ref,),
            ).fetchone()["status"]
            == "PENDING"
        )


@pytest.mark.parametrize("state", ["CANCELLED", "SENDING", "SENT"])
def test_refused_sms_resubscription_never_burns_new_code(fixture, state):
    from app.hope.sms import SmsReminderService, MockSmsProvider

    pg, gw, cfg, clock, b, create = fixture
    order = create()
    paid = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(order, cfg, b["openid"], clock.now_bj())
    )
    seal_test_buyer(pg, cfg, clock, b["id"], paid["experience_id"])
    provider = MockSmsProvider()
    service = SmsReminderService(pg, cfg.build_cipher(), cfg, clock, provider=provider)
    phone = "13811112222"
    exp = paid["experience_id"]
    uid = b["id"]
    first = service.request_verification_code(
        user_id=uid, phone=phone, experience_id=exp
    )
    code = provider.sent_codes[phone]

    def confirm(value):
        return service.subscribe_unlock_reminder(
            user_id=uid, experience_id=exp, phone=phone, code=value
        )

    assert confirm(code)["status"] == "ACTIVE"
    assert confirm(code)["idempotent"] is True
    clock.advance(minutes=2)
    second = service.request_verification_code(
        user_id=uid, phone=phone, experience_id=exp
    )
    assert first["verification_id"] != second["verification_id"]
    with pg.transaction() as c:
        c.execute(
            "UPDATE sms_subscriptions SET status=%s,send_started_at=%s",
            (state, clock.now_utc()),
        )
    with pytest.raises(HTTPException, match="未使用"):
        confirm(provider.sent_codes[phone])
    with pg.transaction() as c:
        assert (
            c.execute(
                "SELECT verified_at FROM sms_verifications WHERE id=%s",
                (second["verification_id"],),
            ).fetchone()["verified_at"]
            is None
        )
        assert (
            c.execute("SELECT status FROM sms_subscriptions").fetchone()["status"]
            == state
        )
    assert not provider.sent_reminders


@pytest.mark.parametrize("stage", ["fallback", "tone"])
def test_ai_after_privacy_delete_never_returns_or_rewrites_old_content(fixture, stage):
    from app.hope.ai_guide import AIGuideService, AIProviderError, MockAIGuideProvider
    from app.hope.experiences import (
        get_or_init_draft,
        save_wish_draft,
        delete_own_private_content,
    )

    pg, gw, cfg, clock, b, create = fixture
    order = historical_order(pg, create())
    paid = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(order, cfg, b["openid"], clock.now_bj())
    )
    with pg.transaction() as c:
        seat = c.execute(
            "SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'",
            (paid["experience_id"],),
        ).fetchone()["id"]
    cipher = cfg.build_cipher()
    d = get_or_init_draft(pg, cipher, clock, user_id=b["id"], seat_id=seat)
    private = "仅供测试的删除前正文"

    def delete():
        delete_own_private_content(pg, clock, user_id=b["id"], impact_acknowledged=True)

    class DeletingProvider(MockAIGuideProvider):
        def next_step(self, **kwargs):
            delete()
            raise AIProviderError(
                "MODEL_UNAVAILABLE", "synthetic unavailable", retryable=False
            )

        def rewrite_tone(self, **kwargs):
            delete()
            return super().rewrite_tone(**kwargs)

    guide = AIGuideService(pg, cipher, cfg, clock, provider=DeletingProvider())
    with pytest.raises(HTTPException) as stopped:
        if stage == "fallback":
            guide.submit_turn(
                user_id=b["id"],
                seat_id=seat,
                request_id="protected-guide",
                user_input=private,
                observed_draft_version=d["draft_version"],
                observed_step=0,
            )
        else:
            saved = save_wish_draft(
                pg,
                cipher,
                clock,
                user_id=b["id"],
                seat_id=seat,
                wish_text=private,
                expected_draft_version=d["draft_version"],
            )
            guide.switch_tone_once(
                user_id=b["id"],
                seat_id=seat,
                target_tone="gentle",
                request_id="protected-tone",
                observed_draft_version=saved["draft_version"],
            )
    assert stopped.value.status_code in (403, 409) and private not in str(
        stopped.value.detail
    )
    with pg.transaction() as c:
        assert not c.execute(
            "SELECT 1 FROM ai_turns WHERE seat_id=%s AND content_encrypted<>''", (seat,)
        ).fetchone()
        draft = c.execute(
            "SELECT status,current_wish_encrypted FROM wish_drafts WHERE seat_id=%s",
            (seat,),
        ).fetchone()
        assert draft == {"status": "EXPIRED_PURGED", "current_wish_encrypted": ""}


@pytest.mark.parametrize("transition", ["holder-changed", "seat-expired"])
def test_ai_fallback_requires_the_current_claim_when_channel_result_is_late(fixture, transition):
    from app.hope.ai_guide import AIGuideService, AIProviderError, MockAIGuideProvider
    from app.hope.experiences import confirm_claim_invite, create_self_write_invite, get_or_init_draft

    pg, gw, cfg, clock, buyer, create = fixture
    paid = confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(create(), cfg, buyer["openid"], clock.now_bj())
    )
    with pg.transaction() as conn:
        seat_id = conn.execute(
            "SELECT id FROM seats WHERE experience_id=%s AND role='COMPANION'",
            (paid["experience_id"],),
        ).fetchone()["id"]
        old, new = [
            resolve_or_create_user(conn, cfg, openid=name, now=clock.now_utc())["id"]
            for name in ("initial-synthetic-companion", "later-synthetic-companion")
        ]
    cipher = cfg.build_cipher()
    invite = create_self_write_invite(
        pg, cipher, clock, buyer_user_id=buyer["id"], seat_id=seat_id, sender_display_name="合成赠送者",
        recipient_label="朋友", attached_note_body="愿你平安", confirmed_explicitly=True, expected_seat_version=1
    )
    confirm_claim_invite(pg, cipher, clock, token=invite["token"], claimer_user_id=old)
    draft = get_or_init_draft(pg, cipher, clock, user_id=old, seat_id=seat_id)

    class TransitioningProvider(MockAIGuideProvider):
        def next_step(self, **kwargs):
            # Model the late return using a synthetic seat transition without changing
            # the stored draft; fallback must respect the current claim independently.
            with pg.transaction() as conn:
                if transition == "holder-changed":
                    conn.execute("UPDATE seats SET holder_user_id=%s WHERE id=%s", (new, seat_id))
                else:
                    conn.execute("UPDATE seats SET status='EXPIRED' WHERE id=%s", (seat_id,))
            raise AIProviderError("MODEL_UNAVAILABLE", "synthetic unavailable", retryable=False)

    service = AIGuideService(pg, cipher, cfg, clock, provider=TransitioningProvider())
    with pytest.raises(HTTPException) as prevented:
        service.submit_turn(user_id=old, seat_id=seat_id, request_id="late-fallback",
                            user_input="合成草稿内容", observed_draft_version=draft["draft_version"], observed_step=0)
    assert prevented.value.status_code == 403
    assert "合成草稿内容" not in str(prevented.value.detail)
    with pg.transaction() as conn:
        retained = conn.execute("SELECT owner_user_id,draft_version,status FROM wish_drafts WHERE seat_id=%s", (seat_id,)).fetchone()
        assert retained["owner_user_id"] == old and retained["status"] == "EDITING"


@pytest.mark.parametrize("open_state", ["APPROVED_REFUND", "MANUAL_CHANNEL_REQUIRED"])
def test_direct_h5_appeal_keeps_one_receipt_until_the_original_is_terminal(fixture, open_state):
    from fastapi.testclient import TestClient
    from app.hope.router import create_hope_app

    pg, gw, cfg, clock, buyer, create = fixture
    order = create()
    confirm_payment_from_wx_payload(
        pg, cfg, clock, resource=_wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    )
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    with TestClient(app) as browser:
        assert browser.get("/h5", params={"mock_openid": buyer["openid"]}).status_code == 200
        csrf = browser.get("/api/hope/session").json()["csrf"]

        def submit(detail):
            response = browser.post(f"/api/hope/orders/{order['out_trade_no']}/appeals",
                                    headers={"X-Hope-CSRF":csrf},
                                    json={"reason_code":"OTHER","reason_detail":detail})
            assert response.status_code == 200
            return response.json()

        original = submit("模拟售后问题")
        with pg.transaction() as conn:
            conn.execute("UPDATE after_sales_appeals SET status=%s WHERE appeal_no=%s", (open_state,original["appeal_no"]))
        replay = submit("仍在处理，查看原单")
        assert (replay["appeal_no"], replay["status"]) == (original["appeal_no"], open_state)
        with pg.transaction() as conn:
            assert conn.execute("SELECT count(*) AS n FROM after_sales_appeals").fetchone()["n"] == 1
            conn.execute("UPDATE after_sales_appeals SET status='COMPLETED' WHERE appeal_no=%s", (original["appeal_no"],))
        follow_up = submit("结单后出现了新问题")
        assert follow_up["appeal_no"] != original["appeal_no"] and follow_up["status"] == "SUBMITTED"
        with pg.transaction() as conn:
            assert conn.execute("SELECT count(*) AS n FROM after_sales_appeals").fetchone()["n"] == 2
            assert not conn.execute("SELECT id FROM refunds").fetchone()
