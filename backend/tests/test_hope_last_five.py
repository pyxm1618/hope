"""Synthetic channel and real HTTP checks for the final five-item audit."""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time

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
                            json={"decision":"APPROVE_REFUND", "approved_refund_fen":100, "refund_basis":"CONTRACTUAL",
                                  "reason":"核实原单部分退","remaining_fen":1000,"split_state":"CANCELLED"})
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
        facts = client.get(f"/api/hope/admin/desk/orders/{no}").json()
        result = client.post(f'/api/hope/admin/appeals/{appeal["appeal_no"]}/review', headers=headers,
                             json={"decision":"APPROVE_REFUND", "approved_refund_fen":100, "refund_basis":"CONTRACTUAL",
                                   "reason":"核实原单部分退","remaining_fen":facts["remaining_fen"],"split_state":facts["split_state"]})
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
        reviewer_id="fixture", decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=200)["refund"]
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
        desk = "/api/hope/admin/desk"
        before = client.get(desk+"/orders/"+no).json()
        assert before["can_verify_original"] and not before["paid_verified"]
        report = client.get("/api/hope/admin/reports/orders",params={"simple":True,"all_dates":True}).json()
        for totals in (client.get(desk).json()["summary"], report["summary"]):
            assert totals["gross_fen"] == 0 and totals["review_fen"] == 1000
        denied = post(resume_api)
        assert denied.status_code==409 and "实付" in denied.json()["detail"]
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(404,"",{"code":"ORDER_NOT_EXIST"}))
        assert post(proof_api).status_code==409
        assert facts()==(original,queued)
        monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",proof))
        assert post(proof_api).json()=={"status":"VERIFIED_ORIGINAL"}
        assert facts()==(original,queued) and not sends and not refund_queries
        current = client.get(desk+"/orders/"+no).json()
        assert not current["can_verify_original"] and current["paid_verified"]
        assert current["actions"][0]["out_refund_no"] == ref and current["actions"][0]["needs_original_resume"]
        assert client.get(desk).json()["summary"]["gross_fen"] == 1000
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
    from app.hope.auth import resolve_or_create_user
    from app.hope.codes_ops import make_batch

    pg, gw, cfg, clock, buyer, _ = fixture
    seller = _seed_vendor(pg, gw, cfg, clock)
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
        owner = resolve_or_create_user(c, cfg, openid="fixture-import-seller", now=now)
        another = c.execute("""INSERT INTO distributors(user_id,openid,display_name,identity_verified,receiver_added,created_at,updated_at)
            VALUES (%s,%s,'另一个已核验摊主',TRUE,TRUE,%s,%s) RETURNING id,openid""",
            (owner["id"],owner["openid"],now,now)).fetchone()
        c.execute("""UPDATE promo_codes SET status='BOUND',distributor_id=%s,distributor_openid=%s,bound_at=%s
            WHERE code=%s""", (another["id"],another["openid"],now,new))
        valid, *_ = issue_promo_entitlement_for_scan(c, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                                                    promo_code=old, now=clock.now_utc())
        ineligible, *_ = issue_promo_entitlement_for_scan(c,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                                                         promo_code=new, now=clock.now_utc())
        assert valid and not ineligible
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    base = cfg.public_base_url
    with (
        TestClient(app,base_url=base) as admin,
        TestClient(app,base_url=base) as buyer_client,
        TestClient(app,base_url=base) as old_owner,
        TestClient(app,base_url=base) as new_owner,
    ):
        headers=_admin(admin,cfg)
        assert old_owner.get("/vendor",params={"mock_openid":seller["openid"]}).status_code == 200
        assert new_owner.get("/vendor",params={"mock_openid":owner["openid"]}).status_code == 200

        def totals():
            direct=admin.get("/api/hope/admin/codes/metrics",headers=headers).json()
            overview=admin.get("/api/hope/admin/metrics",headers=headers).json()["funnel"]["promo_codes"]
            assert direct==overview
            return direct

        def codes(state):
            response=admin.get("/api/hope/admin/codes",headers=headers,params={"state":state})
            assert response.status_code==200
            return response.json()["items"]

        def promotion_report(code=None):
            r=admin.get("/api/hope/admin/reports/codes",headers=headers,params={"code":code} if code else {})
            assert r.status_code==200, r.text
            return r.json()["summary"]["promotion"]

        def promo_dashboard(client):
            r=client.get("/api/hope/vendor/dashboard")
            assert r.status_code==200, r.text
            return [(v["code"],v["status"]) for v in r.json()["promo_codes"]]

        def scan(code):
            assert buyer_client.get(f"/q/{code}",params={"mock_openid":buyer["openid"]}).status_code==200
            session=buyer_client.get("/api/hope/session").json()
            quote=buyer_client.get("/api/hope/checkout/quote").json()
            return session,quote

        def qr(client, code):
            return client.get(f"/api/hope/vendor/promotion/{code}/qr.png")

        # A legacy, owner-bound code remains usable in every live view. The
        # otherwise eligible modern seller has a malformed undelivered batch
        # row: the same interfaces must all reject or hide it.
        assert totals()["generated"]==2 and totals()["available"]==1 and totals()["delivered"]==0
        assert [(item["code"],item["available"],item["delivered_at"]) for item in codes("AVAILABLE")]==[(old,True,None)]
        assert not codes("EVER_DELIVERED")
        report=promotion_report()
        assert (report["available"],report["historically_delivered"],report["period_delivered"])==(1,0,0)
        assert promotion_report(old)["available"]==1 and promotion_report(new)["available"]==0
        assert promo_dashboard(old_owner)==[(old,"BOUND")]
        assert promo_dashboard(new_owner)==[(None,"BOUND")]
        active, good_quote=scan(old)
        assert active["has_promo_entitlement"] and good_quote["promo_status"]=="VALID"
        accepted_qr=qr(old_owner,old)
        assert accepted_qr.status_code==200 and accepted_qr.headers["content-type"]=="image/png"
        assert accepted_qr.content.startswith(b"\x89PNG")
        assert qr(new_owner,old).status_code==404 and qr(buyer_client,old).status_code==404
        assert qr(new_owner,new).status_code==404 and qr(old_owner,new).status_code==404
        inactive, blocked_quote=scan(new)
        assert not inactive["has_promo_entitlement"] and "已停用" in inactive["promo_error"]
        assert blocked_quote["promo_status"]!="VALID"

        # Neither the seller decision nor buyer gate is widened for historical
        # ids with a real pause, expiry, invalid receiver, or missing identity.
        for restriction,undo in (
            ("UPDATE promo_codes SET paused_at=now() WHERE code=%s", "UPDATE promo_codes SET paused_at=NULL WHERE code=%s"),
            ("UPDATE promo_codes SET expires_at='2020-01-01T00:00:00Z' WHERE code=%s", "UPDATE promo_codes SET expires_at=NULL WHERE code=%s"),
            ("UPDATE distributors SET receiver_added=FALSE WHERE openid=%s", "UPDATE distributors SET receiver_added=TRUE WHERE openid=%s"),
        ):
            key=seller["openid"] if "distributors" in restriction else old
            with pg.transaction() as c:
                c.execute(restriction,(key,))
            assert not codes("AVAILABLE") and totals()["available"]==0 and promotion_report()["available"]==0
            assert promo_dashboard(old_owner)[0][0] is None and qr(old_owner,old).status_code==404
            assert not scan(old)[0]["has_promo_entitlement"]
            with pg.transaction() as c:
                c.execute(undo,(key,))
        with pg.transaction() as c:
            c.execute("UPDATE distributors SET identity_verified=FALSE WHERE openid=%s",(seller["openid"],))
        assert not codes("AVAILABLE") and promotion_report()["available"]==0
        assert old_owner.get("/api/hope/vendor/dashboard").status_code==404 and qr(old_owner,old).status_code==404
        assert not scan(old)[0]["has_promo_entitlement"]


