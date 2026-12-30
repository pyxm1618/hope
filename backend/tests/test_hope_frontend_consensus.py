"""Narrow regression proofs for the agreed front-end corrections; no live provider calls."""
import re
import hashlib

import pytest

from fastapi.testclient import TestClient
from starlette.requests import Request

from app.hope.auth import build_oauth_redirect, h5_oauth_cookie_name
from app.hope.public_ui import PublicUi
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings


def test_public_asset_versions_and_no_store_html():
    with isolated_test_schema() as dsn:
        with TestClient(create_hope_app(make_test_hope_settings(dsn))) as c:
            for page in ("/h5/app", "/h5/admin", "/h5/admin/bills", "/h5/cases", "/h5/activate"):
                html = c.get(page, headers={"Accept-Encoding": "gzip"})
                assert html.status_code == 200 and html.headers["content-encoding"] == "gzip"
                assert "no-store" in html.headers["cache-control"]
                if page != "/h5/app":
                    assert "daylight.mp4" not in html.text  # do not transfer the consumer artwork manifest
                for asset in re.findall(r'(?:href|src)="(/h5/static/v/[^"]+)"', html.text):
                    response = c.get(asset, headers={"Accept-Encoding":"gzip"})
                    assert response.status_code == 200 and "immutable" in response.headers["cache-control"]
            html = c.get("/h5/app").text
            bundle = re.search(r'(/h5/static/v/[a-f0-9]{24}/)app.js', html).group(1)
            film = re.search(r"/h5/static/v/[a-f0-9]{24}/j/assets/daylight.mp4", html).group(0)
            response = c.get(film, headers={"Range":"bytes=0-31"})
            assert response.status_code == 206 and len(response.content) == 32
            assert response.headers["content-range"].startswith("bytes 0-31/")
            assert response.headers["accept-ranges"] == "bytes" and "immutable" in response.headers["cache-control"]
            assert response.headers["content-type"] == "video/mp4"
            assert b"ftyp" in response.content
            assert hashlib.sha256(c.get(film).content).hexdigest()[:24] == film.split("/")[4]
            still = re.search(r"/h5/static/v/[a-f0-9]{24}/j/assets/daylight.jpg", html).group(0)
            jpg = c.get(still)
            assert jpg.status_code == 200 and jpg.headers["content-type"] == "image/jpeg" and jpg.content.startswith(b"\xff\xd8")
            assert hashlib.sha256(jpg.content).hexdigest()[:24] == still.split("/")[4]
            poster = re.search(r"/h5/static/v/[a-f0-9]{24}/[^&\" ]+?\.png", html).group(0)
            icon = c.get(poster)
            assert icon.status_code == 200 and icon.headers["content-type"] == "image/png"
            assert icon.content.startswith(b"\x89PNG") and hashlib.sha256(icon.content).hexdigest()[:24] == poster.split("/")[4]
            assert c.get(film.replace(film.split("/")[4], "0"*24)).status_code == 404
            assert c.get(film, headers={"Range":"bytes=999999999-"}).status_code == 416
            assert c.get("/h5/media/daylight.mp4", headers={"Range":"bytes=0-31"}).content == response.content
            base = c.get(bundle+"j/shared.css")
            assert "@import" not in base.text and base.text.startswith("@layer base")
            assert c.get(bundle+"index.html").status_code == 404
            assert c.get("/api/hope/session").headers["cache-control"].startswith("no-store")


def test_public_asset_content_key_stable_when_unrelated_script_edited(tmp_path):
    (tmp_path/"font.woff2").write_bytes(b"unchanged fixture font")
    (tmp_path/"ui.js").write_text("const a=1;")
    (tmp_path/"ui.css").write_text("span{background:url(font.woff2)}")
    assets={"font.woff2","ui.js","ui.css"}
    def create():
        return PublicUi(tmp_path,assets,{"woff2":"font/woff2","js":"application/javascript","css":"text/css"},
                        {"Cache-Control":"no-store"},pages={})
    old=create()
    (tmp_path/"ui.js").write_text("const a=2;")
    new=create()
    assert old.version != new.version and old.path("font.woff2")==new.path("font.woff2")
    assert old.path("font.woff2").encode() in new.payloads["ui.css"]
    # Versioned bytes cannot change under the old in-process identity.
    (tmp_path/"font.woff2").write_bytes(b"changed fixture font")
    later=create()
    assert later.path("font.woff2")!=old.path("font.woff2")
    request=Request({"type":"http","headers":[]})
    version=old.stable["font.woff2"]
    assert old.asset(request,version,"font.woff2").body==b"unchanged fixture font"


