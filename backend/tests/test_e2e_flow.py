from __future__ import annotations

import asyncio
import concurrent.futures
import io
import json
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from app.config import Settings, validate_production_settings
from app.db import utc_now_iso
from app.main import _beijing_day_utc_range, create_app
from app.split_worker import compute_commission_fen, process_order_split, sync_and_close_expired_orders
from app.wechat_pay import PayResult, WeChatPayError, WeChatPayGateway, translate_wx_split_error


def _build_test_settings(
    tmp_path: Path,
    *,
    mock_mode: bool = True,
    allow_self_purchase_split: bool = False,
    commission_bps: int = 3000,
    admin_password: str = "StrongAdminPassword2026!",
) -> Settings:
    return Settings(
        mock_mode=mock_mode,
        port=8000,
        public_base_url="https://demo.example.com",
        db_path=tmp_path / "test.db",
        app_secret="test-secret-key-at-least-32-chars!!",
        admin_password=admin_password,
        commission_bps=commission_bps,
        allow_self_purchase_split=allow_self_purchase_split,
        split_delay_seconds=65,
        order_expire_minutes=15,
        support_wechat="boss_wx_888",
        support_phone="13800138000",
        wx_appid="wxbb9c2efd65d38402",
        wx_appsecret="real_secret_for_test",
        wx_subscribe_template_id="TMPL_DEMO_001",
        wx_subscribe_fields="thing1,amount2,amount3,character_string4",
        enable_wx_shipping_upload=True,
        wxpay_mchid="1600001234",
        wxpay_apiv3_key="12345678901234567890123456789012",
        wxpay_cert_serial_no="SERIAL001ABC",
        wxpay_private_key_path=tmp_path / "apiclient_key.pem",
        wxpay_public_key_id="",
        wxpay_public_key_path=tmp_path / "pub_key.pem",
        wxpay_cert_dir=tmp_path / "certs",
    )


def _generate_rsa_pem_pair(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_path = tmp_path / "apiclient_key.pem"
    pub_path = tmp_path / "pub_key.pem"
    priv_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    pub_path.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return priv_path, pub_path


def _admin_headers(client: TestClient, password: str = "StrongAdminPassword2026!") -> dict[str, str]:
    resp = client.post("/api/admin/login", json={"password": password})
    assert resp.status_code == 200
    return {"X-Admin-Token": resp.json()["token"]}


# ================= 1. F05 不可枚举凭证 + F17 强制勾选 + F16 过期商品拦截 + F31 ASCII前缀 =================


def test_unguessable_codes_mandatory_consent_and_expired_product_block(tmp_path: Path):
    app = create_app(_build_test_settings(tmp_path), enable_scheduler=False)
    with TestClient(app) as client:
        ah = _admin_headers(client)

        # F31: 中文前缀必须返回 400
        assert client.post("/api/admin/codes/generate", headers=ah, json={"count": 1, "prefix": "摊"}).status_code == 400

        # F05: 生成的 code 必须包含不可枚举随机后缀（不能仅靠猜 A0001/A0002 抢绑）
        gen = client.post(
            "/api/admin/codes/generate",
            headers=ah,
            json={"count": 2, "prefix": "A", "batch_name": "圣诞第一批"},
        )
        assert gen.status_code == 200
        c1, c2 = gen.json()["codes"]
        assert c1["label"] == "A0001"
        assert c1["code"].startswith("A0001_") and len(c1["code"]) == len("A0001_") + 10
        assert c2["label"] == "A0002"
        # 远程猜 A0002 返回 404，绝不可枚举抢绑！
        assert client.get("/api/promo/A0002").status_code == 404

        # F17: 空 JSON 缺 agreed_terms / agreed_no_refund 必须 422 拒绝（不可默认同意）
        dh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'v1'}).json()['token']}"}
        assert client.post(f"/api/promo/{c1['code']}/bind", headers=dh, json={}).status_code == 422
        assert client.post(f"/api/promo/{c1['code']}/bind", headers=dh, json={"agreed_terms": True}).status_code == 200

        bh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'b1'}).json()['token']}"}
        assert client.post("/api/orders", headers=bh, json={"promo_code": c1["code"]}).status_code == 422

        # F16: 固定截止日已过期的商品不在公开列表展示且禁止下单
        exp_prod = client.post(
            "/api/admin/products",
            headers=ah,
            json={
                "title": "已过期活动",
                "price_fen": 100,
                "validity_type": "FIXED_DATE",
                "validity_until": "2000-01-01",
                "is_active": True,
            },
        )
        assert exp_prod.status_code == 200
        exp_id = exp_prod.json()["item"]["id"]
        pub_ids = [p["id"] for p in client.get("/api/products").json()["products"]]
        assert exp_id not in pub_ids
        assert client.post(
            "/api/orders",
            headers=bh,
            json={"product_id": exp_id, "promo_code": "", "agreed_no_refund": True},
        ).status_code == 400