@pytest.mark.parametrize(("stop","already_ready"),[
    ("normal",False),("unknown",False),("risk",False),("risk_after_normal",False),("revoked",False),
    ("expired",False),("code_expired",False),("receiver",False),("rebound",False),("unlocked",False),
    ("merchant",False),("local_review",False),("order_wait_cross",False),("code_wait_cross",False),
    ("normal",True),("risk",True),("revoked",True),("unknown",True),("expired",True),
])
def test_owned_locked_prepay_resumes_only_on_documented_normal_pause(fixture, monkeypatch, stop, already_ready):
    from app.hope.config import AFTER_SALES_TERMS_VERSION

    pg, gw, cfg, clock, buyer, _ = fixture
    app = create_hope_app(cfg, clock=clock, pay_gateway=gw, run_migrations=False)
    base = cfg.public_base_url
    sent, requested = [], []
    mock_prepay = gw.create_miniprogram_payment
    query_started, let_query_return = Event(), Event()
    waiting = stop in ("order_wait_cross","code_wait_cross")

    def prep(**kw):
        sent.append(kw)
        if len(sent) == 1 and not already_ready:
            raise WeChatPayError("synthetic unavailable", status_code=503, raw_body="", retryable=True)
        return mock_prepay(**kw)

    def look(**kw):
        requested.append(kw)
        if waiting:
            query_started.set()
            assert let_query_return.wait(5)
        return PayResult(404, "", {"code":"ORDER_NOT_EXIST"})

    monkeypatch.setattr(gw, "create_miniprogram_payment", prep)
    monkeypatch.setattr(gw, "query_order", look)
    monkeypatch.setattr(gw, "close_order", lambda **kw: pytest.fail("a same-key checkout must not close the order"))
    monkeypatch.setattr(gw, "create_refund", lambda **kw: pytest.fail("preparation must not move money"))

    def login_h5(client, openid, url="/h5"):
        assert client.get(url, params={"mock_openid":openid}).status_code==200
        session=client.get("/api/hope/session").json()
        return session, {"X-Hope-CSRF":session["csrf"]}

    with (
        TestClient(app, base_url=base) as admin, TestClient(app, base_url=base) as buying,
        TestClient(app, base_url=base) as seller, TestClient(app, base_url=base) as visitor,
    ):
        h=_admin(admin,cfg)
        batch=admin.post("/api/hope/admin/codes",headers=h,json={
            "request_id":"synthetic-pause-continuity","name":"普通收摊试例",
            "location":"测试摊位","count":1,"prefix":"LOCK"})
        assert batch.status_code==200, batch.text
        code=batch.json()["items"][0]["code"]
        stem=f"/api/hope/admin/codes/{code}"
        delivery=admin.post(stem+"/deliver",headers=h,json={
            "version":1,"name":"已核验测试摊主","delivered_at":clock.now_utc().isoformat()})
        assert delivery.status_code==200, delivery.text
        issued=admin.post(stem+"/activation-code",headers=h,json={"version":delivery.json()["version"]})
        assert issued.status_code==200
        _, sh=login_h5(seller,"test-seller-pause-validated",f"/q/{code}")
        binding=seller.post("/api/hope/vendor/bind",headers=sh,json={
            "activation_code":issued.json()["activation_code"],"agreed":True, "terms_version":"HOPE_VENDOR_V3_2026"})
        assert binding.status_code==200 and binding.json()["state"]=="BOUND"
        attached=admin.get("/api/hope/admin/codes",params={"code":code},headers=h).json()["items"][0]
        assert attached["available"] and attached["delivery_name"]=="已核验测试摊主"

        session, bh=login_h5(buying,buyer["openid"],f"/q/{code}")
        assert session["has_promo_entitlement"]
        request_date=clock.today_bj().isoformat()
        choices={"quote_day":request_date,"seat_count":2,"unlock_date":"2027-12-24","checkout_intent":"same-frozen-locked",
                 "terms_version":AFTER_SALES_TERMS_VERSION,
                 "displayed_terms_version": AFTER_SALES_TERMS_VERSION,"return_entry_saved": True, "agreed_after_sales":True}
        first=buying.post("/api/hope/orders",headers=bh,json=choices)
        assert first.status_code==(200 if already_ready else 502) and len(sent)==1, first.text
        first_params=first.json().get("pay_params")
        assert bool(first_params)==already_ready
        no=sent[0]["out_trade_no"]
        prepare=f"/api/hope/orders/{no}/prepare"
        with pg.transaction() as c:
            frozen=c.execute("""SELECT o.id,o.commission_fen,o.receiver_snapshot_json,o.prepay_contract_sha256,
                o.amount_fen,o.order_expires_at,e.locked_order_id,e.status
                FROM orders o JOIN promo_entitlements e ON e.id=o.promo_entitlement_id
                WHERE o.out_trade_no=%s""", (no,)).fetchone()
            assert frozen["status"]=="LOCKED" and frozen["commission_fen"]==300
            assert frozen["locked_order_id"]==frozen["id"] and frozen["prepay_contract_sha256"]

        do_pause = {"version":attached["version"],"reason":"合成停止运营"}
        if stop != "unknown":
            do_pause["pause_scope"]="HOLD_EXISTING" if stop=="risk" else "NEW_ORDERS_ONLY"
        change=admin.post(stem+("/revoke" if stop=="revoked" else "/pause"),headers=h,
                          json=({"version":attached["version"],"reason":"合成永久作废"} if stop=="revoked" else do_pause))
        assert change.status_code==200, change.text
        if stop=="normal":
            version=change.json()["version"]
            for note_text in ("夜市东门","夜市东门二号"):
                note=admin.post("/api/hope/admin/desk/stalls/"+code+"/note",headers=h,
                                json={"version":version,"note":note_text})
                assert note.status_code==200
                stall=next(s for s in admin.get("/api/hope/admin/desk").json()["stalls"] if s["code"]==code)
                assert stall["pause_scope"]=="NEW_ORDERS_ONLY" and not stall["available"]
                version=stall["version"]
        if stop=="risk_after_normal":
            back=admin.post(stem+"/resume",headers=h,json={"version":change.json()["version"],"reason":"合成恢复"})
            assert back.status_code==200, back.text
            second=admin.post(stem+"/pause",headers=h,json={"version":back.json()["version"],
                               "reason":"另有收款核查","pause_scope":"HOLD_EXISTING"})
            assert second.status_code==200, second.text
            downgrade=admin.post(stem+"/pause",headers=h,json={"version":second.json()["version"],
                                  "reason":"不可直接降低风险暂停","pause_scope":"NEW_ORDERS_ONLY"})
            assert downgrade.status_code==409
        if stop in ("receiver","rebound","unlocked","merchant","local_review","code_expired"):
            with pg.transaction() as c:
                if stop=="receiver":
                    c.execute("UPDATE distributors SET receiver_added=FALSE WHERE openid=%s",("test-seller-pause-validated",))
                elif stop=="rebound":
                    c.execute("UPDATE promo_entitlements SET distributor_openid='other-fixture' WHERE locked_order_id=%s",(frozen["id"],))
                elif stop=="unlocked":
                    c.execute("UPDATE promo_entitlements SET locked_order_id=NULL,status='REVOKED' WHERE locked_order_id=%s",(frozen["id"],))
                elif stop=="merchant":
                    c.execute("UPDATE orders SET payment_mchid='other-merchant' WHERE id=%s",(frozen["id"],))
                elif stop=="local_review":
                    c.execute("UPDATE orders SET anomaly_reason='LOCAL_FUNDS_REVIEW_FIXTURE' WHERE id=%s",(frozen["id"],))
                else:
                    c.execute("UPDATE promo_codes SET expires_at=%s WHERE code=%s",(clock.now_utc(),code))
        if stop=="expired":
            clock.advance(minutes=16)

        stranger, vh=login_h5(visitor,"test-visitor-pause",f"/q/{code}")
        assert not stranger["has_promo_entitlement"]
        assert visitor.post(prepare,headers=vh,json={}).status_code==404
        newcomer=visitor.post("/api/hope/orders",headers=vh,json={**choices,"checkout_intent":"new-locked-must-not-start"})
        assert newcomer.status_code in (400,409) and len(sent)==1 and not requested
        if waiting:
            deadline=frozen["order_expires_at"]
            if stop=="code_wait_cross":
                deadline=clock.now_utc()+timedelta(seconds=2)
                with pg.transaction() as c:
                    c.execute("UPDATE promo_codes SET expires_at=%s WHERE code=%s",(deadline,code))
            clock.set(deadline-timedelta(seconds=1))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending=pool.submit(buying.post,prepare,headers=bh,json={})
                try:
                    assert query_started.wait(5)
                    with pg.transaction() as blocker:
                        blocker.execute("SELECT id FROM promo_codes WHERE code=%s FOR UPDATE",(code,))
                        let_query_return.set()
                        limit=time.monotonic()+4
                        with pg.transaction() as observer:
                            while True:
                                observer.execute("SELECT pg_stat_clear_snapshot()")
                                blocked=observer.execute("""SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                                    WHERE wait_event_type='Lock' AND query LIKE 'SELECT p.id FROM promo_codes p JOIN promo_entitlements e%') AS waiting""").fetchone()
                                if blocked["waiting"]:
                                    break
                                assert time.monotonic()<limit, "the actual request did not wait on the code row"
                                time.sleep(0.02)
                        clock.set(deadline+timedelta(seconds=1))
                finally:
                    let_query_return.set()
                resumed=pending.result(timeout=6)
            assert requested==[{"out_trade_no":no}] and len(sent)==1
            assert resumed.status_code==(409 if stop=="code_wait_cross" else 200), resumed.text
            assert not resumed.json().get("pay_params")
            if stop=="order_wait_cross":
                assert resumed.json()["prepay_stage"]=="EXPIRED" and not resumed.json()["cashier_eligible"]
        else:
            resumed=buying.post(prepare,headers=bh,json={})
            if stop=="normal":
                assert resumed.status_code==200 and resumed.json()["pay_params"],resumed.text
                assert resumed.json()["out_trade_no"]==no and resumed.json()["commission_fen"]==300
                wanted=[sent[0]] if already_ready else [sent[0],sent[0]]
                assert sent==wanted and requested==([] if already_ready else [{"out_trade_no":no}])
                repeat=buying.post(prepare,headers=bh,json={})
                assert repeat.status_code==200 and repeat.json()["pay_params"]==resumed.json()["pay_params"]
                assert sent==wanted and requested==([] if already_ready else [{"out_trade_no":no}])
            elif stop=="expired":
                assert resumed.status_code==200 and resumed.json()["prepay_stage"]=="EXPIRED"
                assert not resumed.json()["pay_params"] and len(sent)==1 and not requested
            else:
                assert resumed.status_code==409 and len(sent)==1, resumed.text

        provider_paid=already_ready and stop=="risk"
        if already_ready:
            # A missing channel order is not evidence that the original cashier is safe to resume.
            unknown=buying.get(f"/api/hope/orders/{no}")
            assert unknown.status_code==200 and unknown.json()["out_trade_no"]==no
            assert not unknown.json()["unpaid_confirmed"] and not unknown.json()["cashier_eligible"]
            assert not unknown.json()["pay_params"]
            # With an explicit, matching NOTPAY all the existing pause policies still apply.
            monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",{
                "trade_state":"NOTPAY","out_trade_no":kw["out_trade_no"],
                "appid":cfg.wx_appid,"mchid":cfg.wxpay_mchid,
            }))
            read=buying.get(f"/api/hope/orders/{no}")
            recover=buying.get("/api/hope/checkout/intents/"+choices["checkout_intent"])
            assert read.status_code==200 and recover.status_code==200
            views=[read.json(),recover.json()["order"]]
            if stop!="expired":
                duplicate=buying.post("/api/hope/orders",headers=bh,json=choices)
                assert duplicate.status_code==200, duplicate.text
                views.append(duplicate.json())
            for view in views:
                assert view["out_trade_no"]==no and view["pay_status"]=="UNPAID"
                if stop=="normal":
                    assert view["pay_params"]==first_params and view["cashier_eligible"] and view["prepay_stage"]=="READY"
                else:
                    assert not view["pay_params"] and not view["cashier_eligible"] and not view["prepay_retry_available"]
                    expected="EXPIRED" if stop=="expired" else "REVIEW_ONLY"
                    assert view["prepay_stage"]==expected
            assert len(sent)==1
        if stop=="normal":
            upgrade=admin.post(stem+"/pause",headers=h,json={"version":version,"pause_scope":"HOLD_EXISTING",
                                                              "reason":"验证收款风险"})
            assert upgrade.status_code==200
            version=upgrade.json()["version"]
            assert buying.post(prepare,headers=bh,json={}).status_code==409
            assert admin.post(stem+"/pause",headers=h,json={"version":version,"pause_scope":"NEW_ORDERS_ONLY",
                                                            "reason":"禁止直接降级"}).status_code==409
            assert admin.post("/api/hope/admin/desk/stalls/"+code+"/note",headers=h,
                              json={"version":version,"note":"风险暂停后再备注"}).status_code==200
            stall=next(s for s in admin.get("/api/hope/admin/desk").json()["stalls"] if s["code"]==code)
            assert stall["pause_scope"]=="HOLD_EXISTING" and not stall["available"]
            assert buying.post(prepare,headers=bh,json={}).status_code==409
        if provider_paid:
            proof=_wx_paid({"out_trade_no":no,"amount_fen":frozen["amount_fen"]},cfg,buyer["openid"],clock.now_bj())
            monkeypatch.setattr(gw,"query_order",lambda **kw:PayResult(200,"",proof))
            read=buying.get(f"/api/hope/orders/{no}")
            assert read.status_code==200 and read.json()["pay_status"]=="PAID" and not read.json()["pay_params"]
            assert len(sent)==1

    with pg.transaction() as c:
        rows=c.execute("SELECT id,out_trade_no,commission_fen,receiver_snapshot_json,prepay_contract_sha256,pay_status FROM orders").fetchall()
        assert len(rows)==1 and rows[0]=={
            "id":frozen["id"],"out_trade_no":no,"commission_fen":300,"receiver_snapshot_json":frozen["receiver_snapshot_json"],
            "prepay_contract_sha256":frozen["prepay_contract_sha256"],"pay_status":"PAID" if provider_paid else "UNPAID"}
        assert bool(c.execute("SELECT id FROM experiences").fetchall())==provider_paid


