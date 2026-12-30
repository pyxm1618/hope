"""No outside traffic. Exercise the real H5 routes against disposable PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
import json
import os
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.hope.clock import BJ_TZ
from app.hope.auth import resolve_or_create_user
from app.hope.wechat_once import CALLBACK
from app.hope.wechat_reminder import TemplateProvider, approved_profile
from tests.pg_test_helper import seal_test_buyer
from test_hope_m4_ai_sms_ops import _buy_paid
from test_hope_m5_http_e2e import _enter
from test_hope_wechat_reminder import setup, choice


def attach(state, calls):
    cfg = state.hope_cfg
    template = dict(template_id="synthetic-once", title="订阅模板消息", content="{{content.DATA}}")
    profile = dict(template, mode="one_time", account="元漫科技", appid=cfg.wx_appid,
                   approved_for_unlock=True, send_permission_verified=True)
    fixture = replace(cfg, base=replace(cfg.base, mock_mode=False, public_base_url="https://fixture.invalid"),
                      wx_unlock_profile=json.dumps(profile))
    for change in ({"mode": "ordinary"}, {"appid": "other"}, {"content": "{{wrong.DATA}}"},
                   {"approved_for_unlock": False}, {"send_permission_verified": False}):
        assert approved_profile(replace(fixture, wx_unlock_profile=json.dumps(profile | change))) is None
    assert approved_profile(replace(cfg, wx_unlock_profile=json.dumps(profile))) is None

    def reply(req):
        assert req.url.host == "api.weixin.qq.com"
        if req.url.path == "/cgi-bin/stable_token":
            assert json.loads(req.content)["force_refresh"] is False
            return httpx.Response(200, json={"access_token": "fixture", "expires_in": 7200})
        if req.url.path == "/cgi-bin/template/get_all_private_template":
            return httpx.Response(200, json={"template_list": [] if calls.get("missing") else [template]})
        assert req.method == "POST" and req.url.path == "/cgi-bin/message/template/subscribe"
        payload = json.loads(req.content)
        assert payload["touser"] == "fixture-owner" and payload["template_id"] == "synthetic-once"
        assert payload["url"] == "https://fixture.invalid/h5" and 0 < len(payload["title"]) <= 15
        assert payload["data"] == {"content": {"value": "一年前的愿望，今天可以打开了。请用原微信打开「我的愿望」。"}}
        calls.setdefault("sent", []).append(payload["scene"])
        if calls.get("timeout"):
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, json=calls.get("reply", {"errcode": 0, "errmsg": "ok"}))

    service = state.wechat_reminders
    service.provider = TemplateProvider(fixture, approved_profile(fixture), transport=httpx.MockTransport(reply))
    service.heartbeat()
    return service


def begin(client, path):
    response = client.post(path, json=choice)
    assert response.status_code == 200 and response.json()["status"] == "REQUIRES_CONFIRMATION"
    url = urlsplit(response.json()["authorization_url"])
    assert (url.scheme, url.netloc, url.path, url.fragment) == ("https", "mp.weixin.qq.com", "/mp/subscribemsg", "wechat_redirect")
    fields = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert fields.pop("redirect_url") == "https://fixture.invalid" + CALLBACK
    assert fields.pop("action") == "get_confirm" and fields.pop("appid") == "wx1234567890abcdef"
    assert 0 <= int(fields["scene"]) <= 10000 and fields["reserved"].isalnum()
    assert set(fields) == {"scene", "reserved", "template_id"}
    return dict(fields, openid="fixture-owner", action="confirm")


def back(client, params, suffix=""):
    response = client.get(CALLBACK+suffix, params=params, follow_redirects=False)
    assert response.status_code == 303 and response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["location"].startswith("/h5/app?view=home#reminder=")
    assert "no-store" in response.headers["cache-control"]
    receipt = response.headers["location"].split("#reminder=")[1]
    assert receipt.isalnum()
    return receipt


def read(client, receipt):
    return client.post("/api/hope/wechat-reminder/result", json={"receipt": receipt}).json()["status"]


@pytest.mark.parametrize("action", ["decline", "missing", "wrong-owner", "wrong-template", "wrong-scene",
                                     "wrong-action", "expired", "new-session", "tamper", "duplicate", "newer"])
def test_invalid_or_declined_never_enable(setup, action):
    state, client, clock, path = setup
    calls = {}
    service = attach(state, calls)
    params = begin(client, path)
    if action == "decline":
        params.pop("openid")
        params["action"] = "cancel"
    elif action == "missing":
        params.pop("openid")
    elif action == "expired":
        clock.advance(minutes=6)
        service.heartbeat()
    elif action == "wrong-owner":
        params["openid"] = "different"
    elif action == "wrong-template":
        params["template_id"] = "different"
    elif action == "wrong-scene":
        params["scene"] = "9999"
    elif action == "tamper":
        params["reserved"] = "a" * 64
    elif action == "duplicate":
        params = list(params.items()) + [("action", "cancel")]
    elif action == "new-session":
        _enter(client, "/h5", "fixture-owner")
    elif action == "newer":
        assert begin(client, path)["reserved"] != params["reserved"]
    else:
        params["action"] = "other"
    receipt = back(client, params)
    if action == "decline":
        assert read(client, receipt) == "DECLINED"
    else:
        assert receipt == "unknown"
    assert client.get(path).json()["status"] == "OFF"
    assert not service.dispatch_one() and not calls


@pytest.mark.parametrize("outcome,expected", [
    ({}, "ACCEPTED"), ({"timeout": True}, "UNKNOWN"), ({"reply": {"errcode": 0}}, "UNKNOWN"),
    ({"reply": {"errcode": 43101}}, "FAILED"), ({"cancel": True}, "CANCELLED"),
])
def test_accepted_only_once_on_unlock_day(setup, outcome, expected):
    state, client, clock, path = setup
    calls = outcome.copy()
    service = attach(state, calls)
    assert client.post(path, headers={"X-Hope-CSRF": "wrong"}, json=choice).status_code == 403
    params = begin(client, path)
    assert client.get(path).json()["status"] == "OFF"
    receipt = back(client, params, "/")
    assert read(client, receipt) == "CONFIRMED" and read(client, receipt) == "UNCONFIRMED"
    assert back(client, params) == "unknown"
    assert client.get(path).json()["status"] == "ACTIVE"
    assert client.post(path, json=choice).status_code == 409
    assert not service.dispatch_one()
    if outcome.get("cancel"):
        assert client.delete(path).json()["status"] == "CANCELLED"
        assert back(client, params) == "unknown"
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: service.dispatch_one(), range(2)))
    assert not service.dispatch_one()
    assert calls.get("sent", []) == ([] if outcome.get("cancel") else [params["scene"]])
    with service.pg.transaction() as conn:
        assert conn.execute("SELECT status,msgid FROM wechat_unlock_reminders").fetchall() == [
            {"status": expected, "msgid": None}]
        assert not conn.execute("SELECT 1 FROM sms_subscriptions").fetchone()


def test_distinct_scenes_and_wrong_session(setup):
    state, client, clock, path = setup
    service = attach(state, {})
    buyer = {"id": client.get("/api/hope/session").json()["user_id"], "openid": "fixture-owner"}
    second = _buy_paid(service.pg, state.hope_pay_gw, state.hope_cfg, clock, buyer,
                       intent="second", historical=True)["experience_id"]
    seal_test_buyer(service.pg, state.hope_cfg, clock, buyer["id"], second)
    first = begin(client, path)
    other = begin(client, f"/api/hope/experiences/{second}/wechat-reminder")
    assert first["scene"] != other["scene"]
    assert read(client, back(client, first)) == "CONFIRMED"
    _enter(client, "/h5", "stranger")
    assert back(client, other) == "unknown"
    with service.pg.transaction() as conn:
        assert conn.execute("SELECT scene FROM wechat_unlock_reminders").fetchall() == [{"scene": int(first["scene"])}]


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="opt-in Chromium")
def test_browser_wechat_once():
    from tests.test_hope_h5_browser_smoke import local_browser_server
    with local_browser_server() as (clock, run):
        state = run.app.state
        service = attach(state, {})
        with service.pg.transaction() as conn:
            buyer = resolve_or_create_user(conn, state.hope_cfg, openid="fixture-owner", now=clock.now_utc())
        eid = _buy_paid(service.pg, state.hope_pay_gw, state.hope_cfg, clock, buyer)["experience_id"]
        seal_test_buyer(service.pg, state.hope_cfg, clock, buyer["id"], eid)
        run("hope_wechat_once.cjs")


def test_one_time_template_mismatch_and_existing_ordinary_authorization(setup):
    from test_hope_wechat_reminder import synthetic_provider
    state, client, clock, path = setup
    service = state.wechat_reminders
    service.provider = synthetic_provider(state.hope_cfg, dict(tokens=0, sent=0, following=1, approved=True))
    service.heartbeat()
    assert client.post(path, json=choice).json() == {"status": "ACTIVE"}
    calls = {}
    attach(state, calls)
    assert client.get(path).json()["status"] == "ACTIVE"
    assert client.post(path, json=choice).status_code == 503
    assert client.delete(path).json() == {"status": "CANCELLED"}
    calls["missing"] = True
    service.provider.template_expires = service.provider.template_retry = 0
    assert not client.get(path).json()["available"]
    assert client.post(path, json=choice).status_code == 503
    assert not calls.get("sent")
