"""Narrow regression proofs for the agreed front-end corrections; no live provider calls."""
import re

import pytest

from fastapi.testclient import TestClient
from starlette.requests import Request

from app.hope.auth import h5_oauth_cookie_name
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
            assert c.get(film, headers={"Range":"bytes=999999999-"}).status_code == 416
            assert c.get("/h5/media/daylight.mp4", headers={"Range":"bytes=0-31"}).content == response.content
            base = c.get(bundle+"j/legacy.css")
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
