"""Synthetic channel and real HTTP checks for the final five-item audit."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.hope.auth import issue_promo_entitlement_for_scan
from app.hope.jobs import claim_due_jobs, enqueue_job
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.profit_sharing import (
    execute_refund_job,
    execute_residual_unfreeze_job,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from app.hope.router import create_hope_app
from app.wechat_pay import PayResult, WeChatPayError
from test_hope_final_checkout import fixture  # noqa: F401
from test_hope_review_regressions import _seed_vendor, _wx_paid


def _admin(client, cfg):
    login = client.post("/api/hope/admin/login", headers={"Origin": cfg.public_base_url},
                        json={"password": cfg.admin_password})
    assert login.status_code == 200
    return {"Origin": cfg.public_base_url, "X-CSRF-Token": login.json()["csrf_token"]}


@pytest.mark.parametrize("lane", ["worker", "admin"])
@pytest.mark.parametrize("terminal", ["SUCCESS", "CLOSED"])
def test_residual_same_finality_and_only_releases_proven_hold(fixture, monkeypatch, lane, terminal):
    pg, gw, cfg, clock, buyer, create = fixture
    _seed_vendor(pg, gw, cfg, clock)
    with pg.transaction() as c:
        token, *_ = issue_promo_entitlement_for_scan(
            c, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
            promo_code="RV001_ABCDEFGHJK", now=clock.now_utc())
    order = create(entry_source="DIRECT_SCAN", promo_entitlement_token=token)
    no, order_id = order["out_trade_no"], order["order_id"]
    uf = "UF_" + no
    paid = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=paid)
    with pg.transaction() as c:
        c.execute("""UPDATE profit_sharing_intents SET unfreeze_out_order_no=%s,
            status='CANCELLED',request_dispatched=FALSE,last_error='VERIFIED_WX_CLOSED:SYNTHETIC'
            WHERE order_id=%s""", (uf, order_id))
        task_id = enqueue_job(c, job_type="PROFIT_SHARE_UNFREEZE", dedupe_key="split_unfreeze:" + no,
                              payload={"order_id": order_id}, run_after=clock.now_utc(), now=clock.now_utc())
        if lane == "admin":
            c.execute("UPDATE background_jobs SET status='FAILED' WHERE id=%s", (task_id,))
    appeal = submit_after_sales_appeal(pg, clock, order_out_trade_no=no, appellant_user_id=buyer["id"],
                                      reason_code="REFUND", reason_detail="模拟渠道终态")
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    monkeypatch.setattr(gw, "query_profitsharing_amounts", lambda **kw: PayResult(404, "", {}))
    for name in ("unfreeze_order", "create_refund"):
        monkeypatch.setattr(gw, name, lambda **kw: pytest.fail("this fixture may only query the original"))

    def evidence():
        with pg.transaction() as c:
            return c.execute("""SELECT unfreeze_executed, unfreeze_channel_closed_at,
                merchant_unfreeze_proofs FROM profit_sharing_intents WHERE order_id=%s""", (order_id,)).fetchone()

    detail = {"type":"MERCHANT_ID", "account":cfg.wxpay_mchid, "amount":80,
              "result":terminal, "detail_id":"WX-UF-detail"}
    valid = {"transaction_id":paid["transaction_id"], "out_order_no":uf,
             "order_id":"WX-UF-order", "state":"FINISHED", "receivers":[detail]}
    wrong_scope = {**valid, "appid":"another-app"}
    conflicting = {**valid, "receivers":[detail, {**detail, "result":"CLOSED" if terminal == "SUCCESS" else "SUCCESS"}]}
    invalid = [
        PayResult(404, "", {"code":"RESOURCE_NOT_EXISTS"}),
        PayResult(200, "", wrong_scope),
        PayResult(200, "", {**valid, "mchid":"another-merchant"}),
        PayResult(200, "", {**valid, "out_order_no":"OTHER-UF"}),
        PayResult(200, "", {**valid, "order_id":""}),
        PayResult(200, "", conflicting),
        PayResult(200, "", {**valid, "receivers":[{**detail, "amount":100000}]}),
    ]
    with TestClient(app, base_url=cfg.public_base_url) as client:
        headers = _admin(client,cfg)

        def operate(payload):
            def read(**kwargs):
                assert kwargs == {"transaction_id":paid["transaction_id"], "out_order_no":uf}
                return payload
            monkeypatch.setattr(gw, "query_profitsharing", read)
            if lane == "admin":
                response = client.post(f"/api/hope/admin/orders/{no}/recheck-residual", headers=headers, json={})
                assert response.status_code == 200, response.text
                return response.json()["outcome"]
            claim = claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="fixture", clock=clock)[0]
            return execute_residual_unfreeze_job(pg, gw, clock, claim)["outcome"]

        for payload in invalid:
            assert operate(payload) == ("UNFREEZE_STILL_UNKNOWN" if lane == "admin" else "RETRY")
            assert evidence() == {"unfreeze_executed":False, "unfreeze_channel_closed_at":None, "merchant_unfreeze_proofs":{}}
            r = client.post(f'/api/hope/admin/appeals/{appeal["appeal_no"]}/review', headers=headers,
                            json={"decision":"APPROVE_REFUND", "approved_refund_fen":100})
            assert r.status_code == 409 and "解冻" in r.json()["detail"]
            clock.advance(minutes=30)
            headers = _admin(client,cfg)
        assert operate(PayResult(200, "", valid)) == ("UNFROZEN" if terminal == "SUCCESS" else "UNFREEZE_CLOSED")
        observed = evidence()
        assert observed["unfreeze_executed"] == (terminal == "SUCCESS")
        assert bool(observed["unfreeze_channel_closed_at"]) == (terminal == "CLOSED")
        assert not observed["merchant_unfreeze_proofs"], "absent finish_time is not enough to match a bill"
        if lane == "admin":
            assert operate(PayResult(200, "", valid)) == "ALREADY_RECONCILED"
        else:
            assert not claim_due_jobs(pg, job_types=["PROFIT_SHARE_UNFREEZE"], worker_id="fixture", clock=clock)
        assert evidence() == observed
        result = client.post(f'/api/hope/admin/appeals/{appeal["appeal_no"]}/review', headers=headers,
                             json={"decision":"APPROVE_REFUND", "approved_refund_fen":100})
        assert result.status_code == 200, result.text
        assert result.json()["refund"]["status"] == "PENDING"


@pytest.mark.parametrize("funds_change_before_first_dispatch", [False, True])
def test_historical_unsent_refund_proof_then_explicit_same_number_resume(fixture, monkeypatch, funds_change_before_first_dispatch):
    pg, gw, cfg, clock, buyer, create = fixture
    order = create()
    no, order_id = order["out_trade_no"], order["order_id"]
    proof = _wx_paid(order, cfg, buyer["openid"], clock.now_bj())
    confirm_payment_from_wx_payload(pg, cfg, clock, resource=proof)
    appeal = submit_after_sales_appeal(pg, clock, order_out_trade_no=no, appellant_user_id=buyer["id"],
                                      reason_code="REFUND", reason_detail="模拟历史核准")
    refund = review_appeal_and_decide(pg, gw, cfg, clock, appeal_no=appeal["appeal_no"],
        reviewer_id="fixture", decision="APPROVE_REFUND", approved_refund_fen=200)["refund"]
    ref = refund["out_refund_no"]
    with pg.transaction() as c:
        c.execute("UPDATE orders SET channel_payment_verified=FALSE,first_confirmed_at=NULL WHERE id=%s", (order_id,))
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    sends, refund_queries = [], []

    def action(**kwargs):
        sends.append(kwargs)
        raise WeChatPayError("synthetic timeout", status_code=503, raw_body="", retryable=True)

    def lookup(**kwargs):
        refund_queries.append(kwargs)
        return PayResult(404, "", {"code":"RESOURCE_NOT_EXISTS"})

    monkeypatch.setattr(gw, "create_refund", action)
    monkeypatch.setattr(gw, "query_refund", lookup)
    job = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="fixture", clock=clock)[0]
    assert execute_refund_job(pg, gw, clock, job, cfg=cfg)["outcome"] == "MANUAL_REVIEW"

    def facts():
        with pg.transaction() as c:
            return (c.execute("SELECT id,order_id,requested_fen,status,external_dispatched,last_error FROM refunds WHERE out_refund_no=%s", (ref,)).fetchone(),
                    c.execute("SELECT id,status,payload_json FROM background_jobs WHERE dedupe_key=%s", ("refund:"+ref,)).fetchone())

    original, queued = facts()
    assert original["last_error"]=="REFUND_ORIGINAL_UNVERIFIED" and queued["status"]=="FAILED"
    resume_api = f"/api/hope/admin/refunds/{ref}/resume-original"
    proof_api = f"/api/hope/admin/orders/{no}/verify-original-payment"
    with TestClient(app, base_url=cfg.public_base_url) as client:
        headers = _admin(client,cfg)
        post = lambda url: client.post(url, headers=headers, json={})
        assert client.post(resume_api, json={}).status_code==403
        denied = post(resume_api)
        assert denied.status_code==409 and "实付" in denied.json()["detail"]
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(404,"",{"code":"ORDER_NOT_EXIST"}))
        assert post(proof_api).status_code==409
        assert facts()==(original,queued)
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",proof))
        assert post(proof_api).json()=={"status":"VERIFIED_ORIGINAL"}
        assert facts()==(original,queued) and not sends and not refund_queries
        with pg.transaction() as c:
            c.execute("UPDATE after_sales_appeals SET approved_refund_fen=201 WHERE appeal_no=%s", (appeal["appeal_no"],))
        blocked = post(resume_api)
        assert blocked.status_code==409 and "金额不一致" in blocked.json()["detail"]
        with pg.transaction() as c:
            c.execute("UPDATE after_sales_appeals SET approved_refund_fen=200 WHERE appeal_no=%s", (appeal["appeal_no"],))
        prior = clock.now_utc()
        clock.set(prior+timedelta(days=366))
        headers = _admin(client,cfg)
        blocked = post(resume_api)
        assert blocked.status_code==409 and "微信退款时限" in blocked.json()["detail"]
        clock.set(prior)
        headers = _admin(client,cfg)
        assert facts()==(original,queued) and not sends and not refund_queries
        assert post(resume_api).json()=={"outcome":"QUEUED_ORIGINAL_REFUND"}
        assert post(resume_api).json()=={"outcome":"ALREADY_QUEUED_ORIGINAL_REFUND"}
        assert not sends and not refund_queries
        updated, active = facts()
        assert updated=={**original,"last_error":""}
        assert active=={**queued,"status":"PENDING","payload_json":{**queued["payload_json"],"historical_resume":True}}
        only_job = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="fixture", clock=clock)[0]
        assert only_job.id == job.id
        if funds_change_before_first_dispatch:
            with pg.transaction() as c:
                # Separate, already-settled historical refund consumes capacity after the click.
                c.execute("""INSERT INTO refunds(out_refund_no,order_id,channel,requested_fen,actual_refund_fen,
                   status,requested_at,succeeded_at,created_at,updated_at) VALUES
                   ('EARLIER-FIXTURE',%s,'MANUAL_OFFLINE',%s,%s,'MANUAL_COMPLETED',%s,%s,%s,%s)""",
                   (order_id,order["amount_fen"]-100,order["amount_fen"]-100,prior,prior,prior,prior))
            assert execute_refund_job(pg, gw, clock, only_job, cfg=cfg)["outcome"]=="MANUAL_REVIEW"
            blocked, stopped = facts()
            assert blocked["last_error"]=="HISTORICAL_REFUND_RESUME_REVIEW" and blocked["status"]=="PENDING"
            assert not blocked["external_dispatched"] and not sends and not refund_queries
            assert stopped=={**active,"status":"FAILED"}
            assert post(resume_api).status_code==409
            return
        execute_refund_job(pg, gw, clock, only_job, cfg=cfg)
        assert len(sends)==1 and sends[0]["out_refund_no"]==ref and sends[0]["refund_fen"]==200
        assert post(resume_api).status_code==409
        clock.advance(minutes=10)
        same_job = claim_due_jobs(pg, job_types=["REFUND_EXECUTE"], worker_id="fixture", clock=clock)[0]
        execute_refund_job(pg, gw, clock, same_job, cfg=cfg)
        assert same_job.id == job.id and refund_queries==[{"out_refund_no":ref}] and len(sends)==1
    with pg.transaction() as c:
        assert c.execute("SELECT count(*) AS n FROM refunds WHERE order_id=%s", (order_id,)).fetchone()["n"]==1
        assert c.execute("SELECT count(*) AS n FROM audit_events WHERE event_type='RESUME_UNUSED_REFUND' AND resource_id=%s", (ref,)).fetchone()["n"]==1


def test_historical_code_drilldowns_match_totals_after_pause_revoke_and_replacement(fixture):
    from app.hope.auth import resolve_or_create_user
    from app.hope.codes_ops import apply, change_code, confirm, make_batch

    pg, gw, cfg, clock, _, _ = fixture
    batch = make_batch(pg, clock, request_id="distinct-facts", name="Five actual codes", location="fixture",
                       prefix="TEST", count=5, actor="operator")
    a,b,c,d,e = [row["code"] for row in batch["items"]]
    with pg.transaction() as db:
        sellers = [resolve_or_create_user(db, cfg, openid="fixture-seller-"+str(index), now=clock.now_utc())["id"]
                   for index in range(2)]

    def deliver(code):
        return change_code(pg, clock, code=code, version=1, action="deliver", actor="operator",
                           name="Fixture Seller", delivered_at=clock.now_utc())["version"]

    def bind(code, seller):
        invited = change_code(pg, clock, code=code, version=deliver(code), action="invite", actor="operator")
        application = apply(pg, clock, token=invited["activation_token"], user_id=seller, secret=cfg.app_secret)
        result = confirm(pg, clock, gw, code=code, version=invited["version"], short=application["short_code"],
                         actor="operator", evidence="SYNTHETIC-FIXTURE", secret=cfg.app_secret)
        assert result["state"]=="BOUND"
        return result["version"]

    va, vb = bind(a,sellers[0]), bind(b,sellers[1])
    deliver(c)
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    with TestClient(app, base_url=cfg.public_base_url) as client:
        headers = _admin(client,cfg)

        def list_codes(state=None, **filters):
            params = {} if state is None else {"state":state}
            result=client.get("/api/hope/admin/codes", headers=headers, params={**params,**filters})
            assert result.status_code==200
            return {item["code"] for item in result.json()["items"]}

        def counts():
            result=client.get("/api/hope/admin/metrics", headers=headers)
            assert result.status_code==200, result.text
            return result.json()["funnel"]["promo_codes"]

        def check(name, state, members):
            assert counts()[name] == len(members)
            assert list_codes(state) == members

        check("generated",None,{a,b,c,d,e})
        check("delivered","EVER_DELIVERED",{a,b,c})
        check("ever_bound","EVER_BOUND",{a,b})
        check("available","AVAILABLE",{a,b})
        assert list_codes("DELIVERED")=={c} and list_codes("CREATED")=={d,e}

        change_code(pg, clock, code=a,version=va,action="pause",actor="operator",reason="fixture pause")
        change_code(pg, clock, code=b,version=vb,action="revoke",actor="operator",reason="fixture replacement")
        bind(d,sellers[1])
        check("generated",None,{a,b,c,d,e})
        check("delivered","EVER_DELIVERED",{a,b,c,d})
        check("ever_bound","EVER_BOUND",{a,b,d})
        check("available","AVAILABLE",{d})
        check("paused","PAUSED",{a})
        check("disabled","DISABLED",{b})
        assert list_codes("BOUND")=={d} and list_codes("DELIVERED")=={c} and list_codes("CREATED")=={e}
        assert list_codes("EVER_DELIVERED", batch_id=batch["batch_id"], code=b)=={b}


def test_tradeable_legacy_code_is_not_recorded_as_delivered_but_unissued_batch_code_cannot_sell(fixture):
    from app.hope.codes_ops import make_batch

    pg, gw, cfg, clock, buyer, _ = fixture
    _seed_vendor(pg, gw, cfg, clock)
    old = "RV001_ABCDEFGHJK"
    batch = make_batch(pg, clock, request_id="new-not-delivered", name="New fixture", location="fixture",
                       prefix="NEW", count=1, actor="operator")
    new = batch["items"][0]["code"]
    with pg.transaction() as c:
        original = c.execute("SELECT distributor_id,distributor_openid,bound_at,delivered_at FROM promo_codes WHERE code=%s", (old,)).fetchone()
        assert original["bound_at"] and original["delivered_at"] is None
        # Exercise the historic malformed import shape: a batch row may look
        # bound in storage but cannot issue a real promotion before delivery.
        now=clock.now_utc()
        another = c.execute("""INSERT INTO distributors(openid,display_name,identity_verified,receiver_added,created_at,updated_at)
            VALUES ('fixture-import-seller','另一个已核验摊主',TRUE,TRUE,%s,%s) RETURNING id,openid""", (now,now)).fetchone()
        c.execute("""UPDATE promo_codes SET status='BOUND',distributor_id=%s,distributor_openid=%s,bound_at=%s
            WHERE code=%s""", (another["id"],another["openid"],now,new))
        valid, *_ = issue_promo_entitlement_for_scan(c, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                                                    promo_code=old, now=clock.now_utc())
        ineligible, *_ = issue_promo_entitlement_for_scan(c,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                                                         promo_code=new, now=clock.now_utc())
        assert valid and not ineligible
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as client:
        headers=_admin(client,cfg)
        totals=client.get("/api/hope/admin/codes/metrics",headers=headers).json()
        overview=client.get("/api/hope/admin/metrics",headers=headers).json()["funnel"]["promo_codes"]
        assert totals==overview and totals["generated"]==2 and totals["available"]==1 and totals["delivered"]==0
        def codes(state):
            return client.get("/api/hope/admin/codes",headers=headers,params={"state":state}).json()["items"]
        assert [(item["code"],item["available"],item["delivered_at"]) for item in codes("AVAILABLE")]==[(old,True,None)]
        assert not codes("EVER_DELIVERED")
