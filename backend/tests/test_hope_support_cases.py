from datetime import datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.hope.config import AFTER_SALES_TERMS_VERSION
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_m5_http_e2e import _csrf, _enter


def test_cases_role_isolation_duplicate_reopen_and_financial_separation():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        origin = cfg.public_base_url
        with (TestClient(app, base_url=origin) as admin,
              TestClient(app, base_url=origin) as seller,
              TestClient(app, base_url=origin) as buyer,
              TestClient(app, base_url=origin) as other):
            response = admin.post("/api/hope/admin/login", headers={"Origin":origin},
                                  json={"password":cfg.admin_password})
            assert response.status_code == 200, response.text
            s = admin.get("/api/hope/admin/session")
            assert s.status_code == 200, s.text
            ah = {"Origin":origin, "X-CSRF-Token":s.json()["csrf_token"]}
            batch = admin.post("/api/hope/admin/promo-batches", headers=ah,
                               json={"batch_name":"CASE","prefix":"CA","count":1}).json()["items"][0]
            code, invite = batch["code"], batch["activation_token"]
            seller_session = _enter(seller, f"/h5/vendor/activate/{invite}", "seller_cases")
            vh = _csrf(seller_session)
            assert seller.post("/api/hope/vendor/activate", headers=vh, json={
                "activation_token":invite,"display_name":"摊主","phone":"13800138001","real_name":"王五"}).status_code == 200
            assert admin.post(f"/api/hope/admin/promo-codes/{code}/attest",headers=ah,
                              json={"evidence_ref":"TEST-CASE"}).status_code == 200
            bh = _csrf(_enter(buyer, f"/q/{code}", "buyer_cases"))
            oh = _csrf(_enter(other, "/h5", "other_cases"))
            order = buyer.post("/api/hope/orders",headers=bh,json={
                "quote_day":"2026-12-24","seat_count":2,"unlock_date":"2027-12-24",
                "checkout_intent":"case_order","terms_version":AFTER_SALES_TERMS_VERSION,
                "displayed_terms_version": AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales":True}).json()["out_trade_no"]
            assert buyer.post(f"/api/hope/mock/pay-success/{order}",headers=bh,json={}).status_code == 200
            vref = seller.get("/api/hope/vendor/dashboard").json()["orders"][0]["case_ref"]
            assert UUID(vref).version == 4
            buyer_url = f"/api/hope/orders/{order}/case"
            vendor_url = f"/api/hope/vendor/orders/{vref}/case"
            assert other.get(buyer_url).status_code == other.get(vendor_url).status_code == 404
            assert other.post(vendor_url,headers=oh,json={"reason":"OTHER","message":"错误归属"}).status_code == 404
            assert buyer.get("/api/hope/admin/cases").status_code == 401

            v = seller.post(vendor_url,headers=vh,json={"reason":"NOT_RECEIVED","message":"还没到账"}).json()
            assert "appeal_no" not in v
            assert buyer.get(buyer_url).json()["items"] == []
            b = buyer.post(buyer_url,headers=bh,json={"reason":"DELIVERY","message":"尚未交付"}).json()
            assert b["appeal_status"] == "SUBMITTED"
            duplicate = buyer.post(buyer_url,headers=bh,json={"reason":"DELIVERY","message":"尚未交付"}).json()
            assert duplicate == b
            assert {x["case_no"] for x in admin.get("/api/hope/admin/cases",headers=ah).json()["items"]} == {b["case_no"],v["case_no"]}
            queue="/api/hope/admin/financial-review-queue"
            entries=admin.get(queue,headers=ah)
            assert entries.status_code==200, entries.text
            assert {"BUYER_CASE","VENDOR_CASE"} <= {x["reason"] for x in entries.json()["items"]}
            vendor_id=next(x["distributor_id"] for x in entries.json()["items"] if x["reason"]=="VENDOR_CASE")
            only=admin.get(queue,params={"vendor_id":vendor_id,"start":"2026-12-24","end":"2026-12-24",
                                         "reason":"VENDOR_CASE"},headers=ah).json()
            assert [x["key"] for x in only["items"]]==["CASE:"+v["case_no"]]
            assert admin.get(queue,params={"vendor_id":99999999},headers=ah).json()["items"]==[]
            assert admin.get(queue,params={"end":"2026-12-23"},headers=ah).json()["items"]==[]

            endpoint = "/api/hope/admin/cases/"+b["case_no"]
            for payload in ({"action":"ASSIGN","assignee":"值班人"},
                            {"action":"NOTE","message":"内部记录仅运营"},
                            {"action":"REPLY","message":"正在核验，请等待"},
                            {"action":"STATUS","status":"CLOSED"}):
                if payload.get("status")=="CLOSED":
                    payload["last_public_id"]=admin.get(endpoint,headers=ah).json()["last_public_id"]
                r = admin.post(endpoint,headers=ah,json=payload)
                assert r.status_code == 200, r.text
            assert "内部记录仅运营" in r.text
            assert "正在核验，请等待" in buyer.get(buyer_url).text
            assert "内部记录仅运营" not in buyer.get(buyer_url).text
            assert "正在核验，请等待" not in seller.get(vendor_url).text
            assert b["case_no"] not in admin.get("/api/hope/admin/cases",headers=ah).text
            again = buyer.post(buyer_url,headers=bh,json={"reason":"DELIVERY","message":"补充说明"}).json()
            assert again["case_no"] == b["case_no"] and again["status"] == "SUBMITTED"
            assert again["appeal_no"] == b["appeal_no"] and again["appeal_status"] == "SUBMITTED"
            with app.state.hope_pg.transaction("api") as conn:
                assert conn.execute("SELECT count(*) AS n FROM refunds").fetchone()["n"] == 0
                assert conn.execute("SELECT count(*) AS n FROM after_sales_appeals").fetchone()["n"] == 1
                assert conn.execute("SELECT status FROM profit_sharing_intents").fetchone()["status"] == "PAUSED"
                conn.execute("UPDATE distributors SET status='SUSPENDED' WHERE openid='seller_cases'")
            assert seller.get(vendor_url).json()["items"][0]["case_no"] == v["case_no"]


def test_buyer_case_can_resubmit_only_after_verified_refund_closure():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        origin = cfg.public_base_url
        with TestClient(app, base_url=origin) as admin, TestClient(app, base_url=origin) as buyer:
            session = admin.post(
                "/api/hope/admin/login", headers={"Origin": origin}, json={"password": cfg.admin_password},
            ).json()
            ah = {"Origin": origin, "X-CSRF-Token": session["csrf_token"]}
            bh = _csrf(_enter(buyer, "/h5", "buyer_closed_refund"))
            paid_order = buyer.post("/api/hope/orders", headers=bh, json={
                "quote_day": "2026-12-24", "seat_count": 2, "unlock_date": "2027-12-24",
                "checkout_intent": "case_refund_closed",
                "terms_version": AFTER_SALES_TERMS_VERSION,
                "displayed_terms_version": AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True,
            }).json()
            order = paid_order["out_trade_no"]
            assert buyer.post(f"/api/hope/mock/pay-success/{order}", headers=bh, json={}).status_code == 200
            case_url = f"/api/hope/orders/{order}/case"
            case_payload = {"reason": "REFUND", "message": "希望重新处理全额退款"}
            initial = buyer.post(case_url, headers=bh, json=case_payload).json()
            appeal = initial["appeal_no"]
            review = admin.post(
                f"/api/hope/admin/appeals/{appeal}/review", headers=ah,
                json={"decision": "APPROVE_REFUND", "approved_refund_fen": paid_order["amount_fen"],
                      "refund_basis":"PAYMENT_ERROR", "reason":"核实原单重复扣款",
                      "remaining_fen":paid_order["amount_fen"],"split_state":"NONE"},
            )
            assert review.status_code == 200, review.text
            refund = review.json()["refund"]["out_refund_no"]

            def notify(status):
                return admin.post("/api/pay/refund-notify", json={
                    "event_type": f"REFUND.{status}", "resource": {
                        "mchid": cfg.wxpay_mchid, "out_trade_no": order,
                        "transaction_id": f"MOCK_TX_{order}", "out_refund_no": refund,
                        "refund_id": "mock-case-refund-closed", "refund_status": status,
                        "amount": {"total": paid_order["amount_fen"], "refund": paid_order["amount_fen"]},
                    },
                })

            assert buyer.post(case_url, headers=bh, json=case_payload).json()["appeal_no"] == appeal
            assert notify("CLOSED").status_code == 200
            reopened = buyer.post(case_url, headers=bh, json=case_payload).json()
            assert reopened["case_no"] == initial["case_no"]
            assert reopened["appeal_no"] == appeal and reopened["appeal_status"] == "APPROVED_REFUND"
            assert buyer.post(case_url, headers=bh, json=case_payload).json()["appeal_no"] == reopened["appeal_no"]
            with app.state.hope_pg.transaction("api") as conn:
                assert conn.execute("SELECT count(*) AS n FROM support_cases").fetchone()["n"] == 1
                assert conn.execute("SELECT count(*) AS n FROM after_sales_appeals").fetchone()["n"] == 1
                assert conn.execute("SELECT status FROM refunds").fetchall() == [{"status": "CLOSED"}]


def test_companion_help_is_scoped_to_the_claimant_and_cannot_request_money():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        with (TestClient(app, base_url=cfg.public_base_url) as buyer,
              TestClient(app, base_url=cfg.public_base_url) as first,
              TestClient(app, base_url=cfg.public_base_url) as second,
              TestClient(app, base_url=cfg.public_base_url) as visitor):
            headers = _csrf(_enter(buyer, "/h5", "help-buyer"))
            order = buyer.post("/api/hope/orders", headers=headers, json={
                "quote_day":"2026-12-24", "seat_count":3, "unlock_date":"2027-12-24",
                "checkout_intent":"help-scope", "terms_version":AFTER_SALES_TERMS_VERSION,
                "displayed_terms_version": AFTER_SALES_TERMS_VERSION,
                "return_entry_saved": True, "agreed_after_sales":True}).json()["out_trade_no"]
            exp = buyer.post(f"/api/hope/mock/pay-success/{order}", headers=headers, json={}).json()["experience_id"]
            seats = buyer.get(f"/api/hope/experiences/{exp}/sent").json()["seats"]
            path = f"/api/hope/experiences/{exp}/help"
            order_path = f"/api/hope/orders/{order}"
            assert buyer.post(order_path + "/case", headers=headers, json={
                "reason":"DELIVERY", "message":"买家专属工单"}).status_code == 200
            assert buyer.get(path).status_code == 404
            other_headers = _csrf(_enter(visitor, "/h5", "help-visitor"))
            assert visitor.get(path).status_code == 404
            assert visitor.post(path, headers=other_headers, json={"message":"越权"}).status_code == 404
            numbers = set()
            for index, client in enumerate((first, second)):
                seat = seats[index]
                invitation = buyer.post(f"/api/hope/seats/{seat['seat_id']}/invite", headers=headers, json={
                    "sender_display_name":"邀请人", "recipient_label":"朋友", "attached_note_body":"明年见",
                    "confirmed_explicitly":True, "expected_seat_version":seat["seat_version"]}).json()
                token = invitation["token"]
                guest = _csrf(_enter(client, "/h5/c/" + token, f"help-guest-{index}"))
                assert client.get(path).status_code == 404
                assert client.post(f"/api/hope/invites/{token}/claim", headers=guest, json={"terms_version":AFTER_SALES_TERMS_VERSION}).status_code == 200
                assert client.get(order_path).status_code == 403
                assert client.get(order_path + "/case").status_code == 404
                assert client.get(path).json()["items"] == []
                assert client.post(path, headers=guest, json={"reason":"REFUND","message":"退款"}).status_code == 422
                assert client.post(path, headers=guest, json={"message":"字"*301}).status_code == 422
                assert client.post(order_path + "/case", headers=guest,
                                   json={"reason":"REFUND","message":"退款"}).status_code == 404
                payload = {"message":f"求助-{index}"}
                own = client.post(path, headers=guest, json=payload).json()
                assert client.post(path, headers=guest, json=payload).json() == own
                assert own["author_role"] == "COMPANION" and own["entries"][0]["body"] == payload["message"]
                assert not {"appeal_no", "order_no", "author_user_id", "vendor_case_ref"}.intersection(own)
                assert client.get(path).json()["items"] == [own]
                numbers.add(own["case_no"])
            assert len(numbers) == 2
            assert "求助-1" not in first.get(path).text
            assert "求助-" not in buyer.get(order_path + "/case").text
            with app.state.hope_pg.transaction("api") as conn:
                assert conn.execute("SELECT count(*) AS n FROM after_sales_appeals").fetchone()["n"] == 1
                assert conn.execute("SELECT count(*) AS n FROM refunds").fetchone()["n"] == 0
