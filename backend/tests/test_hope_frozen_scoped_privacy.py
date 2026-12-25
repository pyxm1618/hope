"""Actual archive request/re-request flow on PR11's unchanged scoped deletion service."""
import os
from datetime import datetime

import httpx
import pytest

from fastapi import HTTPException
from app.hope.privacy_cases import scoped_delete
from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from tests.pg_test_helper import seal_test_buyer
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m2_commerce import _wx_paid_payload


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_frozen_scoped_privacy_repeat_has_new_receipt_and_keeps_other_order():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        state = run.app.state
        pg,cfg,gw = state.hope_pg,state.hope_cfg,state.hope_pay_gw
        enc=cfg.build_cipher()
        with pg.transaction("api") as conn:
            buyer=resolve_or_create_user(conn,cfg,openid="folio-scoped-privacy",now=clock.now_utc())
        uid=buyer["id"]
        with pg.transaction("api") as conn:
            viewer=resolve_or_create_user(conn,cfg,openid="folio-restore-viewer",now=clock.now_utc())["id"]

        def purchase(day):
            clock.set(datetime(2026,12,day,21,30,tzinfo=BJ_TZ))
            order=create_order(pg,gw,cfg,clock,buyer_user_id=uid,buyer_openid=buyer["openid"],
                entry_source="ORGANIC",seat_count=2,unlock_date_str=f"2027-12-{day}",
                agreed_after_sales=True,checkout_intent=f"privacy_{day}")
            xid=confirm_payment_from_wx_payload(pg,cfg,clock,resource=_wx_paid_payload(order,cfg,buyer["openid"],clock.now_bj()))["experience_id"]
            seal_test_buyer(pg,cfg,clock,uid,xid)
            return xid

        def invite(xid,memo):
            row=next(s for s in ex.list_sent_seats(pg,clock,buyer_user_id=uid,experience_id=xid)["seats"] if s["available"])
            return ex.create_self_write_invite(pg,enc,clock,buyer_user_id=uid,seat_id=row["seat_id"],
                sender_display_name="测试甲",recipient_label="测试乙",attached_note_body="合成祝愿",
                buyer_private_memo=memo,confirmed_explicitly=True,expected_seat_version=row["seat_version"])

        def latest(xid):
            return ex.list_my_wishes(pg,clock,user_id=uid,experience_id=xid)["items"][0]

        def memo(seat):
            with pg.transaction("api") as conn:
                return conn.execute("SELECT buyer_private_memo_encrypted FROM seats WHERE id=%s",(seat,)).fetchone()["buyer_private_memo_encrypted"]

        old=purchase(24)
        first=invite(old,"合成旧备注")
        other=purchase(25)
        untouched=invite(other,"另外一笔的内容")
        unrelated_before=memo(untouched["seat_id"])
        assert unrelated_before and memo(first["seat_id"])

        run("hope_frozen_scoped_privacy.cjs",HOPE_PHASE="request",HOPE_XID=str(old))
        row=latest(old);receipt=row["deletion_request_no"];assert row["deletion_request_status"]=="PENDING"
        run("hope_frozen_scoped_privacy.cjs",HOPE_PHASE="pending",HOPE_PRIOR_RECEIPT=receipt)
        assert memo(first["seat_id"])

        with httpx.Client(base_url=cfg.public_base_url,trust_env=False) as admin:
            origin={"Origin":cfg.public_base_url}
            response=admin.post("/api/hope/admin/login",headers=origin,json={"password":cfg.admin_password})
            assert response.status_code==200
            h={**origin,"X-CSRF-Token":response.json()["csrf_token"]}
            result=admin.post("/api/hope/admin/privacy-requests/"+receipt+"/complete",headers=h,json={"impact_reviewed":True})
            assert result.status_code==200,result.text
        assert latest(old)["deletion_request_status"]=="COMPLETED"
        assert memo(first["seat_id"])==""
        assert memo(untouched["seat_id"])==unrelated_before

        completed_at=clock.now_utc()
        clock.advance(minutes=1)
        assert ex.preview_self_write_invite(pg,clock,token=first["token"],viewer_user_id=viewer)["status"]=="REVOKED"
        # An already-completed deletion atomically invalidated the old invitation.
        with pytest.raises(HTTPException) as rejected:
            ex.revoke_self_write_invite(pg,clock,buyer_user_id=uid,seat_id=first["seat_id"],expected_seat_version=first["seat_version"])
        assert rejected.value.status_code==409
        fresh=invite(old,"本笔删除后新增的合成备注")
        assert fresh["seat_id"]==first["seat_id"] and memo(fresh["seat_id"])

        # Simulate replay against a restored pending receipt with a newer card.
        # Both the synthetic status change and attempted replay are rolled back.
        with pytest.raises(HTTPException) as blocked:
            with pg.transaction("api") as conn:
                conn.execute("UPDATE deletion_requests SET status='PENDING' WHERE request_no=%s",(receipt,))
                scoped_delete(conn,uid=uid,eid=old,request_no=receipt,now=completed_at,actor="synthetic-restore",replay=True)
        assert blocked.value.status_code==409
        assert ex.preview_self_write_invite(pg,clock,token=fresh["token"],viewer_user_id=viewer)["status"]=="CLAIMABLE"
        assert memo(fresh["seat_id"]) and latest(old)["deletion_request_status"]=="COMPLETED"
        run("hope_frozen_scoped_privacy.cjs",HOPE_PHASE="repeat",HOPE_XID=str(old),HOPE_PRIOR_RECEIPT=receipt)
        row=latest(old);new=row["deletion_request_no"];assert new!=receipt and row["deletion_request_status"]=="PENDING"
        run("hope_frozen_scoped_privacy.cjs",HOPE_PHASE="pending",HOPE_PRIOR_RECEIPT=new)
        assert memo(fresh["seat_id"]) and memo(untouched["seat_id"])==unrelated_before
        with pg.transaction("api") as conn:
            rows=conn.execute("SELECT experience_id,request_no,status FROM deletion_requests ORDER BY id").fetchall()
            assert rows==[
                {"experience_id":old,"request_no":receipt,"status":"COMPLETED"},
                {"experience_id":old,"request_no":new,"status":"PENDING"},
            ]
