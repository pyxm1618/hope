"""User-entry regressions for the post-merge findings; mock suppliers, loopback PostgreSQL and Chromium only."""
from datetime import datetime
import os

import pytest
import httpx

from app.hope import codes_ops, experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.cards import render_share_card_qr_png
from app.hope.clock import BJ_TZ
from app.hope.sms import (
    MAX_SMS_QUERY_ATTEMPTS, MAX_SMS_SEND_ATTEMPTS, MockSmsProvider,
    SmsReminderService, TencentCloudSmsProvider,
)
from tests.pg_test_helper import make_test_hope_settings, observed_draft_version
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m3_experiences import _buy_experience
from tests.test_hope_m5_http_e2e import _enter

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium")


def _actor(pg, cfg, clock, name):
    with pg.transaction() as c:
        return resolve_or_create_user(c,cfg,openid="postmerge-"+name,now=clock.now_utc())


def _nav_order_rows(pg,cfg,clock,who,*,start,stop):
    with pg.transaction() as c:
        c.execute("""INSERT INTO orders (out_trade_no,buyer_user_id,buyer_openid,checkout_intent,entry_source,
             after_sales_terms_version,after_sales_agreed_at,seat_count,amount_fen,payment_appid,payment_mchid,
             unlock_date,quote_valid_until,order_expires_at,created_at,updated_at,pay_status)
             SELECT 'fixture-new-'||i,%(uid)s,%(openid)s,'seed-receipt-'||i,'ORGANIC',
                   'fixture',%(now)s,2,1000,%(appid)s,%(merchant)s,'2027-12-24',%(now)s,%(now)s,
                   %(now)s,%(now)s,'CLOSED'
             FROM generate_series(%(start)s::integer,%(stop)s::integer) i ORDER BY i""",
            dict(uid=who["id"],openid=who["openid"],now=clock.now_utc(),appid=cfg.wx_appid,
                 merchant=cfg.wxpay_mchid,start=start,stop=stop))


def test_renewal_from_opening_preserves_identity_and_zero_commission():
    with local_browser_server() as (clock,run):
        app=run.app.state;pg,cfg,gw=app.hope_pg,app.hope_cfg,app.hope_pay_gw
        cipher=cfg.build_cipher()
        old={}
        for lane in ("organic","share","promo"):
            buyer=_actor(pg,cfg,clock,lane)
            paid=_buy_experience(pg,gw,cfg,clock,buyer)
            seat=ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"][0]["my_seat_id"]
            ex.save_wish_draft(pg,cipher,clock,user_id=buyer["id"],seat_id=seat,wish_text="合成回看愿望")
            ex.confirm_seal_wish(pg,cipher,clock,user_id=buyer["id"],seat_id=seat,confirmed_explicitly=True,
                                  expected_draft_version=observed_draft_version(pg,seat))
            old[lane]=(buyer["id"],paid["out_trade_no"])
        clock.set(datetime(2027,12,24,10,tzinfo=BJ_TZ))
        vendor=_actor(pg,cfg,clock,"vendor")
        batch=codes_ops.make_batch(pg,clock,request_id="postmerge-renew",name="续购测试批次",location="",
                                   prefix="RENEW",count=1,actor="fixture")
        code=batch["items"][0]["code"]
        delivered=codes_ops.change_code(pg,clock,code=code,version=1,action="deliver",actor="fixture",
                                        name="模拟花摊",delivered_at=clock.now_utc())
        invite=codes_ops.change_code(pg,clock,code=code,version=delivered["version"],action="invite",actor="fixture")
        applied=codes_ops.apply(pg,clock,token=invite["activation_token"],user_id=vendor["id"],secret=cfg.app_secret)
        result=codes_ops.confirm(pg,clock,gw,code=code,version=invite["version"],short=applied["short_code"],actor="fixture",
                                 evidence="POSTMERGE-SYNTHETIC",secret=cfg.app_secret)
        assert result["state"]=="BOUND"
        run("hope_postmerge_journeys.cjs",HOPE_POSTMERGE_CASE="renew",HOPE_TEST_CODE=code)
        with pg.transaction() as c:
            renewed=c.execute("""SELECT buyer_user_id,checkout_intent,entry_source,commission_fen,
                    profit_sharing_enabled,pay_status,promo_entitlement_id
                    FROM orders WHERE checkout_intent LIKE 'postmerge-renew-%' ORDER BY buyer_user_id""").fetchall()
            assert len(renewed)==len(old)
            for row in renewed:
                lane=row["checkout_intent"].removeprefix("postmerge-renew-")
                owner,original=old[lane]
                assert row==dict(buyer_user_id=owner,checkout_intent=row["checkout_intent"],entry_source="RENEWAL",
                    commission_fen=0,profit_sharing_enabled=False,pay_status="UNPAID",promo_entitlement_id=None)
                assert c.execute("SELECT entry_source,commission_fen,pay_status FROM orders WHERE out_trade_no=%s",(original,)).fetchone()=={
                    "entry_source":"ORGANIC","commission_fen":0,"pay_status":"PAID"}
            assert c.execute("SELECT commission_fen,pay_status FROM orders WHERE checkout_intent='postmerge-controlled-direct'").fetchone()=={
                "commission_fen":300,"pay_status":"UNPAID"}


