from dataclasses import replace
import secrets
import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.wechat_pay import WeChatPayGateway, WeChatPayType
from test_e2e_flow import _build_test_settings, _admin_headers


def test_web_qr_checkout_and_attribution(tmp_path):
    cfg = replace(_build_test_settings(tmp_path), wx_channel="h5")
    app = create_app(cfg, enable_scheduler=False)
    with TestClient(app, base_url=cfg.public_base_url) as vendor, TestClient(app, base_url=cfg.public_base_url) as buyer:
        headers = _admin_headers(vendor)
        code = vendor.post("/api/admin/codes/generate", headers=headers, json={"count":1,"prefix":"S"}).json()["codes"][0]["code"]

        def enter(client, url):
            assert client.get(url).status_code == 200
            return client.get("/api/h5/session").json()

        def order(client, session, **extra):
            return client.post("/api/orders", headers={"X-Hope-CSRF":session["csrf"]},
                               json={"agreed_no_refund":True,"entry_page":session["page"],"checkout_intent":secrets.token_hex(16), **extra})

        seller = enter(vendor, "/q/" + code)
        assert seller["entry"] == "DIRECT_SCAN" and seller["promo"] == code
        assert order(vendor, seller).status_code == 409
        assert vendor.post("/api/promo/"+code+"/bind", headers={"X-Hope-CSRF":seller["csrf"]},json={"agreed_terms":True}).status_code == 200
        direct = enter(buyer, "/q/"+code)
        assert order(buyer, direct, quantity=2).status_code == 422
        intent = secrets.token_hex(16)
        purchase = order(buyer, direct, checkout_intent=intent).json()
        assert order(buyer, direct, checkout_intent=intent).json()["pay_params"] == purchase["pay_params"]
        assert order(buyer, direct, checkout_intent=intent, product_id=99999).status_code == 409
        assert order(buyer, direct).json()["pending_other"]
        assert buyer.get("/api/h5/checkouts/"+intent).json()["out_trade_no"] == purchase["out_trade_no"]
        assert vendor.get("/api/h5/checkouts/"+intent).json()["out_trade_no"] is None
        no = purchase["out_trade_no"]
        buyer.post("/api/mock/pay-success/"+no+"?trigger_split_now=true",headers={"X-Hope-CSRF":direct["csrf"]})
        assert buyer.get("/api/orders/"+no).json()["pay_status"] == "PAID"
        assert order(buyer, direct, checkout_intent=intent).json()["pay_status"] == "PAID"
        rows = [(no,"DIRECT_SCAN"),(order(vendor,seller).json()["out_trade_no"],"SELF_PURCHASE")]
        for url, kind in [("/h5","ORGANIC"),("/h5/share","SHARE")]:
            entry = enter(buyer,url)
            stale = buyer.get("/h5/home/" + direct["page"], follow_redirects=False)
            assert stale.status_code == 409 and "重新扫描原二维码" in stale.text
            assert "location" not in stale.headers
            assert order(buyer,entry,entry_page=direct["page"]).status_code == 409
            acquired = order(buyer,entry).json()["out_trade_no"]
            rows.append((acquired,kind))
            buyer.post("/api/mock/pay-success/"+acquired+"?trigger_split_now=true",headers={"X-Hope-CSRF":entry["csrf"]})
        renewal = enter(buyer,"/h5/renew")
        assert order(buyer,renewal).status_code == 409
        invalid = enter(buyer,"/q/S0000_UNKNOWN")
        assert order(buyer,invalid).status_code == 409
        with app.state.db.session() as conn:
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == len(rows)
            for ident,kind in rows:
                row=conn.execute("SELECT * FROM orders WHERE out_trade_no=?",(ident,)).fetchone()
                assert (row["source_type"],row["payment_channel"],row["payment_appid"]) == (kind,"h5",cfg.wx_appid)
                assert row["package_quantity"] == 1 and row["unit_price_fen"] == row["amount_fen"]
                assert row["commission_fen"] == (row["amount_fen"]*3//10 if kind == "DIRECT_SCAN" else 0)
    with pytest.raises(ValueError, match="数据库所属"):
        create_app(replace(cfg,wx_appid="wx_another"),enable_scheduler=False)


@pytest.mark.parametrize("channel,pay_type",[("mini",WeChatPayType.MINIPROG),("h5",WeChatPayType.JSAPI)])
def test_real_adapter_contract_no_network(tmp_path,channel,pay_type):
    cfg = replace(_build_test_settings(tmp_path),wx_channel=channel)
    gateway = WeChatPayGateway(cfg)
    gateway.settings = replace(cfg,mock_mode=False)
    class MockSDK:
        def pay(self, **kw):
            assert kw["pay_type"] == pay_type and kw["payer"] == {"openid":"local-user"}
            assert kw["settle_info"] == {"profit_sharing":True}
            return 200, '{"prepay_id":"local-prepay"}'
        def sign(self, fields):
            assert fields[0] == cfg.wx_appid and fields[-1] == "prepay_id=local-prepay"
            return "local-signature"
    gateway._client = MockSDK()
    result = gateway.create_miniprogram_payment(out_trade_no="local",description="test",amount_fen=100,payer_openid="local-user",profit_sharing=True)
    assert result["pay_params"]["paySign"] == "local-signature"
