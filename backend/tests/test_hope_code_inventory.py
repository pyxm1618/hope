"""PostgreSQL functional acceptance for delivery and two-party code assignment."""
from datetime import datetime,timedelta

import pytest
from fastapi import HTTPException

from app.hope import codes_ops
from app.hope.auth import issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.clock import BJ_TZ,Clock
from app.hope.orders import create_order
from app.hope.pg import PgDatabase
from app.wechat_pay import WeChatPayGateway, PayResult
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings


def test_inventory_delivery_and_historical_attribution(monkeypatch):
    with isolated_test_schema() as dsn:
        cfg=make_test_hope_settings(dsn)
        clock=Clock(datetime(2026,12,24,20,0,tzinfo=BJ_TZ))
        pg=PgDatabase(cfg,clock=clock)
        gateway=WeChatPayGateway(cfg.base)
        try:
            with pg.transaction("api") as conn:
                seller,other,buyer=[resolve_or_create_user(conn,cfg,openid=s,now=clock.now_utc())
                    for s in ("shop_primary","shop_other","shop_buyer")]
            def change(code,version,action,**fields):
                return codes_ops.change_code(pg,clock,code=code,version=version,action=action,actor="admin",**fields)
            def issue(code,user=buyer):
                with pg.transaction("api") as conn:
                    return issue_promo_entitlement_for_scan(conn,buyer_user_id=user["id"],buyer_openid=user["openid"],
                        promo_code=code,now=clock.now_utc())[0]
            def apply(token,user):
                return codes_ops.apply(pg,clock,token=token,user_id=user["id"],secret=cfg.app_secret)
            def bind(code,version,short):
                return codes_ops.confirm(pg,clock,gateway,code=code,version=version,short=short,actor="admin",
                    evidence="fixture-verified",secret=cfg.app_secret)
            batch=dict(request_id="fixture-batch-01",name="夜市",location="东门",prefix="NY",count=2,actor="admin")
            generated=codes_ops.make_batch(pg,clock,**batch)
            assert codes_ops.make_batch(pg,clock,**batch)==generated
            code,other_code=[r["code"] for r in generated["items"]]
            assert issue(code) is None
            with pytest.raises(HTTPException,match="交付"):
                change(code,1,"invite")
            change(code,1,"deliver",name="花摊",delivered_at=clock.now_utc())
            original=change(code,2,"invite")["activation_token"]
            apply(original,seller)
            token=change(code,3,"invite")["activation_token"]
            with pytest.raises(HTTPException) as old:
                apply(original,seller)
            assert old.value.status_code==404
            assert codes_ops.preview(pg,clock,token=token)["delivery_name"]=="花摊"
            rejected=apply(token,other)
            desired=apply(token,seller)
            with pg.transaction("api") as conn:
                conn.execute("UPDATE code_activation_invites SET attempts=5 WHERE retired_at IS NULL")
            with pytest.raises(HTTPException):
                apply(token,buyer)
            with pg.transaction("api") as conn:
                conn.execute("UPDATE code_activation_invites SET attempts=0 WHERE retired_at IS NULL")
                now=clock.now_utc()
                conn.execute("""INSERT INTO distributors(user_id,openid,display_name,status,created_at,updated_at)
                    VALUES (%s,%s,'本地暂停摊主','SUSPENDED',%s,%s)""",(seller["id"],seller["openid"],now,now))
            original_provider=gateway.add_profitsharing_receiver
            monkeypatch.setattr(gateway,"add_profitsharing_receiver",lambda **_: pytest.fail("paused seller reached the provider"))
            with pytest.raises(HTTPException,match="状态不允许"):
                bind(code,4,desired["short_code"])
            monkeypatch.setattr(gateway,"add_profitsharing_receiver",original_provider)
            with pg.transaction("api") as conn:
                row=conn.execute("SELECT receiver_added FROM distributors WHERE openid=%s",(seller["openid"],)).fetchone()
                assert row and not row["receiver_added"]
                conn.execute("UPDATE distributors SET status='ACTIVE' WHERE openid=%s",(seller["openid"],))
            assert desired==apply(token,seller)
            assert rejected["short_code"]!=desired["short_code"]
            assert issue(code) is None
            with pytest.raises(HTTPException):
                codes_ops.applicant_status(pg,clock,token=token,user_id=buyer["id"])
            assert codes_ops.applicant_status(pg,clock,token=token,user_id=seller["id"])=={"state":"PENDING"}
            orig_add=gateway.add_profitsharing_receiver
            monkeypatch.setattr(gateway,"add_profitsharing_receiver",lambda **_: PayResult(200,"",{"account":"wrong"}))
            assert bind(code,4,desired["short_code"])["state"]=="UNKNOWN"
            assert codes_ops.applicant_status(pg,clock,token=token,user_id=seller["id"])=={"state":"REVIEW"}
            with pg.transaction("api") as conn:
                conn.execute("UPDATE code_activation_applications SET state='REGISTERING' WHERE state='UNKNOWN'")
            with pytest.raises(HTTPException,match="两分钟"):
                bind(code,4,desired["short_code"])
            clock.advance(seconds=16*60)
            monkeypatch.setattr(gateway,"add_profitsharing_receiver",orig_add)
            assert bind(code,4,desired["short_code"])["state"]=="BOUND"
            assert codes_ops.applicant_status(pg,clock,token=token,user_id=seller["id"])=={"state":"BOUND"}
            assert codes_ops.applicant_status(pg,clock,token=token,user_id=other["id"])=={"state":"EXPIRED"}

            first=issue(code)
            next_qual=issue(code)
            assert first and next_qual
            order=create_order(pg,gateway,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                seat_count=2,unlock_date_str="2027-12-24",checkout_intent="fixture-locked",
                agreed_after_sales=True,entry_source="DIRECT_SCAN",promo_entitlement_token=first)
            with pytest.raises(HTTPException,match="扫码资格已变化") as mismatch:
                create_order(pg,gateway,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                    seat_count=2,unlock_date_str="2027-12-24",checkout_intent="fixture-locked",
                    agreed_after_sales=True,entry_source="DIRECT_SCAN",promo_entitlement_token=next_qual)
            assert mismatch.value.status_code==409
            with pytest.raises(HTTPException,match="扫码资格已变化") as changed_entry:
                create_order(pg,gateway,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                    seat_count=2,unlock_date_str="2027-12-24",checkout_intent="fixture-locked",
                    agreed_after_sales=True,entry_source="ORGANIC")
            assert changed_entry.value.status_code==409
            with pg.transaction("api") as conn:
                current=conn.execute("SELECT pay_status FROM orders WHERE out_trade_no=%s",(order["out_trade_no"],)).fetchone()
                assert current["pay_status"]=="UNPAID"
            change(code,5,"pause",reason="下雨")
            assert issue(code) is None
            with pg.transaction("api") as conn:
                states=dict((r["token"],r["status"]) for r in conn.execute("SELECT token,status FROM promo_entitlements"))
            assert states[first]=="LOCKED" and states[next_qual]=="REVOKED"
            assert create_order(pg,gateway,cfg,clock,buyer_user_id=buyer["id"],buyer_openid=buyer["openid"],
                seat_count=2,unlock_date_str="2027-12-24",checkout_intent="fixture-locked",
                agreed_after_sales=True,entry_source="DIRECT_SCAN",promo_entitlement_token=first)["out_trade_no"]==order["out_trade_no"]
            change(other_code,1,"deliver",name="花摊换码",delivered_at=clock.now_utc())
            t2=change(other_code,2,"invite")["activation_token"]
            short=apply(t2,seller)["short_code"]
            with pytest.raises(HTTPException,match="未作废"):
                bind(other_code,3,short)
            change(code,6,"resume",reason="核验登记-1")
            assert issue(code)
            change(code,7,"revoke",reason="实物遗失")
            with pytest.raises(HTTPException):
                change(code,8,"resume",reason="不可恢复")
            assert bind(other_code,3,short)["state"]=="BOUND"
            with pg.transaction("api") as conn:
                frozen=conn.execute("SELECT promo_code,distributor_id FROM orders WHERE out_trade_no=%s",(order["out_trade_no"],)).fetchone()
                new=conn.execute("SELECT distributor_id FROM promo_codes WHERE code=%s",(other_code,)).fetchone()
                assert frozen=={"promo_code":code,"distributor_id":new["distributor_id"]}
                persisted=conn.execute("SELECT token_digest FROM code_activation_invites").fetchall()
                assert all(token!=r["token_digest"] and len(r["token_digest"])==64 for r in persisted)
        finally:
            pg.close()



def test_vendor_entry_runs_own_oauth_and_reopens_workbench():
    from fastapi.testclient import TestClient
    from app.hope.router import create_hope_app

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg)
        with TestClient(app, base_url=cfg.public_base_url) as client:
            start = client.get("/vendor?mock_openid=returning-shop", follow_redirects=False)
            assert start.status_code == 303
            auth = client.get(start.headers["location"], follow_redirects=False)
            assert auth.status_code == 303
            assert auth.headers["location"] == "/h5/app?view=vendor"
            assert client.get(auth.headers["location"]).status_code == 200
            assert client.get("/api/hope/session").status_code == 200