def test_private_deletion_and_participant_home_credentials():
    with local_browser_server() as (clock,run):
        app=run.app.state;pg,cfg,gw=app.hope_pg,app.hope_cfg,app.hope_pay_gw
        cipher=cfg.build_cipher()
        buyer,holder,recipient=[_actor(pg,cfg,clock,x) for x in ("privacy","claimed","bound-gift")]
        first=_buy_experience(pg,gw,cfg,clock,buyer,seat_count=2,intent="unwritten-certificate")
        eid=first["experience_id"]
        sid=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=eid)["seats"][0]["seat_id"]
        issued=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=buyer["id"],seat_id=sid,sender_display_name="合成指引")
        ex.confirm_claim_invite(pg,cipher,clock,token=issued["token"],claimer_user_id=holder["id"],claimer_display_name="合成同伴")
        second=_buy_experience(pg,gw,cfg,clock,buyer,seat_count=4,intent="privacy-mixed-disclosure")
        other=second["experience_id"]
        seats=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=other)["seats"]
        gifts=[]
        for seat in seats[:2]:
            gifts.append(ex.seal_gifted_wish(pg,cipher,clock,buyer_user_id=buyer["id"],seat_id=seat["seat_id"],
                author_display_name="合成写礼人",recipient_label="合成收礼人",buyer_private_memo="",body="合成私密礼物正文"))
        claim=ex.apply_for_gift_claim(pg,clock,card_token=gifts[1]["card_token"],applicant_user_id=recipient["id"],applicant_display_name="合成领取者")
        ex.confirm_gift_claim(pg,clock,buyer_user_id=buyer["id"],claim_request_id=claim["claim_request_id"],verify_code=claim["verify_code"])
        ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=buyer["id"],seat_id=seats[2]["seat_id"],
            sender_display_name="合成写便笺",attached_note_body="合成待领便笺正文")
        now=clock.now_utc()
        with pg.transaction() as c:
            c.execute("""INSERT INTO sms_subscriptions (experience_id,user_id,unlock_date,phone_hash,phone_encrypted,
                status,consented_at,created_at,updated_at)
                SELECT id,%s,unlock_date,'fixture','fixture','ACTIVE',%s,%s,%s FROM experiences WHERE id=%s""",
                (buyer["id"],now,now,now,other))
        site=cfg.public_base_url
        url=f"/api/hope/experiences/{eid}/return-card.png"
        expected=render_share_card_qr_png(url=site+"/h5",header="HOPE Return Card",subtitle="Open My Wishes with your original WeChat")
        with httpx.Client(base_url=site,follow_redirects=True,trust_env=False) as client:
            for who in ("privacy","claimed"):
                _enter(client,"/h5","postmerge-"+who)
                result=client.get("/api/hope/wishes/mine",params={"experience_id":eid}).json()["items"][0]
                assert result["can_save_return_card"] and not result["can_share_reminder_card"]
                assert result["sealed_wish_id"] is None and result["ticket_no"] is None and not result["has_unlockable_content"]
                returned=client.get(url)
                assert returned.content==expected and "no-store" in returned.headers["cache-control"]
                assert client.get(url+"?reminder=true").status_code==404
            _enter(client,"/h5","postmerge-stranger")
            assert client.get(url).status_code==404 and client.get(url+"?reminder=true").status_code==404
        run("hope_postmerge_journeys.cjs",HOPE_POSTMERGE_CASE="privacy",HOPE_CARD_EXPERIENCE=str(eid))
        with pg.transaction() as c:
            rows=c.execute("""SELECT recipient_user_id,body_encrypted<>'' AS has_body FROM gifted_wishes
                              WHERE experience_id=%s ORDER BY id""",(other,)).fetchall()
            assert rows==[{"recipient_user_id":None,"has_body":False},{"recipient_user_id":recipient["id"],"has_body":True}]
            assert c.execute("SELECT status FROM sealed_notes WHERE experience_id=%s",(other,)).fetchone()=={"status":"UNDELIVERED_VOID"}
            assert c.execute("SELECT status,phone_encrypted FROM sms_subscriptions WHERE experience_id=%s",(other,)).fetchone()=={
                "status":"CANCELLED","phone_encrypted":""}