def test_activation_authorization_handoff_no_raw_credential_in_url_or_client_storage():
    token="activation_fixture_only_0123456"
    with isolated_test_schema() as dsn:
        cfg=make_test_hope_settings(dsn)
        app=create_hope_app(cfg)
        with TestClient(app,base_url=cfg.public_base_url) as c:
            path="/h5/activate/login"
            fail=c.post(path,json={"token":token},headers={"Origin":"https://unrelated.invalid"})
            assert fail.status_code==403 and token not in fail.text
            response=c.post(path,json={"token":token},headers={"Origin":cfg.public_base_url})
            assert response.status_code==200 and token not in response.text
            assert "HttpOnly" in response.headers["set-cookie"] and "Max-Age=300" in response.headers["set-cookie"]
            assert c.cookies.get(h5_oauth_cookie_name(cfg))
            target=response.json()["authorization_url"]
            assert token not in target
            callback=c.get(target,follow_redirects=False)
            assert callback.status_code==303 and callback.headers["location"]==f"/h5/activate#{token}"
            assert "no-store" in callback.headers["cache-control"]
            assert not c.cookies.get(h5_oauth_cookie_name(cfg))
            assert c.get(target,follow_redirects=False).status_code==400
            script=c.get("/h5/static/code_activation.js").text
            assert "sessionStorage.setItem" not in script


def test_browser_frontend_consensus():
    import os

    import pytest
    from app.hope import codes_ops
    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE") != "1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server() as (clock, run):
        state = run.app.state
        pg = state.hope_pg
        batch = codes_ops.make_batch(pg,clock,request_id="frontend-handoff",name="隔离测试",location="",
                                    prefix="FRONT",count=1,actor="fixture")
        code = batch["items"][0]["code"]
        codes_ops.change_code(pg,clock,code=code,version=1,action="deliver",name="隔离摊位",
                              delivered_at=clock.now_utc(),actor="fixture")
        invite=codes_ops.change_code(pg,clock,code=code,version=2,action="invite",actor="fixture")
        run("hope_frontend_consensus.cjs", HOPE_ACTIVATION_FIXTURE=invite["activation_token"],
            HOPE_OPS_PASS=state.hope_cfg.admin_password)


@pytest.mark.parametrize("role", ("cases", "bills"))
@pytest.mark.parametrize("status", (401, 403))
@pytest.mark.parametrize("fallback", (0, 1), ids=("native", "fallback"))
def test_ops_dialog_cleared_on_expired_cases_and_bills_session(role, status, fallback):
    import os

    import pytest
    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE") != "1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server() as (_, run):
        run("hope_ops_dialog_session.cjs", HOPE_OPS_DIALOG_ROLE=role, HOPE_OPS_DIALOG_STATUS=str(status),
            HOPE_OPS_DIALOG_FALLBACK=str(fallback))


@pytest.mark.parametrize("mode", ("retention", "validation", "unicode", "unknown", "scope"))
def test_v2_invitation_editor_draft_and_input_boundaries(mode):
    import os

    from tests.test_hope_h5_browser_smoke import local_browser_server

    if os.getenv("HOPE_BROWSER_SMOKE") != "1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server() as (_, run):
        run("hope_gift_draft_boundaries.cjs", HOPE_GIFT_DRAFT_CASE=mode)


@pytest.mark.parametrize("mode", ("alert", "difference", "case", "inventory"))
def test_operator_text_boundaries_real_api(mode):
    import os
    from datetime import date, datetime

    from app.hope.auth import resolve_or_create_user
    from app.hope.bill_reconcile import apply_bill
    from app.hope.clock import BJ_TZ
    from tests.test_hope_h5_browser_smoke import local_browser_server
    from tests.test_hope_m4_ai_sms_ops import _buy_paid
    from tests.test_hope_operator_bills import _txfile

    if os.getenv("HOPE_BROWSER_SMOKE") != "1":
        pytest.skip("requires isolated local Chromium")
    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, cfg = state.hope_pg, state.hope_cfg
        args = {}
        if mode == "alert":
            now = clock.now_utc()
            with pg.transaction() as conn:
                conn.execute("""INSERT INTO hope_financial_watch(mchid,appid,signal,event_key,order_ref,local_state,
                                first_seen_at,last_seen_at,updated_at) VALUES(%s,%s,'ORDER_CLOSE_REVIEW','text-fixture-alert',
                                'fixture-original','UNPAID',%s,%s,%s)""",
                             (cfg.wxpay_mchid,cfg.wx_appid,now,now,now))
        elif mode == "difference":
            clock.set(datetime(2026,12,25,0,1,tzinfo=BJ_TZ))
            day = date(2026,12,24)
            raw = _txfile(cfg.wxpay_mchid,cfg.wx_appid)
            preview = apply_bill(pg,cfg,clock,"TRANSACTION",day,raw,None,operator="fixture")
            apply_bill(pg,cfg,clock,"TRANSACTION",day,raw,preview["file_digest"],operator="fixture")
        elif mode == "case":
            with pg.transaction() as conn:
                user = resolve_or_create_user(conn,cfg,openid="operator-text-fixture",now=clock.now_utc())
            order = _buy_paid(pg,state.hope_pay_gw,cfg,clock,user)
            args["HOPE_OPERATOR_CASE_ORDER"] = str(order["out_trade_no"])
        run("hope_operator_text_boundaries.cjs", HOPE_OPERATOR_TEXT_MODE=mode,
            HOPE_OPS_PASS=cfg.admin_password, **args)
        if mode == "inventory":
            with pg.transaction() as conn:
                row=conn.execute("SELECT name,location FROM code_batches").fetchone()
                assert row == {"name": "🔎"+"记"*57+"批次", "location":"🔎"+"记"*97+"地点"}