# ================= 2. F01 下单异常不覆盖已PAID且不确定单进补查 + F02 前20笔异常不饿死第21笔 + F03 旧库回填 =================


def test_f01_no_paid_overwrite_f02_queue_rotation_and_f03_legacy_backfill(tmp_path: Path):
    app = create_app(_build_test_settings(tmp_path), enable_scheduler=False)
    db = app.state.db
    gw = app.state.pay_gateway

    with TestClient(app) as client:
        ah = _admin_headers(client)
        bh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'buyer_f01'}).json()['token']}"}

        # F01: 预支付抛出网络超时异常 -> 不标 CLOSED，保持 UNPAID 且立即可进入补查！
        orig_create = gw.create_miniprogram_payment
        gw.create_miniprogram_payment = lambda **kw: (_ for _ in ()).throw(
            WeChatPayError("timeout", status_code=503, retryable=True)
        )
        assert client.post("/api/orders", headers=bh, json={"promo_code": "", "agreed_no_refund": True}).status_code == 502
        with db.session() as conn:
            r = conn.execute("SELECT out_trade_no, pay_status, order_expires_at FROM orders ORDER BY id DESC LIMIT 1").fetchone()
            assert r["pay_status"] == "UNPAID"
            assert r["order_expires_at"] is not None
        gw.create_miniprogram_payment = orig_create

        # F02: 21 笔到期未付单，前 20 笔微信持续返回 500，第 21 笔返回 SUCCESS -> 第 2 轮即可成功补单第 21 笔！
        order_nos = []
        past = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0).isoformat()
        for _ in range(21):
            no = client.post("/api/orders", headers=bh, json={"promo_code": "", "agreed_no_refund": True}).json()["out_trade_no"]
            order_nos.append(no)
        with db.session() as conn:
            conn.executemany("UPDATE orders SET order_expires_at = ? WHERE out_trade_no = ?", [(past, n) for n in order_nos])

        target_21 = order_nos[-1]

        def fake_query(*, out_trade_no: str):
            if out_trade_no == target_21:
                return PayResult(
                    200,
                    json.dumps({
                        "out_trade_no": out_trade_no,
                        "trade_state": "SUCCESS",
                        "transaction_id": "WX_21_OK",
                        "appid": "wxbb9c2efd65d38402",
                        "mchid": "1600001234",
                        "amount": {"total": 100, "currency": "CNY"},
                        "payer": {"openid": "buyer_f01"},
                        "success_time": "2026-12-16T16:00:00+08:00",
                    }),
                    {
                        "out_trade_no": out_trade_no,
                        "trade_state": "SUCCESS",
                        "transaction_id": "WX_21_OK",
                        "appid": "wxbb9c2efd65d38402",
                        "mchid": "1600001234",
                        "amount": {"total": 100, "currency": "CNY"},
                        "payer": {"openid": "buyer_f01"},
                        "success_time": "2026-12-16T16:00:00+08:00",
                    },
                )
            return PayResult(500, '{"code":"SYSTEM_ERROR"}', {"code": "SYSTEM_ERROR"})

        gw.query_order = fake_query
        # 第 1 轮扫描前 20 笔全部 500 并设置 next_sync_at 退避
        client.post("/api/admin/orders/cleanup-expired", headers=ah)
        # 第 2 轮立刻轮转到第 21 笔并成功补单！
        r2 = client.post("/api/admin/orders/cleanup-expired", headers=ah)
        assert r2.json()["recovered_count"] == 1
        o21 = client.get(f"/api/orders/{target_21}?sync=false", headers=bh).json()
        assert o21["pay_status"] == "PAID"
        # F15: paid_at 必须是微信真实 success_time（2026-12-16T08:00:00+00:00），而非今天
        assert o21["paid_at"] == "2026-12-16T08:00:00+00:00"

    # F03: 旧库升级自动回填缺失的 order_expires_at
    legacy_db = tmp_path / "legacy_f03.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            out_trade_no TEXT NOT NULL UNIQUE,
            transaction_id TEXT NOT NULL DEFAULT '',
            buyer_openid TEXT NOT NULL,
            promo_code TEXT NOT NULL DEFAULT '',
            distributor_openid TEXT NOT NULL DEFAULT '',
            product_title TEXT NOT NULL,
            amount_fen INTEGER NOT NULL,
            commission_bps INTEGER NOT NULL DEFAULT 0,
            commission_fen INTEGER NOT NULL DEFAULT 0,
            profit_sharing_enabled INTEGER NOT NULL DEFAULT 0,
            pay_status TEXT NOT NULL DEFAULT 'UNPAID',
            split_status TEXT NOT NULL DEFAULT 'NONE',
            out_order_no TEXT NOT NULL DEFAULT '',
            wx_split_order_id TEXT NOT NULL DEFAULT '',
            split_attempts INTEGER NOT NULL DEFAULT 0,
            next_split_at TEXT NULL,
            split_fail_reason TEXT NOT NULL DEFAULT '',
            paid_at TEXT NULL,
            split_finished_at TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO orders (out_trade_no, buyer_openid, product_title, amount_fen, pay_status, created_at, updated_at)
        VALUES ('OLD_ORD_1', 'old_buyer', 'T', 100, 'UNPAID', '2026-12-15T00:00:00+00:00', '2026-12-15T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()
    s_leg = Settings(**{**_build_test_settings(tmp_path).__dict__, "db_path": legacy_db})
    app_leg = create_app(s_leg, enable_scheduler=False)
    with app_leg.state.db.session() as c:
        row = c.execute("SELECT order_expires_at FROM orders WHERE out_trade_no = 'OLD_ORD_1'").fetchone()
        assert row["order_expires_at"] == "2026-12-15T00:00:00+00:00"


# ================= 3. F06 自动解冻 + F07 5要素匹配 + F08 租约所有者防终态覆盖 + F26 30%硬拦截 =================


def test_f06_auto_unfreeze_f07_strict_match_f08_lease_owner_and_f26_cap(tmp_path: Path):
    app = create_app(_build_test_settings(tmp_path), enable_scheduler=False)
    db = app.state.db
    gw = app.state.pay_gateway

    with TestClient(app) as client:
        ah = _admin_headers(client)
        code = client.post("/api/admin/codes/generate", headers=ah, json={"count": 1, "prefix": "S"}).json()["codes"][0]["code"]
        dh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'dist_strict'}).json()['token']}"}
        client.post(f"/api/promo/{code}/bind", headers=dh, json={"agreed_terms": True})
        bh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'buyer_strict'}).json()['token']}"}

        def make_paid() -> str:
            no = client.post("/api/orders", headers=bh, json={"promo_code": code, "agreed_no_refund": True}).json()["out_trade_no"]
            client.post(f"/api/mock/pay-success/{no}?trigger_split_now=false")
            return no

        # F06: 403 NO_RELATION 永久失败 -> 自动调用 unfreeze_order；先测 PROCESSING 绝不标终态，再测 FINISHED 才转 FAILED_CLOSED！
        o_unfreeze = make_paid()
        unfreeze_calls = []
        gw.request_profitsharing = lambda **kw: PayResult(
            403, '{"code":"NO_RELATION","message":"分账接收方关系不存在"}', {"code": "NO_RELATION", "message": "分账接收方关系不存在"}
        )
        gw.unfreeze_order = lambda **kw: (
            unfreeze_calls.append(kw),
            PayResult(
                200,
                json.dumps({"transaction_id": kw["transaction_id"], "out_order_no": kw["out_order_no"], "order_id": "UF1", "state": "PROCESSING"}),
                {"transaction_id": kw["transaction_id"], "out_order_no": kw["out_order_no"], "order_id": "UF1", "state": "PROCESSING"},
            ),
        )[1]
        res_uf_proc = process_order_split(db, gw, o_unfreeze)
        assert res_uf_proc["split_status"] == "UNFREEZING"
        assert res_uf_proc["unfreezed"] is False
        assert len(unfreeze_calls) == 1

        # Late ambiguous unfreeze stays unresolved and does not re-enter the busy queue.
        with db.session() as co:
            co.execute("UPDATE orders SET split_attempts=51 WHERE out_trade_no=?", (o_unfreeze,))
        gw.query_profitsharing = lambda **kw: PayResult(200, "{}", {})
        unresolved = process_order_split(db, gw, o_unfreeze, force=True)
        assert unresolved["split_status"] == "UNFREEZING" and unresolved["next_split_at"]
        with db.session() as co:
            assert co.execute("SELECT next_split_at > updated_at FROM orders WHERE out_trade_no=?", (o_unfreeze,)).fetchone()[0] == 1

        for details in ({}, {"receivers":[{"type":"MERCHANT_ID","account":"different-merchant","result":"SUCCESS"}]}):
            gw.query_profitsharing = lambda **kw: PayResult(200, "", {
                "state":"FINISHED", "transaction_id":kw["transaction_id"], "out_order_no":kw["out_order_no"], **details})
            uncertain = process_order_split(db, gw, o_unfreeze, force=True)
            assert uncertain["split_status"] == "UNFREEZING" and uncertain["next_split_at"]
            assert not uncertain["unfreezed"] and "补发" not in uncertain["reason"]

        # 再次调度进入 UNFREEZING 查询阶段，返回 FINISHED + MERCHANT_ID SUCCESS -> 确认转 FAILED_CLOSED
        gw.query_profitsharing = lambda **kw: PayResult(
            200,
            json.dumps({
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "UF1",
                "state": "FINISHED",
                "receivers": [{"type": "MERCHANT_ID", "account": "1600001234", "amount": 0, "result": "SUCCESS"}],
            }),
            {
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "UF1",
                "state": "FINISHED",
                "receivers": [{"type": "MERCHANT_ID", "account": "1600001234", "amount": 0, "result": "SUCCESS"}],
            },
        )
        res_f06 = process_order_split(db, gw, o_unfreeze, force=True)
        assert res_f06["split_status"] == "FAILED_CLOSED"
        assert res_f06["unfreezed"] is True

        # 恢复 mock 默认解冻成功应答给后续 F26 用例
        gw.unfreeze_order = lambda **kw: PayResult(
            200,
            json.dumps({
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "UF_OK",
                "state": "FINISHED",
                "receivers": [{"type": "MERCHANT_ID", "account": "1600001234", "amount": 0, "result": "SUCCESS"}],
            }),
            {
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "UF_OK",
                "state": "FINISHED",
                "receivers": [{"type": "MERCHANT_ID", "account": "1600001234", "amount": 0, "result": "SUCCESS"}],
            },
        )

        # F07: 微信返回其他接收人或错误金额 -> 绝不可标为 SUCCESS！
        o_mismatch = make_paid()
        gw.request_profitsharing = lambda **kw: PayResult(
            200,
            json.dumps({
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "WX_BAD_REC",
                "state": "FINISHED",
                "receivers": [{"type": "PERSONAL_OPENID", "account": "someone_else", "amount": 30, "result": "SUCCESS"}],
            }),
            {
                "transaction_id": kw["transaction_id"],
                "out_order_no": kw["out_order_no"],
                "order_id": "WX_BAD_REC",
                "state": "FINISHED",
                "receivers": [{"type": "PERSONAL_OPENID", "account": "someone_else", "amount": 30, "result": "SUCCESS"}],
            },
        )
        res_f07 = process_order_split(db, gw, o_mismatch)
        assert res_f07["split_status"] == "PROCESSING"
        with db.session() as co:
            original = co.execute("SELECT out_order_no FROM orders WHERE out_trade_no=?", (o_mismatch,)).fetchone()[0]
            co.execute("UPDATE orders SET split_attempts=51 WHERE out_trade_no=?", (o_mismatch,))
        lookups = []
        def unknown(**kw):
            lookups.append(kw["out_order_no"])
            return PayResult(404, "", {"code":"ORDER_NOT_EXIST"})
        gw.query_profitsharing = unknown
        again = process_order_split(db, gw, o_mismatch, force=True)
        assert again["split_status"] == "PROCESSING" and lookups == [original]
        assert "SPLIT_RESULT_MISMATCH" in res_f07["raw_reason"]

        # Uncertain first submission: three spaced, scoped no-record responses
        # allow replay with the original immutable split ID, not a fresh transfer.
        timed_out = make_paid()
        submitted = []
        def timeout_split(**kw):
            submitted.append(kw["out_order_no"])
            return PayResult(503, "", {"code":"SYSTEM_ERROR"})
        gw.request_profitsharing = timeout_split
        assert process_order_split(db, gw, timed_out)["split_status"] == "PROCESSING"
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PROCESSING"
        gw.query_profitsharing = lambda **kw: PayResult(200, "", {})
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PROCESSING"
        gw.query_profitsharing = unknown
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PROCESSING"
        with db.session() as co:
            co.execute("UPDATE orders SET split_missing_since='2000-01-01T00:00:00+00:00' WHERE out_trade_no=?", (timed_out,))
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PROCESSING"
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PENDING"
        assert process_order_split(db, gw, timed_out, force=True)["split_status"] == "PROCESSING"
        assert len(submitted) == 2 and submitted[0] == submitted[1]

        # F08: 租约过期后新线程已写 SUCCESS，旧线程晚归返回失败绝不能覆盖 SUCCESS！
        o_lease = make_paid()
        old_entered = threading.Event()
        let_old_finish = threading.Event()
        call_idx = 0

        def race_split(**kw):
            nonlocal call_idx
            call_idx += 1
            if call_idx == 1:
                old_entered.set()
                let_old_finish.wait(timeout=5)
                return PayResult(400, '{"code":"PARAM_ERROR","message":"stale fail"}', {"code": "PARAM_ERROR", "message": "stale fail"})
            return PayResult(
                200,
                json.dumps({
                    "transaction_id": kw["transaction_id"],
                    "out_order_no": kw["out_order_no"],
                    "order_id": "WX_NEW_OK",
                    "state": "FINISHED",
                    "receivers": [{"type": "PERSONAL_OPENID", "account": "dist_strict", "amount": 30, "result": "SUCCESS"}],
                }),
                {
                    "transaction_id": kw["transaction_id"],
                    "out_order_no": kw["out_order_no"],
                    "order_id": "WX_NEW_OK",
                    "state": "FINISHED",
                    "receivers": [{"type": "PERSONAL_OPENID", "account": "dist_strict", "amount": 30, "result": "SUCCESS"}],
                },
            )

        gw.request_profitsharing = race_split
        t1 = threading.Thread(target=process_order_split, args=(db, gw, o_lease))
        t1.start()
        assert old_entered.wait(timeout=3)
        # 模拟租约过期，新线程接管并成功分账
        past_lock = (datetime.now(timezone.utc) - timedelta(seconds=60)).replace(microsecond=0).isoformat()
        with db.session() as conn:
            conn.execute("UPDATE orders SET split_lock_until = ? WHERE out_trade_no = ?", (past_lock, o_lease))
        res_new = process_order_split(db, gw, o_lease)
        assert res_new["split_status"] == "SUCCESS"
        let_old_finish.set()
        t1.join(timeout=5)
        with db.session() as conn:
            final_st = conn.execute("SELECT split_status FROM orders WHERE out_trade_no = ?", (o_lease,)).fetchone()["split_status"]
            assert final_st == "SUCCESS"

        # F26: 脏历史订单 80% 佣金发款前本地拦截，绝不发给微信！
        o_dirty = make_paid()
        with db.session() as conn:
            conn.execute("UPDATE orders SET commission_fen = 80 WHERE out_trade_no = ?", (o_dirty,))
        called_wx_for_dirty = False
        gw.request_profitsharing = lambda **kw: (_ for _ in ()).throw(AssertionError("绝不可向微信发送超 30% 请求"))
        res_f26 = process_order_split(db, gw, o_dirty)
        assert not called_wx_for_dirty
        assert res_f26["split_status"] == "FAILED_CLOSED"
        assert "30%" in res_f26["reason"]