class LocalTencentReply(MockSmsProvider):
    """Synthetic wire data only; the actual adapter cannot reach Tencent."""
    def __init__(self, result, monkeypatch):
        super().__init__()
        self.calls=[]
        wire_cfg=make_test_hope_settings("postgresql://localhost/hope_test",base_overrides={"mock_mode":False},
            app_env="staging",sms_provider="tencent",sms_app_id="1000000000",sms_sign_name="合成测试签名",
            sms_template_id_verify="10001",sms_template_id_unlock="10002")
        self.adapter=TencentCloudSmsProvider(wire_cfg)
        def fixture_wire(action,payload):
            self.calls.append(action)
            if action=="SendSms":
                return 200,{"Response":result}
            if action=="PullSmsSendStatusByPhoneNumber":
                assert payload["Limit"]==20
                # Tencent may return a 200 with an abnormal/empty response.
                # Even a genuine status for another serial is not this reminder.
                unknown_replies = (None, "invalid-response", {"PullSmsSendStatusSet": 42},
                                   {"PullSmsSendStatusSet": [{"SerialNo": "unrelated", "ReportStatus": "SUCCESS"}]},
                                   {"PullSmsSendStatusSet": []})
                return 200, {"Response": unknown_replies[(len(self.calls) - 2) % len(unknown_replies)]}
            raise AssertionError(action)
        monkeypatch.setattr(self.adapter,"_tc3_request",fixture_wire)

    def send_unlock_reminder(self,phone,unlock_date_str,home_url):
        return self.adapter.send_unlock_reminder(phone,unlock_date_str,home_url)

    def query_delivery_status(self,provider_msg_id,phone):
        return self.adapter.query_delivery_status(provider_msg_id=provider_msg_id,phone=phone)

def test_tencent_submission_timeout_with_no_serial_is_not_resent(monkeypatch):
    with local_browser_server() as (clock, run):
        pg, cfg, gw = run.app.state.hope_pg, run.app.state.hope_cfg, run.app.state.hope_pay_gw
        buyer, cipher = _actor(pg, cfg, clock, "sms-timeout"), cfg.build_cipher()
        paid = _buy_experience(pg, gw, cfg, clock, buyer)
        eid = paid["experience_id"]
        seat = ex.list_my_wishes(pg, clock, user_id=buyer["id"], experience_id=eid)["items"][0]["my_seat_id"]
        ex.save_wish_draft(pg, cipher, clock, user_id=buyer["id"], seat_id=seat, wish_text="合成超时演练愿望")
        ex.confirm_seal_wish(pg, cipher, clock, user_id=buyer["id"], seat_id=seat, confirmed_explicitly=True,
                             expected_draft_version=observed_draft_version(pg, seat))
        provider = LocalTencentReply({"RequestId": "offline-timeout",
                                      "Error": {"Code": "InternalError.Timeout"}}, monkeypatch)
        sms = SmsReminderService(pg, cipher, cfg, clock, provider=provider)
        phone = "13800000001"
        sms.request_verification_code(user_id=buyer["id"], phone=phone, experience_id=eid)
        sms.subscribe_unlock_reminder(user_id=buyer["id"], experience_id=eid, phone=phone, code=provider.sent_codes[phone])
        clock.set(datetime(2027, 12, 24, 10, tzinfo=BJ_TZ))
        for minutes in (0, 2, 5):
            clock.advance(minutes=minutes)
            assert sms.dispatch_due_reminders(worker_id="local-timeout", limit=1)[0]["status"] == "UNKNOWN_PENDING_QUERY"
        with pg.transaction() as conn:
            row = conn.execute("""SELECT status, attempts, query_attempts, provider_msg_id
                                 FROM sms_subscriptions WHERE experience_id=%s""", (eid,)).fetchone()
            assert row == {"status": "UNKNOWN_PENDING_QUERY", "attempts": 1, "query_attempts": 0, "provider_msg_id": ""}
        clock.advance(hours=24)
        assert sms.dispatch_due_reminders(worker_id="local-timeout", limit=1)[0]["status"] == "FAILED_FINAL_CRASH_UNKNOWN"
        assert sms.dispatch_due_reminders(worker_id="local-timeout", limit=1) == []
        assert provider.calls == ["SendSms"]