def test_activation_consent_is_bound_to_invite_session_and_exact_callback():
    from app.hope import codes_ops

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg)
        with TestClient(app, base_url=cfg.public_base_url) as c:
            pg, clock = app.state.hope_pg, app.state.hope_clock
            batch = codes_ops.make_batch(pg, clock, request_id="consent-before-login", name="隔离验收",
                                         location="", prefix="LOCAL", count=2, actor="fixture")
            tokens = []
            for item in batch["items"]:
                codes_ops.change_code(pg, clock, code=item["code"], version=1, action="deliver",
                                      name="不在登录前展示", delivered_at=clock.now_utc(), actor="fixture")
                invite = codes_ops.change_code(pg, clock, code=item["code"], version=2,
                                               action="invite", actor="fixture")
                tokens.append(invite["activation_token"])
            first, second = tokens
            origin = {"Origin": cfg.public_base_url}
            path = "/h5/activate"
            assert c.post(path, json={"token": first}).status_code == 403
            brief = c.post(path, headers=origin, json={"token": first})
            assert brief.status_code == 200 and "no-store" in brief.headers["cache-control"]
            assert set(brief.json()) == {"label", "expires_at", "server_now"}
            assert brief.json()["label"] == batch["items"][0]["label"]
            assert c.post("/api/hope/vendor/activation/apply", json={"token": first,"agreed":True}).status_code == 401

            previous = {"token": first, "agreed": True}
            assert c.post(path+"/login", headers=origin, json=previous).status_code == 409
            accepted = {**previous, "terms_version": "HOPE_VENDOR_V3_2026"}
            handoff = c.post(path+"/login", headers=origin, json=accepted)
            assert handoff.status_code == 200
            callback = handoff.json()["authorization_url"]
            assert first not in callback
            landing = c.get(callback, follow_redirects=False)
            assert landing.status_code == 303 and landing.headers["location"] == path+"#"+first
            assert not c.cookies.get(h5_oauth_cookie_name(cfg))
            assert c.get(callback+"x", follow_redirects=False).status_code == 400
            retry = c.get(callback, follow_redirects=False)
            assert retry.status_code == 303 and retry.headers["location"] == landing.headers["location"]
            assert "set-cookie" not in retry.headers
            with pg.transaction() as db:
                assert db.execute("SELECT count(*) AS n FROM hope_h5_sessions").fetchone()["n"] == 1
                assert db.execute("SELECT count(*) AS n FROM code_activation_applications").fetchone()["n"] == 0
            def preview(token, version=accepted["terms_version"]):
                csrf = c.get("/api/hope/session").json()["csrf"]
                return c.post("/api/hope/vendor/activation/preview", headers={"X-Hope-CSRF": csrf},
                              json={"token": token, "agreed": False, "terms_version": version})
            resumed = preview(first).json()
            assert resumed["resume"] is True and resumed["resume_terms_version"] == accepted["terms_version"]
            assert preview(first, "").json()["resume"] is False
            assert preview(first, "older").json()["resume"] is False
            assert preview(second).json()["resume"] is False
            c.get("/h5?mock_openid=other-synthetic-user")
            assert c.get(callback, follow_redirects=False).status_code == 400
            assert preview(first).json()["resume"] is False
            # A previous release signed the invitation before the browser returned.
            for version in ("", "HOPE_VENDOR_OLD"):
                target, cookie = build_oauth_redirect(
                    cfg, entry="ORGANIC", return_to=f"{path}?token={first}&agreed=1",
                    activation_terms_version=version,
                )
                c.cookies.set(h5_oauth_cookie_name(cfg), cookie)
                landing = c.get(target, follow_redirects=False)
                assert landing.status_code == 303 and landing.headers["location"] == path+"#"+first
                pending = preview(first).json()
                assert pending["resume"] is False and "resume_terms_version" not in pending
            clock.advance(minutes=16)
            assert c.post(path, headers=origin, json={"token": first}).status_code == 404
            assert c.post(path+"/login", headers=origin, json=accepted).status_code == 404
            assert preview(first).status_code == 404