def test_unbound_modern_pause_report_count_matches_operational_pause_list(fixture):
    pg, gw, cfg, clock, _, _ = fixture
    app=create_hope_app(cfg,clock=clock,pay_gateway=gw,run_migrations=False)
    with TestClient(app,base_url=cfg.public_base_url) as admin:
        h=_admin(admin,cfg)
        batch=admin.post("/api/hope/admin/codes",headers=h,json={
            "request_id":"not-bound-paused","name":"未绑定暂停","prefix":"PAUSE","count":1}).json()
        code=batch["items"][0]["code"]
        r=admin.post(f"/api/hope/admin/codes/{code}/pause",headers=h,json={
            "version":1,"reason":"模拟暂停","pause_scope":"NEW_ORDERS_ONLY"})
        assert r.status_code==200, r.text
        scope={"batch_id":batch["batch_id"]}
        totals=admin.get("/api/hope/admin/codes/metrics",headers=h,params=scope).json()
        rows=admin.get("/api/hope/admin/codes",headers=h,params={**scope,"state":"PAUSED"}).json()["items"]
        report=admin.get("/api/hope/admin/reports/codes",headers=h,params=scope).json()["summary"]["promotion"]
        assert totals["paused"]==report["paused"]==len(rows)==1
        assert rows[0]["code"]==code and rows[0]["stage"]=="PAUSED" and rows[0]["status"]=="UNBOUND"
        assert totals["available"]==report["available"]==totals["delivered"]==report["historically_delivered"]==0
