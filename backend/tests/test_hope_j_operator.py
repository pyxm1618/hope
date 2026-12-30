"""Real Chromium on a local FastAPI server; all orders and identities are synthetic."""
import os
from contextlib import contextmanager

import pytest

from app.hope.bill_jobs import run_operational_alert_scan
from tests import test_hope_ops_acceptance as fixture
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to use Chromium")
def test_real_operator_j_workbench(monkeypatch):
    @contextmanager
    def acceptance_environment(start):
        with local_browser_server() as (clock, run_case):
            clock.set(start)
            state = run_case.app.state
            # Reuse the acceptance fixture's source-of-truth finance assertions
            # and exact two-day local database, without exposing fixture APIs.
            yield state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock
            run_operational_alert_scan(state.hope_pg, state.hope_cfg, clock)
            run_case("hope_j_operator.cjs", HOPE_OPS_PASS=state.hope_cfg.admin_password)

    monkeypatch.setattr(fixture, "_env", acceptance_environment)
    fixture.test_operations_acceptance_document_example()


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to use Chromium")
def test_real_operator_code_inventory_scope_and_trade_period(monkeypatch):
    from datetime import datetime, timedelta

    from app.hope.auth import issue_promo_entitlement_for_scan, resolve_or_create_user
    from app.hope.clock import BJ_TZ
    from app.hope.codes_ops import apply, change_code, confirm, make_batch
    from app.hope.orders import confirm_payment_from_wx_payload, create_order
    from app.hope.jobs import claim_due_jobs
    from app.hope.profit_sharing import execute_refund_job, review_appeal_and_decide, submit_after_sales_appeal
    from app.wechat_pay import PayResult

    with local_browser_server(ai_day_attempt_budget=5 * 2 * 52) as (clock, run_case):
        clock.set(datetime(2026,12,25,11,tzinfo=BJ_TZ))
        state = run_case.app.state
        pg, gw, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        a=make_batch(pg,clock,request_id="chrome-scope-a",name="A-批次",location="",prefix="SCOPEA",count=1,actor="fixture")
        b=make_batch(pg,clock,request_id="chrome-scope-b",name="B-批次",location="",prefix="SCOPEB",count=2,actor="fixture")
        code=a["items"][0]["code"]
        with pg.transaction() as c:
            seller=resolve_or_create_user(c,cfg,openid="scope-vendor",now=clock.now_utc())
        delivery=change_code(pg,clock,code=code,version=1,action="deliver",actor="fixture",name="A-摊位",
                             delivered_at=clock.now_utc()-timedelta(days=1))
        invitation=change_code(pg,clock,code=code,version=delivery["version"],action="invite",actor="fixture")
        applied=apply(pg,clock,token=invitation["activation_token"],user_id=seller["id"],secret=cfg.app_secret)
        assert confirm(pg,clock,gw,code=code,version=invitation["version"],short=applied["short_code"],actor="fixture",
                       evidence="SYNTHETIC-SCOPE",secret=cfg.app_secret)["state"]=="BOUND"
        with pg.transaction() as c:
            vendor=c.execute("SELECT id FROM distributors WHERE openid=%s", (seller["openid"],)).fetchone()["id"]
        def order(label, *, promoted=False, paid=True):
            from app.hope.clock import anniversary
            buyer=f"scope-fixture-{label}"
            with pg.transaction() as c:
                user=resolve_or_create_user(c,cfg,openid=buyer,now=clock.now_utc())
                token=(issue_promo_entitlement_for_scan(c,buyer_user_id=user["id"],
                    buyer_openid=buyer,promo_code=code,now=clock.now_utc())[0] if promoted else "")
            original=create_order(pg,gw,cfg,clock,buyer_user_id=user["id"],buyer_openid=buyer,seat_count=2,
                unlock_date_str=anniversary(clock.now_utc()).isoformat(),checkout_intent="scope-fixture-"+label,agreed_after_sales=True,
                entry_source="DIRECT_SCAN" if promoted else "ORGANIC",promo_entitlement_token=token,
                quote_day=clock.today_bj().isoformat())
            if paid:
                fact=fixture._wx_paid_payload(original,cfg,buyer,clock.now_bj())
                assert confirm_payment_from_wx_payload(pg,cfg,clock,resource=fact)["pay_status"]=="PAID"
            else:
                with pg.transaction() as c:
                    c.execute("UPDATE orders SET pay_status='ANOMALY_REVIEW' WHERE id=%s",(original["order_id"],))
            with pg.transaction() as c:
                ref=c.execute("SELECT vendor_case_ref FROM orders WHERE id=%s",(original["order_id"],)).fetchone()["vendor_case_ref"]
            return original,user["id"],str(ref)

        _,_,verified_ref=order("verified",promoted=True)
        _,_,anomaly_ref=order("anomaly",promoted=True,paid=False)
        pending,owner,_=order("appeal")
        pending_appeal=submit_after_sales_appeal(pg,clock,order_out_trade_no=pending["out_trade_no"],appellant_user_id=owner,
                    reason_code="DUPLICATE_CHARGE",reason_detail="模拟申诉原因")
        def historical_refund(label,amount):
            original,owner,_=order(label)
            appeal=submit_after_sales_appeal(pg,clock,order_out_trade_no=original["out_trade_no"],appellant_user_id=owner,
                        reason_code="DUPLICATE_CHARGE",reason_detail="模拟退款原因")
            approved=review_appeal_and_decide(pg,gw,cfg,clock,appeal_no=appeal["appeal_no"],reviewer_id="fixture",
                        decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对",approved_refund_fen=amount)
            with pg.transaction() as c:
                c.execute("UPDATE orders SET channel_payment_verified=FALSE WHERE id=%s",(original["order_id"],))
            return original,approved["refund"]["out_refund_no"]

        refundable,refund_no=historical_refund("refund",420)
        report_original,report_refund=historical_refund("report-refund",520)
        writes,queries=[],[]
        def stop_money(**kw):
            writes.append(kw)
            pytest.fail("the original-payment proof flow must not call the refund gateway")
        monkeypatch.setattr(gw,"create_refund",stop_money)
        monkeypatch.setattr(gw,"query_refund",stop_money)
        jobs=claim_due_jobs(pg,job_types=["REFUND_EXECUTE"],worker_id="fixture",clock=clock)
        assert len(jobs)==2
        for job in jobs:
            assert execute_refund_job(pg,gw,clock,job,cfg=cfg)["outcome"]=="MANUAL_REVIEW"
        proofs={o["out_trade_no"]:fixture._wx_paid_payload(o,cfg,"scope-fixture-"+key,clock.now_bj())
                for o,key in ((refundable,"refund"),(report_original,"report-refund"))}
        def query_original(*,out_trade_no):
            queries.append(out_trade_no)
            if out_trade_no==refundable["out_trade_no"] and queries.count(out_trade_no)<=2:
                return PayResult(404,"",{"code":"ORDER_NOT_EXIST"})
            return PayResult(200,"",proofs[out_trade_no])
        monkeypatch.setattr(gw,"query_order",query_original)
        run_case("hope_operator_code_scope.cjs", HOPE_OPS_PASS=cfg.admin_password,
                 HOPE_CODES_VERIFIED=verified_ref,HOPE_CODES_ANOMALY=anomaly_ref,
                 HOPE_QUEUE_APPEAL=pending_appeal["appeal_no"],HOPE_QUEUE_REFUND=refund_no,HOPE_QUEUE_ORDER=refundable["out_trade_no"],HOPE_REPORT_ORDER=report_original["out_trade_no"],
                 HOPE_CODES_A=code, HOPE_CODES_B1=b["items"][0]["code"], HOPE_CODES_B2=b["items"][1]["code"],
                 HOPE_CODES_VENDOR=str(vendor), HOPE_CODES_BATCH_A=str(a["batch_id"]))
        assert queries==[refundable["out_trade_no"]]*3+[report_original["out_trade_no"]] and writes==[]
        with pg.transaction() as c:
            for number,amount in ((refund_no,420),(report_refund,520)):
                assert c.execute("""SELECT o.channel_payment_verified,r.requested_fen,r.external_dispatched,r.status,f.status AS job_status
                    FROM refunds r JOIN orders o ON o.id=r.order_id
                    JOIN background_jobs f ON f.dedupe_key='refund:'||r.out_refund_no WHERE r.out_refund_no=%s""",
                    (number,)).fetchone()=={"channel_payment_verified":True,"requested_fen":amount,
                        "external_dispatched":False,"status":"PENDING","job_status":"FAILED"}


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to use Chromium")
def test_operator_recovers_same_dispatched_receiver_when_invite_expired(monkeypatch):
    from app.hope.auth import resolve_or_create_user
    from app.hope import codes_ops as op
    from app.wechat_pay import PayResult
    with local_browser_server() as (clock, run_case):
        state=run_case.app.state
        pg,gw,cfg=state.hope_pg,state.hope_pay_gw,state.hope_cfg
        code=op.make_batch(pg,clock,request_id='ui-original-recheck',name='现场',location='',prefix='UI',count=1,actor='fixture')['items'][0]['code']
        with pg.transaction() as c:
            seller=resolve_or_create_user(c,cfg,openid='isolated-ui-seller',now=clock.now_utc())
        d=op.change_code(pg,clock,code=code,version=1,action='deliver',actor='fixture',name='测试',delivered_at=clock.now_utc())
        i=op.change_code(pg,clock,code=code,version=d['version'],action='invite',actor='fixture')
        short=op.apply(pg,clock,token=i['activation_token'],user_id=seller['id'],secret=cfg.app_secret)['short_code']
        with monkeypatch.context() as m:
            m.setattr(gw,'add_profitsharing_receiver',lambda **_: PayResult(503,'',{}))
            assert op.confirm(pg,clock,gw,code=code,version=i['version'],short=short,actor='fixture',evidence='original-check',secret=cfg.app_secret)['state']=='UNKNOWN'
        del short
        clock.advance(seconds=901)
        run_case("hope_operator_original_registration.cjs",HOPE_OPS_PASS=cfg.admin_password)
        row=op.inventory(pg,clock,batch_id=None,code=code,offset=0,limit=1)[0]
        assert row['available'] and row['status']=='BOUND' and row['original_registration_id'] is None
