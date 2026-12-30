"""Independent example from Docs/operations-acceptance.md; all accounts/facts are synthetic."""
import csv
import io
from dataclasses import replace
from datetime import date, datetime

from app.hope.auth import issue_promo_entitlement_for_scan, resolve_or_create_user
from app.hope.codes_ops import apply, change_code, confirm, inventory, make_batch
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from app.hope.profit_sharing import (
    apply_profit_share_fact_in_tx, handle_refund_notify_resource,
    review_appeal_and_decide, submit_after_sales_appeal,
)
from app.hope.reporting import ReportQuery, read_report
from tests.test_hope_m2_commerce import _env, _wx_paid_payload


def bj(value):
    return datetime.fromisoformat(value + "+08:00")


def test_operations_acceptance_document_example():
    day1, day2 = date(2026, 12, 24), date(2026, 12, 25)
    with _env(bj("2026-12-24T20:59:00")) as (pg, gateway, cfg, clock):
        # Cover exactly the seats in this multi-order test.
        cfg = replace(cfg, ai_day_attempt_budget=(2 + 2 + 6 + 3) * 52)
        batch = make_batch(pg, clock, request_id="test-acceptance-batch", name="模拟五张码", location="模拟东门",
                           prefix="ACC", count=5, actor="operator")
        batch_id = batch["batch_id"]
        code_a, code_b, code_c, _, _ = [v["code"] for v in batch["items"]]

        def user(openid):
            with pg.transaction("api") as c:
                row = resolve_or_create_user(c, cfg, openid=openid, now=clock.now_utc())
                return {"uid": row["id"], "openid": row["openid"]}

        def deliver(code, seller):
            return change_code(pg, clock, code=code, version=1, name=seller, action="deliver",
                               delivered_at=clock.now_utc(), actor="operator")

        def activate(code, who, name):
            delivery = deliver(code, name)
            invitation = change_code(pg, clock, code=code, version=delivery["version"],
                                     action="invite", actor="operator")
            short = apply(pg, clock, token=invitation["activation_token"], user_id=who["uid"], secret=cfg.app_secret)
            row = confirm(pg, clock, gateway, code=code, version=invitation["version"],
                          short=short["short_code"], actor="operator", evidence="SYNTHETIC",
                          secret=cfg.app_secret)
            assert row["state"] == "BOUND"

        a, b = user("test_seller_a"), user("test_seller_b")
        activate(code_a, a, "模拟花摊")
        activate(code_b, b, "模拟糖葫芦摊")
        deliver(code_c, "模拟未绑定摊位")
        codes = inventory(pg, clock, batch_id=batch_id, offset=0, limit=30)
        assert len(codes) == 5
        assert sum(r["delivered_at"] is not None for r in codes) == 3
        assert sum(r["bound_at"] is not None for r in codes) == 2
        assert sum(r["available"] for r in codes) == 2

        def purchase(label, name, seats, begin, pay, code=None, visits=1):
            clock.set(bj(begin))
            buyer = user(name)
            ent = ""
            if code:
                for _ in range(visits):
                    with pg.transaction("api") as c:
                        ent, _, _ = issue_promo_entitlement_for_scan(
                            c, buyer_user_id=buyer["uid"], buyer_openid=name, promo_code=code, now=clock.now_utc())
                    assert ent
            o = create_order(pg, gateway, cfg, clock, buyer_user_id=buyer["uid"], buyer_openid=name,
                             seat_count=seats, unlock_date_str="2027-12-24", checkout_intent="acceptance_" + label,
                             agreed_after_sales=True, entry_source="DIRECT_SCAN" if code else "ORGANIC",
                             promo_entitlement_token=ent, quote_day=clock.today_bj().isoformat())
            clock.set(bj(pay))
            fact = _wx_paid_payload(o, cfg, name, clock.now_bj())
            assert confirm_payment_from_wx_payload(pg, cfg, clock, resource=fact)["pay_status"] == "PAID"
            return o, buyer["uid"], fact["transaction_id"]

        a1, buyer, transaction = purchase("a1", "test_buyer_a", 2, "2026-12-24T20:59:30",
                                          "2026-12-24T21:00:00", code_a, visits=2)
        purchase("n1", "test_buyer_n", 2, "2026-12-24T21:59:30", "2026-12-24T22:00:00")
        a2, _, _ = purchase("a2", "test_buyer_a2", 6, "2026-12-24T23:59:00", "2026-12-24T23:59:20", code_a)
        b1, _, _ = purchase("b1", "test_buyer_b", 3, "2026-12-24T23:59:50", "2026-12-25T00:00:05", code_b)
        for i, (o, stamp) in enumerate(((a1, "2026-12-24T21:01:10"), (a2, "2026-12-25T00:00:30"))):
            when = bj(stamp)
            with pg.transaction("api") as c:
                fact = dict(order_id=o["order_id"], source="WORKER", outcome="SUCCESS", wx_order_id=f"SIM-{i}",
                            detail_id=f"DETAIL-{i}", reason="", now=when, channel_event_at=when)
                assert apply_profit_share_fact_in_tx(c, **fact)["outcome"] == "SUCCESS"
                assert apply_profit_share_fact_in_tx(c, **fact)["outcome"] == "SUCCESS"
        with pg.transaction("api") as c:
            c.execute("UPDATE profit_sharing_intents SET status='MANUAL_REVIEW' WHERE order_id=%s", (b1["order_id"],))

        clock.set(bj("2026-12-25T00:05:00"))
        appeal = submit_after_sales_appeal(pg, clock, order_out_trade_no=a1["out_trade_no"],
                                          appellant_user_id=buyer, reason_code="TEST", reason_detail="合成退款")
        decision = review_appeal_and_decide(pg, gateway, cfg, clock, appeal_no=appeal["appeal_no"],
                                           reviewer_id="operator", decision="APPROVE_REFUND", refund_basis="CONTRACTUAL", reason="原单售后凭据已核对", approved_refund_fen=1000)
        refund = handle_refund_notify_resource(pg, cfg, clock, resource=dict(
            mchid=cfg.wxpay_mchid, refund_status="SUCCESS", out_trade_no=a1["out_trade_no"],
            out_refund_no=decision["refund"]["out_refund_no"], refund_id="MOCK-REFUND",
            transaction_id=transaction, success_time=clock.now_bj().isoformat(),
            amount=dict(total=1000, refund=1000, payer_refund=1000)))
        assert refund["outcome"] == "SUCCESS"
        clock.set(bj("2026-12-25T00:10:00"))

        full = ReportQuery(start=day1, end=day2)
        cohort = ReportQuery(start=day1, end=day2, batch_id=batch_id)
        site = read_report(pg, clock, full, "orders")["summary"]
        for key, value in dict(paid_count=4, gross_fen=6500, refund_fen=1000, expected_fen=900, settled_fen=600,
                               verify_fen=300, reference_balance_fen=4600).items():
            assert site[key] == value, site
        traffic = site["promotion"]
        assert tuple(traffic[k] for k in ("visits", "visitors", "converted_visits", "conversion_rate")) == (4, 3, 3, 0.75)
        assert read_report(pg, clock, cohort, "orders")["summary"]["gross_fen"] == 5500
        assert read_report(pg, clock, ReportQuery(start=day2, end=day2), "orders")["summary"]["promotion"]["conversion_rate"] is None
        # The seller sees only their own stable merchant-directory reference,
        # the same distributors.id used by the operator across replacement codes.
        from app.hope.admin import get_vendor_dashboard
        directory = {r["vendor_name"]: r["vendor_id"] for r in read_report(pg,clock,full,"vendors")["items"]}
        for viewer, display in [(a,"模拟花摊"),(b,"模拟糖葫芦摊")]:
            own = get_vendor_dashboard(pg, clock=clock, vendor_openid=viewer["openid"])
            assert own["vendor_id"] == directory[display] and own["vendor_name"] == display
            assert "openid" not in own and "user_id" not in own
        a_data = read_report(pg, clock, full, "orders", user=a)["summary"]
        assert (a_data["paid_count"], a_data["gross_fen"], a_data["settled_fen"]) == (2, 4000, 600)
        b_data = read_report(pg, clock, full, "orders", user=b)["summary"]
        assert (b_data["paid_count"], b_data["gross_fen"], b_data["verify_fen"]) == (1, 1500, 300)
        for day, expected in ((day1, (5000, 300, 0)), (day2, (1500, 300, 1000))):
            flow = read_report(pg, clock, ReportQuery(start=day, end=day), "funds")["summary"]
            assert tuple(flow[k] for k in ("payment_fen", "split_fen", "refund_fen")) == expected
        a_next = read_report(pg, clock, ReportQuery(start=day2, end=day2), "funds", user=a)["summary"]
        assert (a_next["payment_fen"], a_next["split_fen"]) == (0, 300)

        for q, name, expected in ((cohort, "codes", 5), (cohort, "orders", 3), (cohort, "funds", 6),
                                  (full, "orders", 4), (full, "funds", 7)):
            body = read_report(pg, clock, q, name, export=True, actor={"sub": "operator"}).body
            content = list(csv.reader(io.StringIO(body.decode("utf-8"))))
            assert int(content[1][-1]) == len(content) - 3 == expected
