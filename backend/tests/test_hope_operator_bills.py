from __future__ import annotations

import csv
import io
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app.hope.auth import resolve_or_create_user
from app.hope.bill_reconcile import (
    BillError, SPLIT_HEADER, SPLIT_SUMMARY, TX_HEADER, TX_SUMMARY, parse_bill,
)
from app.hope.clock import BJ_TZ, Clock
from app.hope.orders import create_order
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings

DAY = date(2026, 12, 24)
PAID = datetime(2026, 12, 24, 20, 0, tzinfo=BJ_TZ)
PREFIX = "/api/hope/admin/bills"
MCH = "1600001234"
APP = "wxsynthetic"


def _csv(header, details, summary, totals) -> bytes:
    f = io.StringIO(newline="")
    writer = csv.writer(f)
    writer.writerow(header)
    writer.writerows(["`" + str(v) for v in r] for r in details)
    writer.writerow(summary)
    writer.writerow(["`" + str(v) for v in totals])
    return f.getvalue().encode()


def _money(value: int) -> str:
    return f"{value // 100}.{value % 100:02}"


def _tx(mch, app, *, order="order-test", tx="tx-test", amount=1000, refund=0):
    values = {k: "" for k in TX_HEADER}
    values.update({"交易时间": "2026-12-24 20:00:00", "公众账号ID": app, "商户号": mch,
                   "特约商户号": "0", "微信订单号": tx, "商户订单号": order, "用户标识": "do-not-store",
                   "交易类型": "JSAPI", "交易状态": "REFUND" if refund else "SUCCESS", "货币种类": "CNY",
                   "应结订单金额": "0.00" if refund else _money(amount - 100), "代金券金额": "0.00",
                   "退款金额": _money(refund), "充值券退款金额": "0.00", "手续费": "0.00",
                   "订单金额": "0.00" if refund else _money(amount), "申请退款金额": _money(refund),
                   "微信退款单号": "wxref-test" if refund else "0", "商户退款单号": "ref-test" if refund else "0",
                   "退款状态": "PROCESSING" if refund else "", "商品名称": "不应储存的字段"})
    return [values[k] for k in TX_HEADER]


def _txfile(mch, app, *, order="order-test", tx="tx-test", amount=1000, refund=0, fee="0.00"):
    rows = [_tx(mch, app, order=order, tx=tx, amount=amount)]
    rows[0][TX_HEADER.index("手续费")] = fee
    if refund:
        rows.append(_tx(mch, app, order=order, tx=tx, refund=refund))
    return _csv(TX_HEADER, rows, TX_SUMMARY,
                [len(rows), _money(amount - 100), _money(refund), "0.00", fee, _money(amount), _money(refund)])


def test_transaction_all_integer_amounts_and_refund_is_only_requested():
    raw = _txfile(MCH, APP, refund=400)
    bill = parse_bill(raw, "TRANSACTION", DAY, MCH, APP)
    assert bill.rows[0]["amount_fen"] == 1000
    assert bill.rows[1]["amount_fen"] == 400
    assert bill.rows[1]["state"] == "PROCESSING"
    assert "do-not-store" not in str(bill)
    reordered = parse_bill(b"\xef\xbb\xbf" + raw, "TRANSACTION", DAY, MCH, APP)
    assert reordered.file_digest != bill.file_digest
    assert reordered.content_digest == bill.content_digest
    assert parse_bill(raw, "TRANSACTION", DAY, MCH, "other-app").ignored_app_rows == 2


@pytest.mark.parametrize(("fee", "returned", "total"), [
    ("0.06000", "0.00", "0.06000"),
    ("0.06001", "-0.00001", "0.06"),
    ("0.06", "-0.02001", "0.03999"),
])
def test_transaction_fee_retains_five_places(fee, returned, total):
    rows = [_tx(MCH, APP), _tx(MCH, APP, refund=400)]
    rows[0][TX_HEADER.index("手续费")] = fee
    rows[1][TX_HEADER.index("手续费")] = returned
    raw = _csv(TX_HEADER, rows, TX_SUMMARY, [2, "9.00", "4.00", "0.00", total, "10.00", "4.00"])
    parsed = parse_bill(raw, "TRANSACTION", DAY, MCH, APP)
    assert parsed.totals_fen == {"payment": 1000, "refund_requested": 400}