def test_older_orders_and_terminal_reminder_are_reachable(monkeypatch):
    with local_browser_server() as (clock,run):
        app=run.app.state;pg,cfg,gw=app.hope_pg,app.hope_cfg,app.hope_pay_gw
        cipher=cfg.build_cipher()
        buyer=_actor(pg,cfg,clock,"history")
        finals={}
        services={}
        responses={
            "FAILED":{"Error":{"Code":"FailedOperation.TemplateIncorrectOrUnapproved"}},
            "TRACKED":{"RequestId":"tracked-fixture","SendStatusSet":[{"Code":"InternalError.UnknownError",
                                                                        "SerialNo":"fixture-original-serial"}]},
            "UNCONFIRMED":{"RequestId":"fixture-request-only"},
        }
        for day,marker,phone in ((24,"FAILED","13800000001"),(25,"TRACKED","13800000002"),
                                 (26,"UNCONFIRMED","13800000003")):
            paid=_buy_experience(pg,gw,cfg,clock,buyer,unlock=f"2027-12-{day}",intent=f"seed-history-{marker.lower()}")
            eid=paid["experience_id"]
            own=ex.list_my_wishes(pg,clock,user_id=buyer["id"],experience_id=eid)["items"][0]
            ex.save_wish_draft(pg,cipher,clock,user_id=buyer["id"],seat_id=own["my_seat_id"],wish_text="合成待开愿望")
            ex.confirm_seal_wish(pg,cipher,clock,user_id=buyer["id"],seat_id=own["my_seat_id"],confirmed_explicitly=True,
                                  expected_draft_version=observed_draft_version(pg,own["my_seat_id"]))
            provider=LocalTencentReply(responses[marker],monkeypatch)
            service=SmsReminderService(pg,cipher,cfg,clock,provider=provider)
            service.request_verification_code(user_id=buyer["id"],phone=phone,experience_id=eid)
            service.subscribe_unlock_reminder(user_id=buyer["id"],experience_id=eid,phone=phone,code=provider.sent_codes[phone])
            finals[marker]=(eid,paid["out_trade_no"])
            services[marker]=(service,provider)
            clock.advance(minutes=2)
        clock.set(datetime(2027,12,24,10,tzinfo=BJ_TZ))
        failed,failed_wire=services["FAILED"]
        for attempt in range(MAX_SMS_SEND_ATTEMPTS):
            event=failed.dispatch_due_reminders(worker_id="isolated-failed",limit=1)
            assert event[0]["status"]==("FAILED_FINAL" if attempt+1==MAX_SMS_SEND_ATTEMPTS else "RETRY")
            clock.advance(minutes=5)
        assert failed.dispatch_due_reminders(worker_id="isolated-failed",limit=1)==[]
        assert failed_wire.calls==["SendSms"]*MAX_SMS_SEND_ATTEMPTS
        clock.set(datetime(2027,12,25,10,tzinfo=BJ_TZ))
        pending,tracked_wire=services["TRACKED"]
        assert pending.dispatch_due_reminders(worker_id="isolated-unknown",limit=1)[0]["status"]=="UNKNOWN_PENDING_QUERY"
        for attempt in range(MAX_SMS_QUERY_ATTEMPTS):
            clock.advance(minutes=5)
            event=pending.dispatch_due_reminders(worker_id="isolated-unknown",limit=1)
            assert event[0]["status"]==("FAILED_FINAL" if attempt+1==MAX_SMS_QUERY_ATTEMPTS else "UNKNOWN_PENDING_QUERY")
        assert pending.dispatch_due_reminders(worker_id="isolated-unknown",limit=1)==[]
        assert tracked_wire.calls==["SendSms"]+["PullSmsSendStatusByPhoneNumber"]*MAX_SMS_QUERY_ATTEMPTS
        clock.set(datetime(2027,12,26,10,tzinfo=BJ_TZ))
        no_id,no_id_wire=services["UNCONFIRMED"]
        for offset in (0,2,5):
            clock.advance(minutes=offset)
            results=no_id.dispatch_due_reminders(worker_id="isolated-no-serial",limit=1)
            assert results[0]["status"]=="UNKNOWN_PENDING_QUERY"
        clock.advance(hours=24)
        assert no_id.dispatch_due_reminders(worker_id="isolated-no-serial",limit=1)[0]["status"]=="FAILED_FINAL_CRASH_UNKNOWN"
        assert no_id.dispatch_due_reminders(worker_id="isolated-no-serial",limit=1)==[]
        assert no_id_wire.calls==["SendSms"]
        with pg.transaction() as c:
            assert c.execute("""SELECT status,last_error,phone_encrypted FROM sms_subscriptions
                                WHERE experience_id=ANY(%s) ORDER BY experience_id""",
                              ([value[0] for value in finals.values()],)).fetchall()==[
                {"status":"FAILED_FINAL","last_error":"REMINDER_SEND_FAILED","phone_encrypted":""},
                {"status":"FAILED_FINAL","last_error":"UNKNOWN_QUERY_BUDGET_EXHAUSTED","phone_encrypted":""},
                {"status":"FAILED_FINAL","last_error":"SUBMISSION_UNCONFIRMED_NO_RESEND","phone_encrypted":""},
            ]
            assert c.execute("""SELECT attempts,query_attempts FROM sms_subscriptions WHERE experience_id=%s""",
                              (finals["UNCONFIRMED"][0],)).fetchone()=={"attempts":1,"query_attempts":0}
            assert c.execute("""SELECT attempts,query_attempts,provider_msg_id FROM sms_subscriptions WHERE experience_id=%s""",
                              (finals["TRACKED"][0],)).fetchone()=={"attempts":1,"query_attempts":MAX_SMS_QUERY_ATTEMPTS,
                                                                     "provider_msg_id":"fixture-original-serial"}
        _nav_order_rows(pg,cfg,clock,buyer,start=1,stop=50)
        number=finals["FAILED"][1]
        with httpx.Client(base_url=cfg.public_base_url,follow_redirects=True,trust_env=False) as client:
            _enter(client,"/h5","postmerge-history")
            first=client.get("/api/hope/orders/mine").json()
            assert len(first["items"])==50 and number not in [r["out_trade_no"] for r in first["items"]]
            assert first["next_before"]=="fixture-new-1"
            _nav_order_rows(pg,cfg,clock,buyer,start=51,stop=51)
            next_page=client.get("/api/hope/orders/mine",params={"before":first["next_before"]}).json()
            assert len(next_page["items"])==3 and next_page["next_before"] is None
            ref=client.get("/api/hope/orders/mine",params={"order_no":number}).json()["items"][0]
            assert ref["pay_status"]=="PAID" and ref["out_trade_no"]==number
            assert client.get("/api/hope/orders/mine",params={"order_no":number,"before":"fixture-new-1"}).status_code==422
            _enter(client,"/h5","postmerge-other-buyer")
            assert client.get("/api/hope/orders/mine",params={"order_no":number}).status_code==404
            assert client.get("/api/hope/orders/mine",params={"before":first["next_before"]}).status_code==404
        run("hope_postmerge_journeys.cjs",HOPE_POSTMERGE_CASE="history",HOPE_HISTORY_ORDER=number)
