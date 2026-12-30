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
            assert 'href="https://beian.miit.gov.cn/"' in op.text and "京ICP备2024069371号-3" in op.text
            assert op.text.count("<a ") == 1 and "gsxt.gov.cn" not in op.text
            buyer = client.get("/h5/legal/purchase-v7")
            assert buyer.text.count("<a ") == 1 and 'download href="/h5/legal/purchase-v7.txt"' in buyer.text
            privacy = client.get("/h5/privacy")
            assert privacy.text == client.get("/h5/legal/privacy-v3").text
            assert "<a " not in privacy.text and 'class="legal-actions"' not in privacy.text
            for published in (buyer, privacy, op):
                assert "xiaogailv@yuanmankeji.com" in published.text
                for forbidden in ("元漫科技官网", "管理提醒与个人信息", "view=privacy", "按笔申请", "收礼人可在", "求助"):
                    assert forbidden not in published.text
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
                    assert "西关路" not in response.text
                    assert ("xiaogailv@yuanmankeji.com" in response.text) == (key in {"purchase-v7", "privacy-v3", "vendor-v3"})
            for path in ("operator.txt", "unknown", "unknown.txt", "vendor-v3.js"):
                assert client.get("/h5/legal/" + path).status_code == 404
            for path in ("/h5/app", "/h5/bind", "/h5/activate"):
                r = client.get(path)
                assert r.status_code == 200 and "/h5/privacy" in r.text
                assert "西关路" not in r.text and "HOPE_VENDOR_TERMS" not in r.text


def test_new_receipt_cannot_relabel_historical_orders():
    now = datetime(2026, 12, 25, 12, tzinfo=BJ_TZ)
    for edition, hours in (("V3", 72), ("V4", 720), ("V5", 720), ("V6", 720), ("V7", 720)):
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
            # An old page can re-fetch the current quote, but cannot display its agreement.
            old = "HOPE_AFTERSALES_V6_2026"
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
            assert created["purchase_edition"] == "purchase-v7"
            assert request().json()["out_trade_no"] == created["out_trade_no"]
            del fields["displayed_terms_version"]
            assert request(terms_version=old).json()["out_trade_no"] == created["out_trade_no"]
            assert client.get("/api/hope/orders/mine").json()["items"][0]["purchase_edition"] == "purchase-v7"
            with app.state.hope_pg.transaction("api") as conn:
                events = conn.execute("SELECT metadata_json FROM audit_events WHERE event_type='TERMS_ACCEPTED'").fetchall()
                assert len(events) == 1
                assert events[0]["metadata_json"] == {
                    "version": AFTER_SALES_TERMS_VERSION,
                    "privacy_notice": PRIVACY_VERSION, "action": "checkout",
                    "sha256": hashlib.sha256(text_copy("purchase-v7").encode()).hexdigest(),
                }


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="local Chromium required")
def test_mobile_reads_without_claiming_or_ordering():
    with local_browser_server() as (_, run):
        run("hope_agreements.cjs")


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="local Chromium required")
@pytest.mark.parametrize("edition", ["v4", "v5", "v6"])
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
        'vendor-v2':'730e646460feec7dba88b64ad98b4c0c249dbc628ff47c1d4cca68a52bf56bbe',
        'purchase-v6':'68d5b38e9ba85a9fddc926bfbf3140710ffcad76c17a4c6b5a732132a421df6c',
        'privacy-v2':'d61211796e7a88ed731c0983b3417c8d612ed0128f66cbe87bc4bfaa929674c7',
        'purchase-v5':'19c46a6122e2d2010b1aada19d2c0e2bfc3cc0eafb035073b2691bedd90c5ab5',
        'vendor-v1':'3fc378b715797d231b67fdd472eaff28b5770f307d8351b58a226f79ded4229a',
        'privacy-v1':'42c9373f4ddfcf395e736e11b442ae7aab176d5b23527f557ab760cb8c06e27a',
    }
    for key, digest in expected.items():
        assert hashlib.sha256(text_copy(key).encode()).hexdigest()==digest
    contract=text_copy('purchase-v7')
    notice=text_copy('privacy-v3')
    for forbidden in ('10 元', '5 元', '6 人', '500 份', 'DeepSeek', '50 次', '预计', '工作日'):
        assert forbidden not in contract
    assert all(item in contract for item in ('经你确认的订单', '30 天', '7 天', '不另收费', 'AI 生成', '依法或依约应退的除外'))
    assert '未用名额和未领取邀请失效' in contract and '适用预付式消费司法解释' in contract
    vendor=text_copy('vendor-v3')
    assert '预计自付款成功起 3 分钟' in vendor
    assert 'xiaogailv@yuanmankeji.com' in vendor and '管理提醒与个人信息' not in vendor
    assert '元漫科技官网' not in vendor
    assert all(item in notice for item in ('未发送文字', '去标识化', '杭州深度求索', 'privacy@deepseek.com', '删除', '发邮件'))
    assert '工作日' not in notice