# ================= 4. F10/F11 回调扩展防线 + F13 脏日期 + F22 限流与中文密码 + F23/F24/F32/F33 =================


def test_f10_f13_f22_f23_f24_f32_f33(tmp_path: Path):
    # F22: 中文管理员密码支持（不 500）+ 5 次错误触发 429 限流
    app = create_app(_build_test_settings(tmp_path, admin_password="老板强密码2026!"), enable_scheduler=False)
    db = app.state.db

    with TestClient(app) as client:
        for _ in range(5):
            r_bad = client.post("/api/admin/login", json={"password": "错中文密码"})
            assert r_bad.status_code == 401
        assert client.post("/api/admin/login", json={"password": "老板强密码2026!"}).status_code == 429

    app2 = create_app(_build_test_settings(tmp_path, admin_password="老板强密码2026!"), enable_scheduler=False)
    with TestClient(app2) as client:
        ah = _admin_headers(client, password="老板强密码2026!")

        # F10: 浮点金额 100.9、错误币种 USD、错付款人、重复 transaction_id 全部拒绝
        bh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'b_f10'}).json()['token']}"}
        o1 = client.post("/api/orders", headers=bh, json={"promo_code": "", "agreed_no_refund": True}).json()["out_trade_no"]
        o2 = client.post("/api/orders", headers=bh, json={"promo_code": "", "agreed_no_refund": True}).json()["out_trade_no"]

        base_res = {
            "trade_state": "SUCCESS",
            "out_trade_no": o1,
            "transaction_id": "WX_UNIQ_TX_1",
            "appid": "wxbb9c2efd65d38402",
            "mchid": "1600001234",
            "amount": {"total": 100, "currency": "CNY"},
            "payer": {"openid": "b_f10"},
        }
        assert client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": {**base_res, "amount": {"total": 100.9, "currency": "CNY"}}}).status_code == 400
        assert client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": {**base_res, "amount": {"total": 100, "currency": "USD"}}}).status_code == 400
        assert client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": {**base_res, "payer": {"openid": "wrong_user"}}}).status_code == 400
        assert client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": base_res}).status_code == 200
        # 同一 transaction_id 试图入账 o2 -> 400 拒绝
        assert client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": {**base_res, "out_trade_no": o2}}).status_code == 400

        # F13: 脏日期（无时区 & NOT_A_DATE）不 500 且 fail-closed 视为过期
        c = client.post("/api/admin/codes/generate", headers=ah, json={"count": 1, "prefix": "D"}).json()["codes"][0]["code"]
        with app2.state.db.session() as conn:
            conn.execute("UPDATE promo_codes SET expires_at = '2020-01-01T00:00:00' WHERE code = ?", (c,))
        assert client.get(f"/api/promo/{c}").json()["is_expired"] is True
        with app2.state.db.session() as conn:
            conn.execute("UPDATE promo_codes SET expires_at = 'NOT_A_DATE' WHERE code = ?", (c,))
        assert client.get(f"/api/promo/{c}").json()["is_expired"] is True

        # F24: 摊主通知开关持久化
        c_ok = client.post("/api/admin/codes/generate", headers=ah, json={"count": 1, "prefix": "N"}).json()["codes"][0]["code"]
        dh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'v_notify'}).json()['token']}"}
        client.post(f"/api/promo/{c_ok}/bind", headers=dh, json={"agreed_terms": True})
        assert client.get("/api/distributor/dashboard", headers=dh).json()["notify_enabled"] is False
        assert client.post("/api/distributor/notify-preference", headers=dh, json={"enabled": True}).status_code == 200
        assert client.get("/api/distributor/dashboard", headers=dh).json()["notify_enabled"] is True
        assert client.post("/api/distributor/notify-preference", headers=dh, json={"enabled": False}).status_code == 200
        assert client.get("/api/distributor/dashboard", headers=dh).json()["notify_enabled"] is False

        # F23: 我的订单分页（105 笔全部可翻页访问）+ CSV 流式导出不截断 + B27 LF 转义
        now_iso = utc_now_iso()
        with app2.state.db.session() as conn:
            for i in range(105):
                conn.execute(
                    """
                    INSERT INTO orders (
                        out_trade_no, buyer_openid, product_title, amount_fen,
                        pay_status, split_status, created_at, updated_at
                    ) VALUES (?, 'b_many', '\n=HYPERLINK("x")', 100, 'PAID', 'NONE', ?, ?)
                    """,
                    (f"ORD_M_{i:04d}", now_iso, now_iso),
                )
        bmh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'b_many'}).json()['token']}"}
        p1 = client.get("/api/orders/mine?limit=50&offset=0", headers=bmh).json()
        p3 = client.get("/api/orders/mine?limit=50&offset=100", headers=bmh).json()
        assert p1["total"] == 105 and p1["has_more"] is True and len(p1["items"]) == 50
        assert p3["has_more"] is False and len(p3["items"]) == 5

        csv_text = client.get("/api/admin/orders/export-csv?days=0", headers=ah).content.decode("utf-8-sig")
        assert "'\n=HYPERLINK" in csv_text

        # F33: 未知英文错误也有中文兜底建议
        msg_unknown = translate_wx_split_error("WEIRD_UNKNOWN_CODE: something broke")
        assert "请核对微信商户平台" in msg_unknown and "WEIRD_UNKNOWN_CODE" in msg_unknown


