"""Real HTTP routes and isolated PG; WeChat transport is entirely in memory."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from app.hope.wechat_reminder import TemplateProvider, approved_profile
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, seal_test_buyer
from test_hope_m4_ai_sms_ops import _buy_paid
from test_hope_m5_http_e2e import _csrf, _enter


@pytest.fixture
def setup():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 20, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as client:
            sess = _enter(client, "/h5", "fixture-owner")
            client.headers.update(_csrf(sess))
            pg = app.state.hope_pg
            buyer = {"id": sess["user_id"], "openid": "fixture-owner"}
            eid = _buy_paid(pg, app.state.hope_pay_gw, cfg, clock, buyer)["experience_id"]
            path = f"/api/hope/experiences/{eid}/wechat-reminder"
            assert client.get(path).status_code == 409
            seal_test_buyer(pg, cfg, clock, buyer["id"], eid)
            yield app.state, client, clock, path


def synthetic_provider(cfg, calls):
    template = {"template_id": "synthetic-only", "title": "模拟开封", "content": "日期{{fixtureDate.DATA}}"}
    profile = dict(template, account="元漫科技", appid=cfg.wx_appid, approved_for_unlock=True,
                   send_permission_verified=True, fields={"fixtureDate": "date"})
    simulated = replace(cfg, base=replace(cfg.base, mock_mode=False, public_base_url="https://fixture.invalid"),
                        wx_unlock_profile=json.dumps(profile))
    assert approved_profile(cfg) is None
    for change in ({"appid": "other"}, {"send_permission_verified": False}, {"fields": {"guess": "date"}}):
        assert approved_profile(replace(simulated, wx_unlock_profile=json.dumps(profile | change))) is None

    def reply(req):
        assert req.url.host == "api.weixin.qq.com"
        endpoint = req.url.path
        if endpoint == "/cgi-bin/stable_token":
            assert req.method == "POST" and json.loads(req.content)["force_refresh"] is False
            calls["tokens"] += 1
            return httpx.Response(200, json={"access_token": "fixture-only", "expires_in": 7200})
        assert req.url.params["access_token"] == "fixture-only"
        if endpoint == "/cgi-bin/user/info":
            assert req.url.params["openid"] == "fixture-owner"
            return httpx.Response(200, json={"subscribe": calls["following"], "openid": "fixture-owner"})
        if endpoint == "/cgi-bin/template/get_all_private_template":
            calls["templates"] = calls.get("templates", 0) + 1
            return httpx.Response(200, json={"template_list": [template] if calls["approved"] else []})
        assert endpoint == "/cgi-bin/message/template/send"
        assert json.loads(req.content) == {
            "template_id": "synthetic-only", "touser": "fixture-owner", "url": "https://fixture.invalid/h5",
            "data": {"fixtureDate": {"value": "2027-12-24"}},
        }
        calls["sent"] += 1
        if calls["reply"] == "timeout":
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, json=calls["reply"])

    return TemplateProvider(simulated, approved_profile(simulated), transport=httpx.MockTransport(reply))


choice = {"once_on_unlock_day": True}


def test_disabled_no_automatic_authorization_and_isolated_cancel(setup):
    state, client, clock, path = setup
    service = state.wechat_reminders
    assert client.get(path).json() == {"status": "OFF", "available": False, "following": None}
    assert client.post(path, json=choice).status_code == 503
    calls = dict(tokens=0, sent=0, following=0, approved=True)
    service.provider = synthetic_provider(state.hope_cfg, calls)
    assert client.get(path).json()["available"] is False
    service.heartbeat()
    assert client.get(path).json()["following"] is False
    assert client.post(path, json=choice).status_code == 409
    calls["following"] = 1
    assert client.get(path).json() == {"status": "OFF", "available": True, "following": True}
    assert client.post(path, json={}).status_code == 422
    assert client.post(path, json={"once_on_unlock_day": 1}).status_code == 422
    assert client.post(path, json={"once_on_unlock_day": False}).status_code == 422
    assert calls["templates"] == 1
    service.provider.template_expires = service.provider.template_retry = 0
    calls["approved"] = False
    assert client.post(path, json=choice).status_code == 503
    calls["approved"] = True
    service.provider.template_retry = 0
    assert client.post(path, json=choice).json()["status"] == "ACTIVE"
    assert client.delete(path).json()["status"] == "CANCELLED"
    assert client.post(path, json=choice).json()["status"] == "ACTIVE"
    clock.advance(minutes=4)
    assert client.get(path).json()["available"] is False
    service.provider = None
    assert client.get(path).json() == {"status": "ACTIVE", "available": False, "following": None}
    assert client.delete(path).json()["status"] == "CANCELLED"
    assert client.get(path.replace("wechat-reminder", "return-card.png")).status_code == 200
    _enter(client, "/h5", "fixture-stranger")
    assert client.get(path).status_code == 404
    assert calls["sent"] == 0 and calls["tokens"] == 1


@pytest.mark.parametrize("reply,status,count", [
    ({"errcode": 0, "msgid": 123}, "ACCEPTED", 1),
    ({"errcode": 0}, "UNKNOWN", 1),
    ({"errcode": 48001}, "FAILED", 1),
    ("timeout", "UNKNOWN", 1),
    ("unfollow", "FAILED", 0),
    ("changed", "ACTIVE", 0),
    ("late", "EXPIRED", 0),
    ("cancel", "CANCELLED", 0),
    ("interrupted", "UNKNOWN", 0),
])
def test_http_choice_to_worker_once(setup, reply, status, count):
    state, client, clock, path = setup
    service = state.wechat_reminders
    calls = dict(tokens=0, sent=0, following=1, approved=True, reply=reply)
    service.provider = synthetic_provider(state.hope_cfg, calls)
    service.heartbeat()
    for _ in range(2):
        assert client.post(path, json=choice).json() == {"status": "ACTIVE"}
    assert not service.dispatch_one()
    if reply == "cancel":
        assert client.delete(path).json()["status"] == "CANCELLED"
    if reply == "interrupted":
        with service.pg.transaction() as conn:
            conn.execute("UPDATE wechat_unlock_reminders SET status='SENDING',started_at=%s WHERE status='ACTIVE'",
                         (clock.now_utc(),))
    clock.set(datetime(2027, 12, 25 if reply == "late" else 24, tzinfo=BJ_TZ))
    service.provider.template_expires = service.provider.template_retry = 0
    calls.update(following=int(reply != "unfollow"), approved=reply != "changed")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: service.dispatch_one(), range(2)))
    assert not service.dispatch_one()
    assert calls["sent"] == count and calls["tokens"] == 1
    with service.pg.transaction() as conn:
        assert conn.execute("SELECT status,msgid FROM wechat_unlock_reminders").fetchall() == [
            {"status": status, "msgid": "123" if status == "ACCEPTED" else None}]
        assert not conn.execute("SELECT 1 FROM sms_subscriptions").fetchone()
    assert client.post(path, json=choice).status_code == 409


def test_read_only_check_retry_and_cancellation_during_preflight(setup, monkeypatch):
    state, client, clock, path = setup
    service = state.wechat_reminders
    calls = dict(tokens=0, sent=0, following=1, approved=True, reply={"errcode": 0, "msgid": 123})
    service.provider = synthetic_provider(state.hope_cfg, calls)
    service.heartbeat()
    assert client.post(path, json=choice).status_code == 200
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    calls["following"] = None
    assert not service.dispatch_one()
    assert calls["sent"] == 0
    clock.advance(minutes=2)

    def cancel_when_checking(_):
        assert client.delete(path).json() == {"status": "CANCELLED"}
        return True

    monkeypatch.setattr(service.provider, "follows", cancel_when_checking)
    assert service.dispatch_one()
    assert calls["sent"] == 0
    assert not service.dispatch_one()


@pytest.mark.parametrize("removed", [False, True])
def test_preflight_recovers_before_send_and_removed_content_is_never_sent(setup, removed):
    state, client, clock, path = setup
    service = state.wechat_reminders
    calls = dict(tokens=0, sent=0, following=1, approved=True, reply={"errcode": 0, "msgid": 123})
    service.provider = synthetic_provider(state.hope_cfg, calls)
    service.heartbeat()
    assert client.post(path, json=choice).status_code == 200
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    calls["following"] = None
    assert not service.dispatch_one()
    calls["following"] = 1
    if removed:
        with service.pg.transaction() as conn:
            conn.execute("UPDATE sealed_wishes SET deleted_by_owner=TRUE WHERE experience_id=%s",
                         (int(path.split("/")[-2]),))
    assert not service.dispatch_one()
    clock.advance(minutes=2)
    assert service.dispatch_one()
    assert calls["sent"] == (0 if removed else 1)
    assert not service.dispatch_one()

@pytest.mark.parametrize("second",["ok","invalid","timeout","cancel"])
def test_recheck_after_one_definite_token_rejection(setup,second):
    state,c,clock,path=setup
    service=state.wechat_reminders
    calls=dict(tokens=0,sent=0,following=1,approved=True,reply={"errcode":42001})
    service.provider=synthetic_provider(state.hope_cfg,calls);service.heartbeat()
    assert c.post(path,json=choice).status_code==200
    clock.set(datetime(2027,12,24,tzinfo=BJ_TZ));service.dispatch_one()
    if second=="cancel": assert c.delete(path).status_code==200
    calls["reply"]={"errcode":0,"msgid":66} if second=="ok" else "timeout" if second=="timeout" else {"errcode":42001}
    clock.advance(seconds=65);service.dispatch_one();clock.advance(minutes=5);service.dispatch_one()
    with service.pg.transaction() as con:
        r=con.execute("select status from wechat_unlock_reminders").fetchone()
    assert r["status"]==dict(ok="ACCEPTED",invalid="FAILED",timeout="UNKNOWN",cancel="CANCELLED")[second]
    assert calls["sent"]==(1 if second=="cancel" else 2)