@pytest.mark.parametrize(("fee", "total", "amount"), [
    ("0.06001", "0.06000", "10.00"),
    ("0.060", "0.060", "10.00"),
    ("0.060000", "0.060000", "10.00"),
    ("6e-2", "6e-2", "10.00"),
    ("0.06000", "0.06000", "10.00000"),
])
def test_transaction_rejects_fee_mismatch_or_invalid_precision(fee, total, amount):
    row = _tx(MCH, APP)
    row[TX_HEADER.index("手续费")] = fee
    row[TX_HEADER.index("订单金额")] = amount
    raw = _csv(TX_HEADER, [row], TX_SUMMARY, [1, "9.00", "0.00", "0.00", total, amount, "0.00"])
    with pytest.raises(BillError):
        parse_bill(raw, "TRANSACTION", DAY, MCH, APP)


@pytest.mark.parametrize("change", [
    lambda raw: raw.replace(b"`10.00,`4.00\r\n", b"`11.00,`4.00\r\n"),
    lambda raw: raw.replace(b"2026-12-24", b"2026-12-25"),
    lambda raw: raw.replace(MCH.encode(), b"99999999"),
    lambda raw: raw[:-8],
])
def test_bad_summary_scope_and_truncation_are_not_importable(change):
    with pytest.raises(BillError):
        parse_bill(change(_txfile(MCH, APP, refund=400)), "TRANSACTION", DAY, MCH, APP)


def test_split_import_is_explicit_reviewed_v1_only():
    split = [MCH, APP, DAY.isoformat(), "2026-12-24 20:01:13", "SPLIT", "tx-test",
             "split-test", "wxsplit-test", "detail-test", "PERSONAL_OPENID", "private-receiver", "3.00"]
    normalized = _csv(SPLIT_HEADER, [split], SPLIT_SUMMARY, [1, "3.00", "0.00"])
    result = parse_bill(normalized, "SPLIT", DAY, MCH, APP)
    assert result.format == "split_review_v1" and result.rows[0]["amount_fen"] == 300
    assert "private-receiver" not in str(result)
    with pytest.raises(BillError):
        parse_bill(_txfile(MCH, APP), "SPLIT", DAY, MCH, APP)


def _operator(client, cfg):
    origin = {"Origin": cfg.public_base_url.rstrip("/")}
    logged = client.post("/api/hope/admin/login", headers=origin, json={"password": cfg.admin_password})
    assert logged.status_code == 200, logged.text
    session = client.get("/api/hope/admin/session")
    assert session.status_code == 200, session.text
    return origin | {"X-CSRF-Token": session.json()["csrf_token"]}


def _upload(client, headers, query, raw):
    csv_headers = headers | {"Content-Type": "text/csv"}
    preview = client.post(PREFIX + "/preview", params=query, headers=csv_headers, content=raw)
    assert preview.status_code == 200, preview.text
    digest = preview.json()["file_digest"]
    committed = client.post(PREFIX + "/import", params=query,
                            headers=csv_headers | {"X-Reviewed-File-Digest": digest}, content=raw)
    return committed