# ================= 5. F20 强配置校验（EC私钥/低熵密钥/默认uvicorn退出） + F19 发货40001刷新与空JSON拒判 =================


def test_f20_ec_key_weak_config_and_uvicorn_fail_fast_plus_f19_shipping(tmp_path: Path, monkeypatch):
    # F20: 低熵密钥、重复密码、内网 IP、短 APIv3 密钥均拦截
    bad_cfg = Settings(
        mock_mode=False,
        port=8000,
        public_base_url="https://192.168.1.10",
        db_path=tmp_path / "b.db",
        app_secret="aaaaaaaaaaaaaaaaaaaa",
        admin_password="11111111",
        commission_bps=3000,
        allow_self_purchase_split=False,
        split_delay_seconds=65,
        order_expire_minutes=15,
        support_wechat="",
        support_phone="",
        wx_appid="wx1",
        wx_appsecret="sec",
        wx_subscribe_template_id="",
        wx_subscribe_fields="thing1,amount2,amount3,character_string4",
        enable_wx_shipping_upload=False,
        wxpay_mchid="1600000000",
        wxpay_apiv3_key="short",
        wxpay_cert_serial_no="SER",
        wxpay_private_key_path=tmp_path / "missing.pem",
        wxpay_public_key_id="",
        wxpay_public_key_path=tmp_path / "pub.pem",
        wxpay_cert_dir=tmp_path / "certs",
    )
    with pytest.raises(ValueError) as exc:
        validate_production_settings(bad_cfg)
    assert "APP_SECRET" in str(exc.value)
    assert "ADMIN_PASSWORD" in str(exc.value)
    assert "PUBLIC_BASE_URL" in str(exc.value)
    assert "WXPAY_APIV3_KEY" in str(exc.value)

    # F20: EC 私钥在初始化阶段即被拒绝（不等第一次支付才炸）
    ec_key = ec.generate_private_key(ec.SECP256R1())
    ec_path = tmp_path / "ec_key.pem"
    ec_path.write_bytes(
        ec_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    _, pub_path = _generate_rsa_pem_pair(tmp_path)
    ec_cfg = Settings(
        mock_mode=False,
        port=8000,
        public_base_url="https://pay.realbiz.cn",
        db_path=tmp_path / "ec.db",
        app_secret="StrongRandomSecretKey#2026_XYZ!",
        admin_password="RealStrongPassword#2026",
        commission_bps=3000,
        allow_self_purchase_split=False,
        split_delay_seconds=65,
        order_expire_minutes=15,
        support_wechat="",
        support_phone="",
        wx_appid="wxbb9c2efd65d38402",
        wx_appsecret="real_sec_abc",
        wx_subscribe_template_id="",
        wx_subscribe_fields="thing1,amount2,amount3,character_string4",
        enable_wx_shipping_upload=False,
        wxpay_mchid="1612345678",
        wxpay_apiv3_key="12345678901234567890123456789012",
        wxpay_cert_serial_no="SERIAL12345678",
        wxpay_private_key_path=ec_path,
        wxpay_public_key_id="PUB_KEY_ID_REAL",
        wxpay_public_key_path=pub_path,
        wxpay_cert_dir=tmp_path / "certs",
    )
    with pytest.raises(WeChatPayError):
        WeChatPayGateway(ec_cfg)

    # F19: 微信发货空 JSON {} / 502 绝不判成功，40001 自动刷新 token 并重试成功
    priv_path, pub_path2 = _generate_rsa_pem_pair(tmp_path)
    prod_cfg = Settings(**{**ec_cfg.__dict__, "wxpay_private_key_path": priv_path, "wxpay_public_key_path": pub_path2})
    app_p = create_app(prod_cfg, enable_scheduler=False)
    mc = app_p.state.mini_client

    token_fetches = 0
    post_calls = 0

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError("http err")

        def json(self):
            return self._payload

    async def fake_get(self, url, **kwargs):
        nonlocal token_fetches
        token_fetches += 1
        return FakeResp(200, {"access_token": f"TK_{token_fetches}", "expires_in": 7200})

    async def fake_post(self, url, **kwargs):
        nonlocal post_calls
        post_calls += 1
        if post_calls == 1:
            return FakeResp(200, {})  # 空 JSON 必须判失败！
        if post_calls == 2:
            return FakeResp(200, {"errcode": 40001, "errmsg": "invalid credential"})
        return FakeResp(200, {"errcode": 0, "errmsg": "ok"})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    r_empty = asyncio.run(mc.upload_virtual_shipping_info(transaction_id="T1", buyer_openid="o1", item_desc="x"))
    assert r_empty["ok"] is False

    r_retry = asyncio.run(mc.upload_virtual_shipping_info(transaction_id="T2", buyer_openid="o1", item_desc="x"))
    assert r_retry["ok"] is True
    assert token_fetches == 2  # 40001 触发了第二次刷新 token！

    # F20: 默认 uvicorn（不加 --lifespan on）在无效生产配置下也立即非零退出！
    env_bad = {
        **dict(**__import__("os").environ),
        "MOCK_MODE": "false",
        "PUBLIC_BASE_URL": "http://127.0.0.1:8000",
        "APP_SECRET": "weak",
        "ADMIN_PASSWORD": "weak",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "18999"],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env_bad,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode != 0


# ================= 6. N01/N02/N03/N08: 老库多码幂等重启 + 隔离码禁启用改绑 + 旧连续空码作废 + 重复tx隔离 =================


def test_legacy_migrations_idempotent_quarantine_and_duplicate_tx(tmp_path: Path):
    legacy_db = tmp_path / "legacy_n01_n08.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE distributors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            openid TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            real_name TEXT NOT NULL DEFAULT '',
            receiver_added INTEGER NOT NULL DEFAULT 0,
            receiver_add_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE promo_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            batch_name TEXT NOT NULL DEFAULT '',
            activation_code TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'UNBOUND',
            distributor_id INTEGER NULL,
            distributor_openid TEXT NOT NULL DEFAULT '',
            bound_at TEXT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            out_trade_no TEXT NOT NULL UNIQUE,
            transaction_id TEXT NOT NULL DEFAULT '',
            buyer_openid TEXT NOT NULL,
            promo_code TEXT NOT NULL DEFAULT '',
            distributor_openid TEXT NOT NULL DEFAULT '',
            product_title TEXT NOT NULL,
            amount_fen INTEGER NOT NULL,
            commission_bps INTEGER NOT NULL DEFAULT 0,
            commission_fen INTEGER NOT NULL DEFAULT 0,
            profit_sharing_enabled INTEGER NOT NULL DEFAULT 0,
            pay_status TEXT NOT NULL DEFAULT 'UNPAID',
            split_status TEXT NOT NULL DEFAULT 'NONE',
            out_order_no TEXT NOT NULL DEFAULT '',
            wx_split_order_id TEXT NOT NULL DEFAULT '',
            split_attempts INTEGER NOT NULL DEFAULT 0,
            next_split_at TEXT NULL,
            split_fail_reason TEXT NOT NULL DEFAULT '',
            paid_at TEXT NULL,
            split_finished_at TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO distributors (id, openid, display_name, created_at, updated_at)
        VALUES (1, 'old_vendor', '老摊主', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        INSERT INTO promo_codes (code, status, distributor_id, distributor_openid, created_at)
        VALUES ('OLD0001', 'BOUND', 1, 'old_vendor', '2026-01-01T00:00:00+00:00');
        INSERT INTO promo_codes (code, status, distributor_id, distributor_openid, created_at)
        VALUES ('OLD0002', 'BOUND', 1, 'old_vendor', '2026-01-01T00:00:00+00:00');
        INSERT INTO promo_codes (code, status, distributor_id, distributor_openid, created_at)
        VALUES ('OLD_FREE_1', 'UNBOUND', NULL, '', '2026-01-01T00:00:00+00:00');
        INSERT INTO orders (out_trade_no, transaction_id, buyer_openid, product_title, amount_fen, pay_status, paid_at, created_at, updated_at)
        VALUES ('DUP_1', 'SAME_TX_LEGACY', 'b1', 'T', 100, 'PAID', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        INSERT INTO orders (out_trade_no, transaction_id, buyer_openid, product_title, amount_fen, pay_status, paid_at, created_at, updated_at)
        VALUES ('DUP_2', 'SAME_TX_LEGACY', 'b2', 'T', 100, 'PAID', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    cfg = Settings(**{**_build_test_settings(tmp_path).__dict__, "db_path": legacy_db})
    # 第 1 次启动迁移
    app1 = create_app(cfg, enable_scheduler=False)
    # N01: 第 2 次启动同一个库必须 100% 幂等不崩溃！
    app2 = create_app(cfg, enable_scheduler=False)

    with TestClient(app2) as client:
        ah = _admin_headers(client)
        # N02: 隔离的旧冲突码 OLD0001 严禁被 ENABLE 复活或改绑
        assert client.post("/api/admin/codes/OLD0001/status", headers=ah, json={"action": "ENABLE"}).status_code == 400
        # N03: 历史可猜未绑定空码 OLD_FREE_1 已被隔离，查询 404、绑定 400
        assert client.get("/api/promo/OLD_FREE_1").status_code == 404
        dh = {"Authorization": f"Bearer {client.post('/api/auth/login', json={'mock_openid': 'attacker'}).json()['token']}"}
        assert client.post("/api/promo/OLD_FREE_1/bind", headers=dh, json={"agreed_terms": True}).status_code == 400
        # N08: 重复交易号脏订单已被隔离，总营收只计 100 分而非 200 分
        ov = client.get("/api/admin/overview?days=0", headers=ah).json()["summary"]
        assert ov["gross_fen"] == 100

