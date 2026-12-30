"""Contract editions, signed actions and unauthenticated public reading."""
from datetime import datetime, timedelta
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

from app.hope.agreements import DOCUMENTS, PRIVACY_VERSION, text_copy
from app.hope.clock import BJ_TZ, Clock, order_deadline
from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m5_http_e2e import _enter, _csrf


def test_public_and_downloadable_text_matches_each_edition():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        with TestClient(create_hope_app(cfg), base_url=cfg.public_base_url) as client:
            op = client.get("/h5/legal/operator")
            assert op.status_code == 200 and "北京市昌平区西关路20号1号楼11层1-1206" in op.text
            assert "https://yuanmankeji.com/#contact" in op.text
            privacy = client.get("/h5/privacy")
            assert privacy.text == client.get("/h5/legal/privacy-v2").text
            assert "未发送文字" in privacy.text and "撤回同意" in privacy.text and "14 周岁" in privacy.text
            assert not client.cookies
            for key, (title, version, sections) in DOCUMENTS.items():
                page = client.get("/h5/legal/" + key)
                assert page.status_code == 200 and title in page.text and version in page.text
                assert "no-store" in page.headers["cache-control"]
                assert page.headers["referrer-policy"] == "no-referrer"
                for heading, _ in sections:
                    assert heading in page.text
                copy = client.get("/h5/legal/" + key + ".txt")
                assert copy.text == text_copy(key)
                assert "attachment" in copy.headers["content-disposition"]
                for response in [page, copy]:
                    assert "西关路" not in response.text and "@yuanmankeji.com" not in response.text
            for path in ("operator.txt", "unknown", "unknown.txt", "vendor-v2.js"):
                assert client.get("/h5/legal/" + path).status_code == 404
            for path in ("/h5/app", "/h5/bind", "/h5/activate"):
                r = client.get(path)
                assert r.status_code == 200 and "/h5/privacy" in r.text
                assert "西关路" not in r.text and "HOPE_VENDOR_TERMS" not in r.text