@pytest.mark.parametrize("format_name", ["normalized", "official"])
def test_operator_bills_lifecycle_original_cash_facts_unchanged(format_name):
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(PAID)
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url) as client:
            with pg.transaction() as conn:
                buyer = resolve_or_create_user(conn, cfg, openid="mock-buyer", now=PAID)
            order = create_order(pg, app.state.hope_pay_gw, cfg, clock, buyer_user_id=buyer["id"],
                                 buyer_openid="mock-buyer", seat_count=2, unlock_date_str="2027-12-24",
                                 checkout_intent="synthetic-bill", agreed_after_sales=True, entry_source="ORGANIC")
            order_no = order["out_trade_no"]
            clock.advance(days=2)
            assert client.get("/h5/admin/bills").status_code == 200
            assert client.get("/h5/admin/bills.js").status_code == 200
            query = {"day": DAY.isoformat(), "kind": "TRANSACTION"}
            assert client.get(PREFIX, params=query).status_code == 401
            headers = _operator(client, cfg)
            assert client.get(PREFIX, params=query, headers=headers).json()["label"] == "待取账"
            raw = _txfile(cfg.wxpay_mchid, cfg.wx_appid, order=order_no, refund=400)
            assert client.post(PREFIX + "/import", params=query, headers=headers | {"Content-Type": "text/csv"},
                               content=raw).status_code == 422
            assert _upload(client, headers, query, raw).json()["status"] == "IMPORTED"
            assert _upload(client, headers, query, b"\xef\xbb\xbf" + raw).json()["status"] == "ALREADY_IMPORTED"
            modified = _txfile(cfg.wxpay_mchid, cfg.wx_appid, order=order_no, refund=500)
            assert _upload(client, headers, query, modified).status_code == 409

            def view(q=query):
                return client.get(PREFIX, params=q, headers=headers).json()

            initial = view()["differences"]
            assert len(initial) == 2
            payment = next(r for r in initial if r["event_kind"] == "PAYMENT")
            assert payment["reason"] == "INSUFFICIENT_EVIDENCE"
            assert next(r for r in initial if r["event_kind"] == "REFUND")["reason"] == "EXTERNAL_ONLY"
            path = PREFIX + f"/differences/{payment['id']}/disposition"
            closed = client.post(path, headers=headers, json={"status": "RESOLVED", "next_step": "已向支付组确认"})
            assert closed.status_code == 200
            assert client.post(PREFIX + "/recheck", params=query, headers=headers).status_code == 200
            assert len(view()["differences"]) == 2
            handled = next(r for r in view()["differences"] if r["id"] == payment["id"])
            assert handled["status"] == "RESOLVED" and handled["present"] and handled["occurrences"] == 2
            with pg.transaction() as conn:
                stored = conn.execute("SELECT id,pay_status,payer_total_fen FROM orders WHERE out_trade_no=%s",
                                      (order_no,)).fetchone()
                assert stored["pay_status"] == "UNPAID" and stored["payer_total_fen"] is None
                assert conn.execute("SELECT count(*) AS n FROM refunds").fetchone()["n"] == 0
                conn.execute("""
                   UPDATE orders SET pay_status='PAID', transaction_id='tx-test',paid_at=%s,payer_total_fen=900,
                       write_deadline_at=%s,first_confirmed_at=%s WHERE id=%s
                   """, (PAID, PAID, PAID, stored["id"]))
                conn.execute("""
                   INSERT INTO profit_sharing_intents
                    (order_id,out_trade_no,transaction_id,out_order_no,receiver_openid,amount_fen,status,wx_order_id,
                     wx_detail_id,receiver_success_at,channel_event_at,eligible_at,created_at,updated_at)
                   VALUES (%s,%s,'tx-test','split-test','expected-receiver',300,'SUCCESS','wxsplit-test','detail-test',
                           %s,%s,%s,%s,%s)
                   """, (stored["id"], order_no, PAID, PAID, PAID, PAID, PAID))
            assert client.post(PREFIX + "/recheck", params=query, headers=headers).status_code == 200
            assert not next(r for r in view()["differences"] if r["id"] == payment["id"])["present"]
            sq = dict(query, kind="SPLIT")
            assert view(sq)["status"] == "WAITING_BILL"
            split = [cfg.wxpay_mchid, cfg.wx_appid, DAY.isoformat(), "2026-12-24 20:01:13", "SPLIT", "tx-test",
                     "split-test", "wxsplit-test", "detail-test", "PERSONAL_OPENID", "wrong-receiver", "2.99"]
            if format_name == "official":
                from app.hope.bill_official_split import HEADER, SUMMARY

                official = ["2026-12-24 20:01:13",cfg.wxpay_mchid,cfg.wxpay_mchid,"tx-test",
                            "wxsplit-test","detail-test","split-test","10.01","wrong-receiver",
                            "2.99","分出","成功","private note",""]
                raw = _csv(HEADER,[official],SUMMARY,[1,"2.99","0.00","0.00","0.00"])
            else:
                raw = _csv(SPLIT_HEADER, [split], SPLIT_SUMMARY, [1, "2.99", "0.00"])
            assert _upload(client, headers, sq, raw).json()["status"] == "IMPORTED"
            result = view(sq)
            assert {r["reason"] for r in result["differences"]} == {"RECEIVER_MISMATCH", "AMOUNT_MISMATCH"}
            amount_item = next(r for r in result["differences"] if r["reason"] == "AMOUNT_MISMATCH")
            assert amount_item["evidence"]["local_verified_fen"] == 300
            if format_name == "official":
                assert amount_item["evidence"]["local_order_amount_fen"] == 1000
                assert amount_item["evidence"]["bill_order_amount_fen"] == 1001
            assert "wrong-receiver" not in str(result) and "expected-receiver" not in str(result)
            with pg.transaction() as conn:
                row = conn.execute("SELECT status,amount_fen FROM profit_sharing_intents").fetchone()
                assert row == {"status": "SUCCESS", "amount_fen": 300}
