"""User-entry regressions for the post-merge findings; mock suppliers, loopback PostgreSQL and Chromium only."""
from datetime import datetime
import os

import pytest
import httpx

from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.sms import (
    MAX_SMS_QUERY_ATTEMPTS, MAX_SMS_SEND_ATTEMPTS, MockSmsProvider,
    SmsReminderService, TencentCloudSmsProvider,
)
from tests.pg_test_helper import make_test_hope_settings, observed_draft_version, guide_test_wish
from tests.test_hope_h5_browser_smoke import local_browser_server
from typing import Any
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from tests.pg_test_helper import create_historical_order
from tests.test_hope_m5_http_e2e import _enter

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium")


def _buy_experience(pg, pay_gw, cfg, clock, buyer: dict[str, Any], seat_count: int = 2, unlock: str = "2027-12-24", intent: str = "ci_1", *, historical: bool = False) -> dict[str, Any]:
    create = create_historical_order if historical else create_order
    o = create(
        pg, pay_gw, cfg, clock,
        buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
        seat_count=seat_count, unlock_date_str=unlock, checkout_intent=intent,
        agreed_after_sales=True, entry_source="ORGANIC",
    )
    paid = confirm_payment_from_wx_payload(
        pg, cfg, clock,
        resource={
            "appid": cfg.wx_appid,
            "mchid": cfg.wxpay_mchid,
            "out_trade_no": o["out_trade_no"],
            "transaction_id": f"TX_{o['out_trade_no']}",
            "trade_state": "SUCCESS",
            "payer": {"openid": buyer["openid"]},
            "amount": {"total": o["amount_fen"], "payer_total": o["amount_fen"], "currency": "CNY"},
            "success_time": clock.now_bj().replace(microsecond=0).isoformat(),
        },
    )
    assert paid["pay_status"] == "PAID"
    return paid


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
        guide_test_wish(pg,cfg,clock,buyer["id"],seat)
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
            clock.set(datetime(2026,12,day,21,30,tzinfo=BJ_TZ))
            paid=_buy_experience(pg,gw,cfg,clock,buyer,unlock=f"2027-12-{day}",intent=f"seed-history-{marker.lower()}",historical=day!=24)
            eid=paid["experience_id"]
            own=ex.list_my_wishes(pg,clock,user_id=buyer["id"],experience_id=eid)["items"][0]
            guide_test_wish(pg,cfg,clock,buyer["id"],own["my_seat_id"])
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
        run("hope_pr8_older_order.cjs",HOPE_HISTORY_ORDER=number)