def test_new_receipt_cannot_relabel_historical_orders():
    now = datetime(2026, 12, 25, 12, tzinfo=BJ_TZ)
    for edition, hours in (("V3", 72), ("V4", 720), ("V5", 720), ("V6", 720)):
        assert order_deadline({"after_sales_terms_version": f"HOPE_AFTERSALES_{edition}_2026"}, now) == now + timedelta(hours=hours)
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        app = create_hope_app(cfg, clock=Clock(now))
        with TestClient(app, base_url=cfg.public_base_url) as client:
            headers = _csrf(_enter(client, "/h5", "terms-synthetic-user"))
            q = client.get("/api/hope/checkout/quote").json()
            fields = dict(quote_day=q["quote_day"], checkout_intent="check-current-text",
                          seat_count=2, return_entry_saved=True, unlock_date=q["unlock_date_default"],
                          terms_version=q["after_sales_terms_version"], agreed_after_sales=True)
            request = lambda **extra: client.post("/api/hope/orders", headers=headers, json=fields | extra)
            # An old page can re-fetch the V6 quote, but cannot display the V6 agreement.
            old = "HOPE_AFTERSALES_V5_2026"
            for override in ({"terms_version": old}, {}, {"displayed_terms_version": old}):
                rejected = request(**override)
                assert rejected.status_code == 409 and "刷新整个页面" in rejected.text
                assert rejected.headers["X-Hope-Error"] == "CHECKOUT_PAGE_CHANGED"
            fields["displayed_terms_version"] = AFTER_SALES_TERMS_VERSION
            stale_quote = request(terms_version=old)
            assert stale_quote.status_code == 409 and stale_quote.headers["X-Hope-Error"] == "CHECKOUT_TERMS_CHANGED"
            assert request(agreed_after_sales=False).status_code == 400
            assert not client.get("/api/hope/orders/mine").json()["items"]
            with app.state.hope_pg.transaction("api") as conn:
                assert not conn.execute("SELECT 1 FROM audit_events WHERE event_type='TERMS_ACCEPTED'").fetchone()
            created = request().json()
            assert created["purchase_edition"] == "purchase-v6"
            assert request().json()["out_trade_no"] == created["out_trade_no"]
            del fields["displayed_terms_version"]
            assert request(terms_version=old).json()["out_trade_no"] == created["out_trade_no"]
            assert client.get("/api/hope/orders/mine").json()["items"][0]["purchase_edition"] == "purchase-v6"
            with app.state.hope_pg.transaction("api") as conn:
                events = conn.execute("SELECT metadata_json FROM audit_events WHERE event_type='TERMS_ACCEPTED'").fetchall()
                assert len(events) == 1
                assert events[0]["metadata_json"] == {
                    "version": AFTER_SALES_TERMS_VERSION,
                    "privacy_notice": PRIVACY_VERSION, "action": "checkout",
                    "sha256": hashlib.sha256(text_copy("purchase-v6").encode()).hexdigest(),
                }


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="local Chromium required")
def test_mobile_reads_without_claiming_or_ordering():
    with local_browser_server() as (_, run):
        run("hope_agreements.cjs")


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="local Chromium required")
@pytest.mark.parametrize("edition", ["v4", "v5"])
def test_mobile_requires_current_page_and_preserves_original_terms(monkeypatch,edition):
    from app.hope import orders
    from app.hope.auth import resolve_or_create_user

    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, cfg = state.hope_pg, state.hope_cfg
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="prior-terms-buyer", now=clock.now_utc())
        intent = "ci_" + "a" * 24
        old = "HOPE_AFTERSALES_"+edition.upper()+"_2026"
        with monkeypatch.context() as historical:
            historical.setattr(orders, "AFTER_SALES_TERMS_VERSION", old)
            original = orders.create_order(
                pg, state.hope_pay_gw, cfg, clock, buyer_user_id=buyer["id"], buyer_openid=buyer["openid"],
                seat_count=2, unlock_date_str="2027-12-24", checkout_intent=intent, entry_source="ORGANIC",
                agreed_after_sales=True, return_entry_saved=True,
            )
        assert original["purchase_edition"] == "purchase-"+edition
        run("hope_checkout_editions.cjs", ORIGINAL_EDITION=edition, ORIGINAL_INTENT=intent, ORIGINAL_ORDER=original["out_trade_no"])
        with pg.transaction("api") as conn:
            assert conn.execute("SELECT pay_status, after_sales_terms_version FROM orders").fetchall() == [
                {"pay_status": "UNPAID", "after_sales_terms_version": old}]
            assert not conn.execute("SELECT 1 FROM audit_events WHERE event_type='TERMS_ACCEPTED'").fetchone()


def test_archived_signed_copies_unchanged_and_current_routes_distinct():
    expected={
        'purchase-v5':'19c46a6122e2d2010b1aada19d2c0e2bfc3cc0eafb035073b2691bedd90c5ab5',
        'vendor-v1':'3fc378b715797d231b67fdd472eaff28b5770f307d8351b58a226f79ded4229a',
        'privacy-v1':'42c9373f4ddfcf395e736e11b442ae7aab176d5b23527f557ab760cb8c06e27a',
    }
    for key, digest in expected.items():
        assert hashlib.sha256(text_copy(key).encode()).hexdigest()==digest
    for key in ('purchase-v6','privacy-v2'):
        assert '管理提醒与个人信息' in text_copy(key)
        assert '历史记录中可按笔申请' not in text_copy(key)
    contract=text_copy('purchase-v6')
    assert '原则上不予退款' in contract and '依法或依约应退的除外' in contract
    assert '未领取邀请停止使用' in contract and '适用预付式消费司法解释' in contract
    assert '预计自付款成功起 3 分钟' in text_copy('vendor-v2')
    assert '历史记录中已有' in text_copy('privacy-v2')
