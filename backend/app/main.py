from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .h5 import install_h5, identity_from_cookie
from .config import Settings, load_settings, validate_production_settings
from .db import Database, utc_now_iso
from .log_sanitize import install_httpx_redaction
from .qr_gen import build_qr_zip, render_qr_png
from .split_worker import (
    RETRY_BACKOFF_SECONDS,
    compute_commission_fen,
    process_order_split,
    run_split_scheduler,
    sync_and_close_expired_orders,
    verify_wx_paid_payload,
)
from .wechat_auth import AuthError, code2session, issue_token, verify_token
from .wechat_mini import WeChatMiniClient
from .wechat_pay import WeChatPayError, WeChatPayGateway, translate_wx_split_error

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# F21 / N09 修复：全局安装脱敏 Filter 与 Formatter，彻底防止任何 logger/handler 输出 AppSecret 或 access_token
install_httpx_redaction()

logger = logging.getLogger("wx_dist.api")

ADMIN_HTML_PATH = Path(__file__).resolve().parent / "admin_ui.html"
CN_TZ = timezone(timedelta(hours=8))
CODE_TOKEN_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 去歧义 Base32，10位约50bit熵防枚举
MAX_ZIP_EXPORT_CODES = 2000

# 管理员登录按 IP 滑窗防爆破参数（10 分钟内错误 5 次锁定 10 分钟）
ADMIN_LOGIN_MAX_FAILURES = 5
ADMIN_LOGIN_WINDOW_SECONDS = 600


# ================= 请求体模型 =================


class LoginReq(BaseModel):
    code: str = Field(default="", description="wx.login 返回的临时登录凭证")
    mock_openid: str | None = Field(default=None, description="仅 MOCK_MODE 下允许自定义 openid")


class BindCodeReq(BaseModel):
    # F17 修复：移除默认值，必须显式主动传入 agreed_terms=True
    agreed_terms: bool = Field(..., description="必须主动勾选同意分销收款授权协议")
    display_name: str = Field(default="", max_length=40)
    phone: str = Field(default="", max_length=30)
    real_name: str = Field(default="", max_length=40, description="选填，若填则微信分账会做实名校验")


class NotifyPreferenceReq(BaseModel):
    enabled: bool = Field(..., description="是否开启成交通知推送")


class CreateOrderReq(BaseModel):
    product_id: int | None = Field(default=None, description="所选商品档位ID，为空时默认取第一个可售上架商品")
    promo_code: str = Field(default="", max_length=64)
    entry_page: str = Field(default="", max_length=64, description="网页结账会话，不是推广凭证")
    checkout_intent: str = Field(default="", max_length=64)
    quantity: int = Field(default=1, ge=1, le=1, description="每单一个套餐；不是参与者人数")
    # F17 修复：移除默认值，买家必须主动勾选确认不支持无理由退款
    agreed_no_refund: bool = Field(..., description="买家必须主动勾选确认购买与不可退款说明")


class AdminLoginReq(BaseModel):
    password: str


class GenerateCodesReq(BaseModel):
    count: int = Field(default=10, ge=1, le=500)
    prefix: str = Field(default="A", min_length=1, max_length=8)
    batch_name: str = Field(default="", max_length=40)
    expires_date: str = Field(default="", max_length=20, description="选填 YYYY-MM-DD（北京时间23:59:59过期）")


class CodeStatusReq(BaseModel):
    action: str = Field(..., pattern="^(DISABLE|ENABLE)$")


class ProductUpsertReq(BaseModel):
    title: str = Field(..., min_length=1, max_length=60)
    subtitle: str = Field(default="", max_length=200)
    price_fen: int = Field(..., ge=1, le=10000000)
    validity_type: str = Field(default="PERMANENT", pattern="^(PERMANENT|DAYS|FIXED_DATE)$")
    validity_days: int = Field(default=0, ge=0, le=3650)
    validity_until: str = Field(default="", max_length=20)
    sort_order: int = Field(default=100, ge=0, le=9999)
    is_active: bool = Field(default=True)


class RuntimeSettingsReq(BaseModel):
    commission_bps: int = Field(..., ge=3000, le=3000)
    split_delay_seconds: int = Field(..., ge=1, le=86400 * 25)
    order_expire_minutes: int = Field(..., ge=5, le=1440)
    allow_self_purchase_split: bool = Field(...)
    support_wechat: str = Field(default="", max_length=60)
    support_phone: str = Field(default="", max_length=30)
    wx_subscribe_template_id: str = Field(default="", max_length=120)
    wx_subscribe_fields: str = Field(default="thing1,amount2,amount3,character_string4", max_length=160)
    enable_wx_shipping_upload: bool = Field(default=False)


# ================= 日期、有效期与安全工具 =================


def _beijing_day_utc_range(days_ago: int = 0, now_utc: datetime | None = None) -> tuple[str, str]:
    base_utc = now_utc or datetime.now(timezone.utc)
    cn_now = base_utc.astimezone(CN_TZ)
    cn_start = (cn_now - timedelta(days=days_ago)).replace(hour=0, minute=0, second=0, microsecond=0)
    cn_end = cn_start + timedelta(days=1)
    return (
        cn_start.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
        cn_end.astimezone(timezone.utc).replace(microsecond=0).isoformat(),
    )


def _parse_beijing_date_end_utc(date_str: str) -> str:
    clean = (date_str or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="固定截止日期不能为空（格式：YYYY-MM-DD）")
    try:
        dt = datetime.strptime(clean, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=CN_TZ)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期格式错误（应为 YYYY-MM-DD）: {clean}") from exc


def _validate_product_validity(req: ProductUpsertReq) -> None:
    if req.validity_type == "DAYS" and req.validity_days < 1:
        raise HTTPException(status_code=400, detail="选择“购买后 N 天有效”时，有效天数必须 >= 1")
    if req.validity_type == "FIXED_DATE":
        _parse_beijing_date_end_utc(req.validity_until)


def _format_validity_label(validity_type: str, validity_days: int, validity_until: str) -> str:
    if validity_type == "DAYS" and validity_days > 0:
        return f"购买后 {validity_days} 天内有效"
    if validity_type == "FIXED_DATE" and validity_until:
        return f"有效期至 {validity_until}"
    return "永久有效"


def _compute_entitlement_expires_at(
    validity_type: str,
    validity_days: int,
    validity_until: str,
    paid_dt_utc: datetime,
) -> str | None:
    if validity_type == "DAYS" and validity_days > 0:
        return (paid_dt_utc + timedelta(days=validity_days)).replace(microsecond=0).isoformat()
    if validity_type == "FIXED_DATE" and validity_until:
        return _parse_beijing_date_end_utc(validity_until)
    return None


def _is_iso_expired(iso_str: str | None) -> bool:
    """
    F13 修复：
    - None / 空串 -> False（未设置截止日）
    - 无时区 ISO 日期 -> 自动补齐 UTC，绝不抛 500 TypeError
    - 非法脏日期（如 NOT_A_DATE）-> fail-closed 返回 True（视为已过期，阻止分账与绑定）
    """
    if iso_str is None:
        return False
    text = str(iso_str).strip()
    if not text:
        return False
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        logger.warning("检测到非法到期时间字符串，按 fail-closed 视为已过期: %r", iso_str)
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc) <= datetime.now(timezone.utc)


def _is_product_expired(product: dict[str, Any]) -> bool:
    """F16 修复：判断固定截止日商品是否已经过期不可售。"""
    if product.get("validity_type") != "FIXED_DATE":
        return False
    raw_until = (product.get("validity_until") or "").strip()
    if not raw_until:
        return True
    try:
        end_utc = _parse_beijing_date_end_utc(raw_until)
    except HTTPException:
        return True
    return _is_iso_expired(end_utc)


def _format_beijing_time(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    text = str(iso_str).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


def _csv_safe_cell(val: Any) -> str:
    """V2-07a & B27 修复：防范 Excel CSV 公式注入（包括 =, +, -, @, TAB, CR, LF 开头文本）。"""
    text = "" if val is None else str(val)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + text
    return text


def _gen_unguessable_token(length: int = 10) -> str:
    """F05 修复：生成 10 位高熵加密随机凭证（~50 bit 熵），杜绝远程枚举猜码抢绑。"""
    return "".join(secrets.choice(CODE_TOKEN_ALPHABET) for _ in range(length))


def _serialize_product(row: Any) -> dict[str, Any]:
    p = dict(row)
    expired = _is_product_expired(p)
    return {
        "id": p["id"],
        "title": p["title"],
        "subtitle": p["subtitle"],
        "price_fen": int(p["price_fen"]),
        "price_yuan": f"{int(p['price_fen']) / 100:.2f}",
        "validity_type": p["validity_type"],
        "validity_days": int(p["validity_days"]),
        "validity_until": p["validity_until"],
        "validity_label": _format_validity_label(
            p["validity_type"], int(p["validity_days"]), p["validity_until"]
        ),
        "sort_order": int(p["sort_order"]),
        "is_active": bool(p["is_active"]),
        "is_expired": expired,
    }


class _AdminLoginLimiter:
    """F22 修复：基于 IP 的管理员登录防爆破滑窗限流器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = defaultdict(list)

    def check_blocked(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            ts_list = [t for t in self._failures.get(ip, []) if now - t < ADMIN_LOGIN_WINDOW_SECONDS]
            self._failures[ip] = ts_list
            if len(ts_list) >= ADMIN_LOGIN_MAX_FAILURES:
                retry_after = int(ADMIN_LOGIN_WINDOW_SECONDS - (now - ts_list[0])) + 1
                return max(1, retry_after)
            return 0

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            ts_list = [t for t in self._failures.get(ip, []) if now - t < ADMIN_LOGIN_WINDOW_SECONDS]
            ts_list.append(now)
            self._failures[ip] = ts_list

    def clear(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)


# ================= 应用工厂 =================


def create_app(settings: Settings | None = None, enable_scheduler: bool = True) -> FastAPI:
    cfg = settings or load_settings()
    validate_production_settings(cfg)

    db = Database(cfg.db_path, settings=cfg)
    pay_gateway = WeChatPayGateway(cfg)
    mini_client = WeChatMiniClient(cfg)
    login_limiter = _AdminLoginLimiter()

    stop_event = asyncio.Event()

    def _mark_order_paid(
        out_trade_no: str,
        transaction_id: str,
        paid_at_iso: str | None = None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """
        将订单原子置为 PAID：
        - F15 修复：优先使用微信实际支付时间 success_time（paid_at_iso）记录 paid_at 与计算 N 天权益；
        - V2-04b：只按订单自身的权益快照计算有效期；
        - F10：transaction_id 全局唯一索引保护，防同一交易单计入两笔不同订单；
        - N2：已 PAID 或已 REFUNDED 的订单绝不被覆盖！
        """
        runtime = db.get_runtime_config(cfg)
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now = now_dt.isoformat()

        effective_paid_dt = now_dt
        if paid_at_iso:
            try:
                parsed_paid = datetime.fromisoformat(paid_at_iso)
                if parsed_paid.tzinfo is None:
                    parsed_paid = parsed_paid.replace(tzinfo=timezone.utc)
                effective_paid_dt = parsed_paid.astimezone(timezone.utc).replace(microsecond=0)
            except ValueError:
                effective_paid_dt = now_dt
        effective_paid_iso = effective_paid_dt.isoformat()

        delay_sec = 1 if cfg.mock_mode else max(int(runtime["split_delay_seconds"]), 60)
        next_split_at = (max(now_dt, effective_paid_dt) + timedelta(seconds=delay_sec)).isoformat()

        try:
            with db.session(immediate=True) as conn:
                row = conn.execute("SELECT * FROM orders WHERE out_trade_no = ?", (out_trade_no,)).fetchone()
                if not row:
                    return None, False
                order = dict(row)
                if order["pay_status"] in ("PAID", "REFUNDED"):
                    return order, False

                # F10 二次防御：禁止同一微信交易号绑定到两笔不同本地订单
                dup_tx = conn.execute(
                    "SELECT out_trade_no FROM orders WHERE transaction_id = ? AND out_trade_no != ? LIMIT 1",
                    (transaction_id, out_trade_no),
                ).fetchone()
                if dup_tx:
                    logger.error(
                        "拒绝重复 transaction_id 入账: tx=%s existing_order=%s new_order=%s",
                        transaction_id,
                        dup_tx["out_trade_no"],
                        out_trade_no,
                    )
                    return None, False

                ent_expires_at = _compute_entitlement_expires_at(
                    order.get("entitlement_validity_type") or "PERMANENT",
                    int(order.get("entitlement_validity_days") or 0),
                    order.get("entitlement_validity_until") or "",
                    effective_paid_dt,
                )

                updated = conn.execute(
                    """
                    UPDATE orders
                    SET pay_status = 'PAID',
                        transaction_id = ?,
                        paid_at = ?,
                        entitlement_expires_at = ?,
                        split_status = CASE WHEN profit_sharing_enabled = 1 THEN 'PENDING' ELSE 'NONE' END,
                        next_split_at = CASE WHEN profit_sharing_enabled = 1 THEN ? ELSE NULL END,
                        next_sync_at = NULL,
                        updated_at = ?
                    WHERE out_trade_no = ? AND pay_status IN ('UNPAID', 'CLOSED')
                    """,
                    (transaction_id, effective_paid_iso, ent_expires_at, next_split_at, now, out_trade_no),
                )
                fresh = conn.execute("SELECT * FROM orders WHERE out_trade_no = ?", (out_trade_no,)).fetchone()
                return (dict(fresh) if fresh else None), updated.rowcount > 0
        except sqlite3.IntegrityError:
            logger.error("transaction_id 唯一约束冲突: tx=%s order=%s", transaction_id, out_trade_no)
            return None, False

    async def _post_paid_side_effects(order: dict[str, Any]) -> None:
        """支付成功后异步执行：1) 仅向开启了 notify_enabled 的摊主推送订阅消息；2) 按开关上报微信发货信息。"""
        if cfg.wx_channel != "mini":
            return
        runtime = db.get_runtime_config(cfg)
        if order.get("distributor_openid") and runtime.get("wx_subscribe_template_id"):
            with db.session() as conn:
                dist = conn.execute(
                    "SELECT notify_enabled FROM distributors WHERE openid = ?",
                    (order["distributor_openid"],),
                ).fetchone()
            if dist and int(dist["notify_enabled"]) == 1:
                await mini_client.send_commission_subscribe_msg(
                    touser_openid=order["distributor_openid"],
                    template_id=runtime["wx_subscribe_template_id"],
                    product_title=order["product_title"],
                    amount_fen=int(order["amount_fen"]),
                    commission_fen=int(order["commission_fen"]),
                    out_trade_no=order["out_trade_no"],
                    fields_csv=runtime.get("wx_subscribe_fields"),
                )

        if runtime.get("enable_wx_shipping_upload") and order.get("transaction_id") and not order.get("shipping_uploaded"):
            res = await mini_client.upload_virtual_shipping_info(
                transaction_id=order["transaction_id"],
                buyer_openid=order["buyer_openid"],
                item_desc=order["product_title"],
            )
            now_dt = datetime.now(timezone.utc).replace(microsecond=0)
            if res.get("ok"):
                with db.session() as conn:
                    conn.execute(
                        "UPDATE orders SET shipping_uploaded = 1, next_shipping_at = NULL, updated_at = ? WHERE out_trade_no = ?",
                        (now_dt.isoformat(), order["out_trade_no"]),
                    )
            else:
                next_at = (now_dt + timedelta(seconds=RETRY_BACKOFF_SECONDS[0])).isoformat()
                with db.session() as conn:
                    conn.execute(
                        """
                        UPDATE orders
                        SET shipping_attempts = shipping_attempts + 1,
                            next_shipping_at = ?,
                            updated_at = ?
                        WHERE out_trade_no = ? AND shipping_uploaded = 0
                        """,
                        (next_at, now_dt.isoformat(), order["out_trade_no"]),
                    )

    async def _retry_pending_shipping_uploads() -> int:
        """F19 修复：带 next_shipping_at 退避轮转的发货补报队列，绝不被前 20 笔失败单饿死。"""
        runtime = db.get_runtime_config(cfg)
        if cfg.wx_channel != "mini" or not runtime.get("enable_wx_shipping_upload"):
            return 0
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now = now_dt.isoformat()
        with db.session() as conn:
            rows = conn.execute(
                """
                SELECT out_trade_no, transaction_id, buyer_openid, product_title, shipping_attempts
                FROM orders
                WHERE pay_status = 'PAID'
                  AND shipping_uploaded = 0
                  AND transaction_id != ''
                  AND (next_shipping_at IS NULL OR next_shipping_at <= ?)
                ORDER BY COALESCE(next_shipping_at, paid_at, created_at) ASC, id ASC
                LIMIT 20
                """,
                (now,),
            ).fetchall()

        done = 0
        for r in rows:
            res = await mini_client.upload_virtual_shipping_info(
                transaction_id=r["transaction_id"],
                buyer_openid=r["buyer_openid"],
                item_desc=r["product_title"],
            )
            cur_dt = datetime.now(timezone.utc).replace(microsecond=0)
            if res.get("ok"):
                with db.session() as conn:
                    conn.execute(
                        "UPDATE orders SET shipping_uploaded = 1, next_shipping_at = NULL, updated_at = ? WHERE out_trade_no = ?",
                        (cur_dt.isoformat(), r["out_trade_no"]),
                    )
                done += 1
            else:
                next_attempts = int(r["shipping_attempts"] or 0) + 1
                idx = min(max(next_attempts - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)
                next_at = (cur_dt + timedelta(seconds=RETRY_BACKOFF_SECONDS[idx])).isoformat()
                with db.session() as conn:
                    conn.execute(
                        """
                        UPDATE orders
                        SET shipping_attempts = ?, next_shipping_at = ?, updated_at = ?
                        WHERE out_trade_no = ? AND shipping_uploaded = 0
                        """,
                        (next_attempts, next_at, cur_dt.isoformat(), r["out_trade_no"]),
                    )
        return done

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: asyncio.Task[None] | None = None
        if enable_scheduler:
            runtime = db.get_runtime_config(cfg)
            task = asyncio.create_task(
                run_split_scheduler(
                    db,
                    pay_gateway,
                    cfg,
                    stop_event,
                    on_paid_recovered=_mark_order_paid,
                    on_post_paid_async=_post_paid_side_effects,
                    on_retry_shipping_async=_retry_pending_shipping_uploads,
                )
            )
            logger.info(
                "wx-dist-kit 启动完成 | MOCK_MODE=%s | 分账比例=%d%% | 自购分账=%s | 数据库=%s",
                cfg.mock_mode,
                runtime["commission_bps"] // 100,
                runtime["allow_self_purchase_split"],
                cfg.db_path,
            )
        try:
            yield
        finally:
            stop_event.set()
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(title="微信小程序空码分销 + 自动分账底座", version="2.2.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = db
    app.state.pay_gateway = pay_gateway
    app.state.mini_client = mini_client
    app.state.mark_order_paid = _mark_order_paid
    app.state.post_paid_side_effects = _post_paid_side_effects
    app.state.retry_pending_shipping_uploads = _retry_pending_shipping_uploads

    cors_origins = ["*"] if cfg.mock_mode and cfg.wx_channel == "mini" else [cfg.public_base_url]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Admin-Token"],
    )

    # ---------- 鉴权依赖 ----------

    def get_current_user(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        if cfg.wx_channel == "h5":
            return identity_from_cookie(request, cfg)
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="请先登录")
        token = authorization.split(" ", 1)[1].strip()
        try:
            return verify_token(token, cfg.app_secret, expected_role="user")
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    def get_optional_user(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any] | None:
        if cfg.wx_channel == "h5":
            try:
                return identity_from_cookie(request, cfg)
            except HTTPException:
                return None
        if not authorization or not authorization.lower().startswith("bearer "):
            return None
        token = authorization.split(" ", 1)[1].strip()
        try:
            return verify_token(token, cfg.app_secret, expected_role="user")
        except AuthError:
            return None

    def require_admin(x_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
        try:
            return verify_token(x_admin_token or "", cfg.app_secret, expected_role="admin")
        except AuthError as exc:
            raise HTTPException(status_code=401, detail="管理员未登录或会话已过期") from exc

    def _active_products() -> list[dict[str, Any]]:
        """F16 修复：自动过滤已过固定截止日的商品，不在顾客端展示售卖。"""
        with db.session() as conn:
            rows = conn.execute(
                "SELECT * FROM products WHERE is_active = 1 ORDER BY sort_order ASC, id ASC"
            ).fetchall()
        return [_serialize_product(r) for r in rows if not _is_product_expired(dict(r))]

    if cfg.wx_channel == "h5":
        install_h5(app, cfg)

    # ---------- 公共 & 健康检查 ----------

    @app.get("/health")
    def health() -> dict[str, Any]:
        runtime = db.get_runtime_config(cfg)
        return {
            "status": "ok",
            "mock_mode": cfg.mock_mode,
            "commission_rate": f"{runtime['commission_bps'] / 100:.2f}%",
            "public_base_url": cfg.public_base_url,
        }

    @app.get("/q/{code}", response_class=HTMLResponse)
    def qr_fallback_page(code: str) -> str:
        if cfg.wx_channel == "h5":
            from .h5 import entry_response
            return entry_response(cfg, "DIRECT_SCAN", code)
        safe_code = "".join(ch for ch in code if ch.isascii() and (ch.isalnum() or ch in "-_"))[:40]
        display_label = safe_code.split("_", 1)[0] if "_" in safe_code else safe_code
        return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>请使用微信扫一扫</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; background:#f7f8fa; display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:24px; box-sizing:border-box; }}
    .card {{ background:#fff; border-radius:16px; padding:32px 24px; max-width:360px; width:100%; text-align:center; box-shadow:0 8px 24px rgba(0,0,0,.06); }}
    h1 {{ font-size:20px; margin:0 0 12px; color:#111; }}
    p {{ font-size:14px; color:#666; line-height:1.6; margin:0 0 16px; }}
    .code {{ display:inline-block; background:#f0fdf4; color:#15803d; padding:6px 14px; border-radius:999px; font-weight:600; font-size:14px; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>请使用「微信」扫一扫</h1>
    <p>该专属二维码需在微信客户端内扫描，将自动为您打开小程序页面。</p>
    <div class="code">推广码编号：{display_label}</div>
  </div>
</body>
</html>"""

    # ---------- 小程序登录 ----------

    @app.post("/api/auth/login")
    async def wx_login(req: LoginReq) -> dict[str, Any]:
        if cfg.wx_channel != "mini":
            raise HTTPException(404, "网页请使用公众号授权")
        try:
            session = await code2session(req.code, cfg, mock_openid=req.mock_openid)
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        openid = session["openid"]
        token = issue_token({"role": "user", "openid": openid}, cfg.app_secret)

        with db.session() as conn:
            dist = conn.execute("SELECT * FROM distributors WHERE openid = ?", (openid,)).fetchone()
            active_codes = conn.execute(
                "SELECT code, label, status, expires_at, bound_at FROM promo_codes WHERE distributor_openid = ? AND status = 'BOUND' ORDER BY id DESC",
                (openid,),
            ).fetchall()

        has_active_code = dist is not None and len(active_codes) > 0
        return {
            "token": token,
            "openid": openid,
            "mock_mode": cfg.mock_mode,
            "is_distributor": has_active_code,
            "has_active_code": has_active_code,
            "has_distributor_profile": dist is not None,
            "distributor": dict(dist) if dist else None,
            "bound_codes": [dict(c) for c in active_codes],
        }

    # ---------- 顾客商品列表 & 空码查询 ----------

    @app.get("/api/products")
    def list_public_products() -> dict[str, Any]:
        runtime = db.get_runtime_config(cfg)
        products = _active_products()
        return {
            "products": products,
            "product": products[0] if products else None,
            "commission_rate_percent": runtime["commission_bps"] / 100,
            "split_delay_seconds": runtime["split_delay_seconds"],
            "mock_mode": cfg.mock_mode,
        }

    @app.get("/api/promo/{code}")
    def get_promo_code_info(
        code: str,
        user: dict[str, Any] | None = Depends(get_optional_user),
    ) -> dict[str, Any]:
        norm_code = code.strip().upper()
        runtime = db.get_runtime_config(cfg)
        with db.session() as conn:
            row = conn.execute(
                """
                SELECT pc.*, d.display_name AS distributor_name, d.receiver_added
                FROM promo_codes pc
                LEFT JOIN distributors d ON d.id = pc.distributor_id
                WHERE pc.code = ?
                """,
                (norm_code,),
            ).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="推广码不存在或链接无效")

        info = dict(row)
        # N03 修复：历史未绑定可枚举旧码被隔离后，对外部查询同样返回 404，杜绝匿名枚举探测
        if int(info.get("legacy_quarantined") or 0) == 1 and not info.get("distributor_openid"):
            raise HTTPException(status_code=404, detail="该历史旧空码已作废，请使用新生成的推广码")
        is_expired = _is_iso_expired(info.get("expires_at"))
        is_owner = bool(user and info["distributor_openid"] and user["openid"] == info["distributor_openid"])
        products = _active_products()

        return {
            "code": info["code"],
            "label": info.get("label") or info["code"],
            "status": info["status"],
            "is_expired": is_expired,
            "expires_at": info.get("expires_at"),
            "batch_name": info["batch_name"],
            "distributor_name": info["distributor_name"] or "",
            "bound_at": info["bound_at"],
            "is_owner": is_owner,
            "commission_rate_percent": runtime["commission_bps"] / 100,
            "split_delay_seconds": runtime["split_delay_seconds"],
            "products": products,
            "product": products[0] if products else None,
            "mock_mode": cfg.mock_mode,
        }

    # ---------- 摊主激活空码（F05 不可枚举凭证 + F12 全态查重 + F14 事务内复核到期 + F17 必须主动同意） ----------

    @app.post("/api/promo/{code}/bind")
    def bind_promo_code(
        code: str,
        req: BindCodeReq,
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if not req.agreed_terms:
            raise HTTPException(status_code=400, detail="请先阅读并勾选同意《分销合作与收款授权说明》")

        norm_code = code.strip().upper()
        if cfg.wx_channel == "h5" and (user.get("entry"), user.get("promo")) != ("DIRECT_SCAN", norm_code):
            raise HTTPException(409, "请重新扫描待绑定的推广码")
        openid = user["openid"]
        now = utc_now_iso()
        runtime = db.get_runtime_config(cfg)

        with db.session() as conn:
            promo = conn.execute("SELECT * FROM promo_codes WHERE code = ?", (norm_code,)).fetchone()
            if not promo:
                raise HTTPException(status_code=404, detail="推广码不存在或链接无效")
            if int(promo["legacy_quarantined"] or 0) == 1:
                raise HTTPException(status_code=400, detail="该历史推广码已永久隔离停用，请使用新生成的推广码")
            if promo["status"] == "DISABLED":
                raise HTTPException(status_code=400, detail="该推广码已停用，请联系老板")
            if _is_iso_expired(promo["expires_at"]):
                raise HTTPException(status_code=400, detail="该推广码已过有效期，无法绑定")
            if promo["status"] == "BOUND":
                if promo["distributor_openid"] == openid:
                    return {
                        "ok": True,
                        "already_bound": True,
                        "code": norm_code,
                        "label": promo["label"] or norm_code,
                        "commission_rate_percent": runtime["commission_bps"] / 100,
                        "message": "该码已绑定在您的账号下",
                    }
                raise HTTPException(status_code=409, detail="该推广码已被其他摊主绑定")

            # F12 修复：同时按 distributor_openid 和 distributor_id 查全态占用
            already_owned = conn.execute(
                """
                SELECT code, label, status FROM promo_codes
                WHERE distributor_openid = ?
                   OR distributor_id = (SELECT id FROM distributors WHERE openid = ?)
                LIMIT 1
                """,
                (openid, openid),
            ).fetchone()
            if already_owned:
                raise HTTPException(
                    status_code=409,
                    detail=f"您已关联专属推广码 {already_owned['label'] or already_owned['code']}，每个微信号仅支持绑定 1 个推广码",
                )

        # 调用微信支付「添加分账接收方」建立分账关系
        try:
            pay_gateway.add_profitsharing_receiver(
                openid=openid,
                real_name=req.real_name or None,
            )
        except WeChatPayError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        # 原子提交阶段：F14 复核推广码状态与未过期 + F12 复核 1 摊主 1 码
        try:
            with db.session(immediate=True) as conn:
                fresh_promo = conn.execute("SELECT * FROM promo_codes WHERE code = ?", (norm_code,)).fetchone()
                if not fresh_promo:
                    raise HTTPException(status_code=404, detail="推广码不存在")
                if int(fresh_promo["legacy_quarantined"] or 0) == 1:
                    raise HTTPException(status_code=400, detail="该历史推广码已永久隔离停用，无法绑定")
                if fresh_promo["status"] == "DISABLED":
                    raise HTTPException(status_code=400, detail="该推广码已停用，无法绑定")
                if _is_iso_expired(fresh_promo["expires_at"]):
                    raise HTTPException(status_code=400, detail="该推广码已过有效期，无法绑定")
                if fresh_promo["status"] == "BOUND":
                    if fresh_promo["distributor_openid"] == openid:
                        return {
                            "ok": True,
                            "already_bound": True,
                            "code": norm_code,
                            "label": fresh_promo["label"] or norm_code,
                            "commission_rate_percent": runtime["commission_bps"] / 100,
                            "message": "该码已绑定在您的账号下",
                        }
                    raise HTTPException(status_code=409, detail="该推广码刚刚已被他人绑定")

                dup_check = conn.execute(
                    """
                    SELECT code, label, status FROM promo_codes
                    WHERE distributor_openid = ?
                       OR distributor_id = (SELECT id FROM distributors WHERE openid = ?)
                    LIMIT 1
                    """,
                    (openid, openid),
                ).fetchone()
                if dup_check:
                    raise HTTPException(
                        status_code=409,
                        detail=f"您已关联专属推广码 {dup_check['label'] or dup_check['code']}，每个微信号仅支持绑定 1 个推广码",
                    )

                disp = req.display_name.strip()
                phone = req.phone.strip()
                rname = req.real_name.strip()
                conn.execute(
                    """
                    INSERT INTO distributors (openid, display_name, phone, real_name, receiver_added, receiver_add_error, notify_enabled, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 1, '', 0, ?, ?)
                    ON CONFLICT(openid) DO UPDATE SET
                        display_name = CASE WHEN ? != '' THEN ? ELSE distributors.display_name END,
                        phone = CASE WHEN ? != '' THEN ? ELSE distributors.phone END,
                        real_name = CASE WHEN ? != '' THEN ? ELSE distributors.real_name END,
                        receiver_added = 1,
                        receiver_add_error = '',
                        updated_at = excluded.updated_at
                    """,
                    (
                        openid,
                        disp or f"摊主_{openid[-6:]}",
                        phone,
                        rname,
                        now,
                        now,
                        disp,
                        disp,
                        phone,
                        phone,
                        rname,
                        rname,
                    ),
                )
                dist_row = conn.execute("SELECT id FROM distributors WHERE openid = ?", (openid,)).fetchone()
                dist_id = dist_row["id"]

                updated = conn.execute(
                    """
                    UPDATE promo_codes
                    SET status = 'BOUND',
                        distributor_id = ?,
                        distributor_openid = ?,
                        bound_at = ?
                    WHERE code = ? AND status = 'UNBOUND'
                    """,
                    (dist_id, openid, now, norm_code),
                )
                if updated.rowcount == 0:
                    raise HTTPException(status_code=409, detail="该推广码刚刚已被他人绑定")
                label_out = fresh_promo["label"] or norm_code
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="该微信号或推广码已存在绑定记录，请勿重复绑定") from exc

        return {
            "ok": True,
            "code": norm_code,
            "label": label_out,
            "distributor_openid": openid,
            "receiver_added": True,
            "commission_rate_percent": runtime["commission_bps"] / 100,
            "message": "绑定成功！他人扫描此二维码付款后将自动为您分账到微信零钱",
        }

    # ---------- 摊主专属工作台（F24 通知偏好持久化 + F35 明细分页） ----------

    @app.post("/api/distributor/notify-preference")
    def update_distributor_notify_pref(
        req: NotifyPreferenceReq,
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        with db.session() as conn:
            row = conn.execute("SELECT id FROM distributors WHERE openid = ?", (user["openid"],)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="请先绑定专属推广码后再设置通知偏好")
            conn.execute(
                "UPDATE distributors SET notify_enabled = ?, updated_at = ? WHERE openid = ?",
                (1 if req.enabled else 0, utc_now_iso(), user["openid"]),
            )
        return {"ok": True, "notify_enabled": req.enabled}

    @app.get("/api/distributor/dashboard")
    def distributor_dashboard(
        range_filter: str = Query(default="ALL", pattern="^(ALL|TODAY|YESTERDAY)$"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        openid = user["openid"]
        runtime = db.get_runtime_config(cfg)
        today_start, today_end = _beijing_day_utc_range(0)
        yest_start, yest_end = _beijing_day_utc_range(1)

        with db.session() as conn:
            dist = conn.execute("SELECT * FROM distributors WHERE openid = ?", (openid,)).fetchone()
            code_row = conn.execute(
                "SELECT code, label, status, batch_name, expires_at, bound_at FROM promo_codes WHERE distributor_openid = ? ORDER BY id DESC LIMIT 1",
                (openid,),
            ).fetchone()

            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_orders,
                    COALESCE(SUM(CASE WHEN paid_at >= ? AND paid_at < ? THEN 1 ELSE 0 END), 0) AS today_orders,
                    COALESCE(SUM(CASE WHEN paid_at >= ? AND paid_at < ? THEN 1 ELSE 0 END), 0) AS yesterday_orders,
                    COALESCE(SUM(amount_fen), 0) AS total_gmv_fen,
                    COALESCE(SUM(CASE WHEN paid_at >= ? AND paid_at < ? THEN commission_fen ELSE 0 END), 0) AS today_commission_fen,
                    COALESCE(SUM(CASE WHEN split_status = 'SUCCESS' THEN commission_fen ELSE 0 END), 0) AS settled_commission_fen,
                    COALESCE(SUM(CASE WHEN split_status IN ('PENDING', 'PROCESSING') THEN commission_fen ELSE 0 END), 0) AS pending_commission_fen
                FROM orders
                WHERE distributor_openid = ? AND pay_status = 'PAID'
                """,
                (today_start, today_end, yest_start, yest_end, today_start, today_end, openid),
            ).fetchone()

            where_clause = "distributor_openid = ? AND pay_status = 'PAID'"
            params: list[Any] = [openid]
            if range_filter == "TODAY":
                where_clause += " AND paid_at >= ? AND paid_at < ?"
                params.extend([today_start, today_end])
            elif range_filter == "YESTERDAY":
                where_clause += " AND paid_at >= ? AND paid_at < ?"
                params.extend([yest_start, yest_end])

            orders_total = int(
                conn.execute(f"SELECT COUNT(*) AS cnt FROM orders WHERE {where_clause}", tuple(params)).fetchone()["cnt"]
            )
            orders = conn.execute(
                f"""
                SELECT out_trade_no, promo_code, product_title, amount_fen, commission_fen,
                       pay_status, split_status, split_fail_reason, paid_at, split_finished_at, created_at
                FROM orders
                WHERE {where_clause}
                ORDER BY id DESC
                LIMIT ? OFFSET ?
                """,
                tuple(params + [limit, offset]),
            ).fetchall()

        my_code = dict(code_row) if code_row else None
        if my_code:
            my_code["label"] = my_code.get("label") or my_code["code"]
            my_code["qr_url"] = cfg.qr_url_for_code(my_code["code"])
            my_code["is_expired"] = _is_iso_expired(my_code.get("expires_at"))
            my_code["can_promote"] = my_code["status"] == "BOUND" and not my_code["is_expired"]

        order_items = []
        for o in orders:
            d = dict(o)
            d["paid_at_cn"] = _format_beijing_time(d.get("paid_at") or d.get("created_at"))
            order_items.append(d)

        dist_dict = dict(dist) if dist else None
        return {
            "distributor": dist_dict,
            "notify_enabled": bool(dist_dict and int(dist_dict.get("notify_enabled") or 0) == 1),
            "my_code": my_code,
            "codes": [my_code] if my_code else [],
            "commission_rate_percent": runtime["commission_bps"] / 100,
            "split_delay_seconds": runtime["split_delay_seconds"],
            "subscribe_template_id": runtime["wx_subscribe_template_id"],
            "support": {
                "wechat": runtime["support_wechat"],
                "phone": runtime["support_phone"],
            },
            "summary": {
                "total_orders": int(agg["total_orders"]) if agg else 0,
                "today_orders": int(agg["today_orders"]) if agg else 0,
                "yesterday_orders": int(agg["yesterday_orders"]) if agg else 0,
                "today_commission_fen": int(agg["today_commission_fen"]) if agg else 0,
                "total_gmv_fen": int(agg["total_gmv_fen"]) if agg else 0,
                "settled_commission_fen": int(agg["settled_commission_fen"]) if agg else 0,
                "pending_commission_fen": int(agg["pending_commission_fen"]) if agg else 0,
            },
            "orders_total": orders_total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + len(order_items)) < orders_total,
            "orders": order_items,
        }

    @app.get("/api/distributor/my-qr.png")
    def distributor_my_qr_png(user: dict[str, Any] = Depends(get_current_user)) -> Response:
        with db.session() as conn:
            row = conn.execute(
                "SELECT code, label, status, expires_at FROM promo_codes WHERE distributor_openid = ? AND status = 'BOUND' ORDER BY id DESC LIMIT 1",
                (user["openid"],),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="您尚未绑定有效推广码或推广码已停用")
        if _is_iso_expired(row["expires_at"]):
            raise HTTPException(status_code=400, detail="您的推广码已过有效期，无法继续使用")
        png = render_qr_png(url=cfg.qr_url_for_code(row["code"]), label=row["label"] or row["code"])
        return Response(content=png, media_type="image/png")

    # ---------- 买家下单 + 我的订单分页 + 防掉单主动查单 ----------

    @app.get("/api/h5/checkouts/{intent}")
    def find_checkout(intent: str, user: dict[str, Any] = Depends(get_current_user)):
        if cfg.wx_channel != "h5" or not re.fullmatch(r"[0-9a-f]{32}", intent):
            raise HTTPException(404, "结账编号不存在")
        with db.session() as conn:
            row = conn.execute("SELECT out_trade_no FROM orders WHERE buyer_openid=? AND checkout_intent=?",
                               (user["openid"], intent)).fetchone()
        return JSONResponse({"out_trade_no": row["out_trade_no"] if row else None},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/orders")
    def create_order(
        req: CreateOrderReq,
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if not req.agreed_no_refund:
            raise HTTPException(status_code=400, detail="请先确认已知晓购买与不可退款说明")

        buyer_openid = user["openid"]
        claimed = req.promo_code.strip().upper()
        if cfg.wx_channel == "h5":
            if req.entry_page != user["page"]:
                raise HTTPException(409, "入口已变化，请刷新本页后再购买")
            source = user["entry"]
            if source == "RENEWAL":
                raise HTTPException(409, "续费功能尚未开放，本次不会扣款")
            norm_code = user["promo"] if source == "DIRECT_SCAN" else ""
            if claimed and claimed != norm_code:
                raise HTTPException(409, "本次入口与推广码不一致，请重新扫码")
        else:
            norm_code = claimed
            source = "DIRECT_SCAN" if norm_code else "ORGANIC"
        intent = req.checkout_intent if cfg.wx_channel == "h5" else None
        fingerprint = json.dumps([source, norm_code, req.product_id, req.quantity])
        if intent is not None and not re.fullmatch(r"[0-9a-f]{32}", intent):
            raise HTTPException(422, "网页结账编号无效，请刷新页面")

        def resume(conn):
            if intent is None:
                return None
            row = conn.execute("SELECT * FROM orders WHERE buyer_openid=? AND checkout_intent=?",
                               (buyer_openid, intent)).fetchone()
            if not row:
                latest = conn.execute("SELECT out_trade_no, pay_status FROM orders WHERE buyer_openid=? "
                                      "AND payment_channel='h5' AND pay_status='UNPAID' ORDER BY id DESC LIMIT 1",
                                      (buyer_openid,)).fetchone()
                if latest:
                    return {"out_trade_no": latest["out_trade_no"], "pay_status": latest["pay_status"],
                            "pending_other": True}
                return None
            if row["checkout_input"] != fingerprint:
                raise HTTPException(409, "已有结账使用该编号，请回到原入口确认订单状态")
            result = {"out_trade_no": row["out_trade_no"], "pay_status": row["pay_status"]}
            if (row["pay_status"] == "UNPAID" and row["checkout_payment"]
                    and not _is_iso_expired(row["order_expires_at"])):
                result.update(json.loads(row["checkout_payment"]))
            return result

        with db.session() as conn:
            existing = resume(conn)
        if existing is not None:
            return existing

        runtime = db.get_runtime_config(cfg)
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now = now_dt.isoformat()

        with db.session() as conn:
            if req.product_id is not None:
                prod_row = conn.execute(
                    "SELECT * FROM products WHERE id = ? AND is_active = 1",
                    (req.product_id,),
                ).fetchone()
            else:
                all_active = conn.execute(
                    "SELECT * FROM products WHERE is_active = 1 ORDER BY sort_order ASC, id ASC"
                ).fetchall()
                prod_row = next((r for r in all_active if not _is_product_expired(dict(r))), None)

        if not prod_row:
            raise HTTPException(status_code=400, detail="所选商品档位已下架或不存在")

        product = dict(prod_row)
        # F16 修复：禁止购买已过固定截止日期的商品
        if _is_product_expired(product):
            raise HTTPException(status_code=400, detail="该商品活动已过截止日期，无法下单")

        amount_fen = int(product["price_fen"]) * req.quantity

        effective_promo_code = ""
        distributor_openid = ""
        profit_sharing_enabled = 0
        commission_bps = 0
        commission_fen = 0
        self_purchase_blocked = False

        if norm_code:
            with db.session() as conn:
                promo = conn.execute(
                    """
                    SELECT pc.code, pc.status, pc.expires_at, pc.distributor_openid, d.receiver_added
                    FROM promo_codes pc
                    LEFT JOIN distributors d ON d.id = pc.distributor_id
                    WHERE pc.code = ?
                    """,
                    (norm_code,),
                ).fetchone()
            if (
                promo
                and promo["status"] == "BOUND"
                and not _is_iso_expired(promo["expires_at"])
                and promo["distributor_openid"]
                and promo["receiver_added"]
            ):
                if not runtime["allow_self_purchase_split"] and buyer_openid == promo["distributor_openid"]:
                    self_purchase_blocked = True
                else:
                    effective_promo_code = promo["code"]
                    distributor_openid = promo["distributor_openid"]
                    commission_bps = int(runtime["commission_bps"])
                    commission_fen = compute_commission_fen(amount_fen, commission_bps)
                    if commission_fen >= 1:
                        profit_sharing_enabled = 1

        if norm_code and not effective_promo_code and not self_purchase_blocked:
            raise HTTPException(409, "推广码已失效或摊主收款尚未就绪；本次不会扣款，请联系摊主或更换二维码")
        if self_purchase_blocked:
            source = "SELF_PURCHASE"

        expire_dt = now_dt + timedelta(minutes=int(runtime["order_expire_minutes"]))
        order_expires_at = expire_dt.isoformat()
        wx_time_expire = expire_dt.astimezone(CN_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")

        out_trade_no = f"ORD{now_dt.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

        with db.session(immediate=True) as conn:
            existing = resume(conn)
            if existing is not None:
                return existing
            conn.execute(
                """
                INSERT INTO orders (
                    out_trade_no, buyer_openid, promo_code, distributor_openid,
                    source_type, payment_channel, payment_appid, package_quantity, unit_price_fen, checkout_intent, checkout_input,
                    product_id, product_title, amount_fen, commission_bps, commission_fen,
                    profit_sharing_enabled, pay_status, split_status,
                    entitlement_validity_type, entitlement_validity_days, entitlement_validity_until,
                    order_expires_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNPAID', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    out_trade_no,
                    buyer_openid,
                    effective_promo_code,
                    distributor_openid,
                    source, cfg.wx_channel, cfg.wx_appid, 1, int(product["price_fen"]), intent, fingerprint if intent else None,
                    product["id"],
                    product["title"],
                    amount_fen,
                    commission_bps,
                    commission_fen,
                    profit_sharing_enabled,
                    "PENDING" if profit_sharing_enabled else "NONE",
                    product["validity_type"],
                    int(product["validity_days"]),
                    product["validity_until"],
                    order_expires_at,
                    now,
                    now,
                ),
            )

        try:
            payment = pay_gateway.create_miniprogram_payment(
                out_trade_no=out_trade_no,
                description=product["title"][:120],
                amount_fen=amount_fen,
                payer_openid=buyer_openid,
                profit_sharing=bool(profit_sharing_enabled),
                time_expire=wx_time_expire,
            )
        except Exception as exc:
            # F01 修复：
            # 1) 明确的非重试 4xx 业务拒绝 -> 仅当 pay_status = 'UNPAID' 时关单（绝不覆盖 PAID/REFUNDED）；
            # 2) 网络异常 / 5xx / 未知异常（结果不确定，微信可能已受理甚至已收款）-> 保留 UNPAID 并置立即可补查，绝不丢单！
            is_definite_reject = (
                isinstance(exc, WeChatPayError)
                and not exc.retryable
                and 400 <= exc.status_code < 500
            )
            now_fail = utc_now_iso()
            with db.session(immediate=True) as conn:
                if is_definite_reject:
                    conn.execute(
                        """
                        UPDATE orders
                        SET pay_status = 'CLOSED', split_status = 'NONE', updated_at = ?
                        WHERE out_trade_no = ? AND pay_status = 'UNPAID'
                        """,
                        (now_fail, out_trade_no),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE orders
                        SET order_expires_at = ?, next_sync_at = ?, updated_at = ?
                        WHERE out_trade_no = ? AND pay_status = 'UNPAID'
                        """,
                        (now_fail, now_fail, now_fail, out_trade_no),
                    )
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if intent:
            with db.session(immediate=True) as conn:
                conn.execute("UPDATE orders SET checkout_payment=? WHERE out_trade_no=? AND pay_status='UNPAID'",
                             (json.dumps(payment), out_trade_no))

        return {
            "out_trade_no": out_trade_no,
            "product_id": product["id"],
            "product_title": product["title"],
            "amount_fen": amount_fen,
            "promo_code": effective_promo_code,
            "profit_sharing_enabled": bool(profit_sharing_enabled),
            "self_purchase_blocked": self_purchase_blocked,
            "commission_fen": commission_fen,
            "order_expires_at": order_expires_at,
            **payment,
        }

    @app.get("/api/orders/mine")
    def list_my_orders(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        """F23 修复：支持分页与 total/has_more，买家超过 100 笔的历史永久权益永不丢失。"""
        with db.session() as conn:
            total = int(
                conn.execute(
                    "SELECT COUNT(*) AS cnt FROM orders WHERE buyer_openid = ?",
                    (user["openid"],),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                """
                SELECT out_trade_no, product_id, product_title, amount_fen, pay_status,
                       entitlement_validity_type, entitlement_expires_at, paid_at, created_at
                FROM orders
                WHERE buyer_openid = ?
                ORDER BY id DESC
                LIMIT ? OFFSET ?
                """,
                (user["openid"], limit, offset),
            ).fetchall()

        items = []
        for r in rows:
            o = dict(r)
            ent_exp = o.get("entitlement_expires_at")
            if o["pay_status"] != "PAID":
                ent_status = "INACTIVE"
                ent_text = "未生效"
            elif o["entitlement_validity_type"] == "PERMANENT" or not ent_exp:
                ent_status = "ACTIVE"
                ent_text = "永久有效"
            elif _is_iso_expired(ent_exp):
                ent_status = "EXPIRED"
                ent_text = "已过期"
            else:
                cn_exp = _format_beijing_time(ent_exp)[:16]
                ent_status = "ACTIVE"
                ent_text = f"有效期至 {cn_exp}"
            o["entitlement_status"] = ent_status
            o["entitlement_text"] = ent_text
            o["display_time_cn"] = _format_beijing_time(o.get("paid_at") or o.get("created_at"))
            items.append(o)
        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + len(items)) < total,
            "items": items,
        }

    @app.get("/api/orders/{out_trade_no}")
    async def get_order_status(
        out_trade_no: str,
        sync: bool = Query(default=True, description="若仍未支付且非MOCK，是否主动向微信查单防掉单"),
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        with db.session() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE out_trade_no = ? AND buyer_openid = ?",
                (out_trade_no, user["openid"]),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="订单不存在")
        order = dict(row)

        # F09 修复：主动查单补单复用统一的严格 verify_wx_paid_payload 校验 + 真实付款时间
        if order["pay_status"] == "UNPAID" and sync and not cfg.mock_mode:
            try:
                qres = await asyncio.to_thread(pay_gateway.query_order, out_trade_no=out_trade_no)
                if qres.http_status == 200 and str((qres.data or {}).get("trade_state", "")).upper() == "SUCCESS":
                    ok, reason, tx_id, paid_at_iso = verify_wx_paid_payload(order, qres.data or {}, cfg)
                    if ok:
                        updated_order, newly_paid = _mark_order_paid(out_trade_no, tx_id, paid_at_iso)
                        if updated_order:
                            order = updated_order
                            if newly_paid:
                                await _post_paid_side_effects(updated_order)
                    else:
                        logger.warning("主动查单业务校验未通过 %s: %s", out_trade_no, reason)
            except Exception as exc:
                logger.warning("主动查单补单异常 %s: %s", out_trade_no, exc)

        return {
            "out_trade_no": order["out_trade_no"],
            "product_title": order["product_title"],
            "amount_fen": order["amount_fen"],
            "pay_status": order["pay_status"],
            "split_status": order["split_status"],
            "commission_fen": order["commission_fen"],
            "promo_code": order["promo_code"],
            "entitlement_expires_at": order["entitlement_expires_at"],
            "paid_at": order["paid_at"],
            "paid_at_cn": _format_beijing_time(order.get("paid_at") or order.get("created_at")),
        }

    # ---------- 微信支付异步回调（F04 非阻塞线程池 + F10/F11/F15 全量防线） ----------

    @app.post("/api/pay/notify")
    async def wxpay_notify(request: Request, background_tasks: BackgroundTasks) -> JSONResponse:
        raw_body = await request.body()
        headers = dict(request.headers)
        try:
            # F04 修复：在工作线程执行同步验签/解密，绝不阻塞 FastAPI 主事件循环
            event = await asyncio.to_thread(
                pay_gateway.verify_and_decrypt_notify, headers=headers, raw_body=raw_body
            )
        except Exception as exc:
            logger.warning("微信支付回调验签失败: %s", exc)
            return JSONResponse(status_code=401, content={"code": "FAIL", "message": "验签失败"})

        event_type = event.get("event_type", "")
        if event_type != "TRANSACTION.SUCCESS":
            logger.info("忽略非支付成功回调事件: event_type=%s", event_type)
            return JSONResponse(status_code=200, content={"code": "SUCCESS", "message": "忽略非支付事件"})

        resource = event.get("resource") or {}
        if str(resource.get("trade_state") or "").upper() != "SUCCESS":
            return JSONResponse(status_code=200, content={"code": "SUCCESS", "message": "非成功支付状态"})

        out_trade_no = str(resource.get("out_trade_no") or "").strip()
        if not out_trade_no:
            return JSONResponse(status_code=400, content={"code": "FAIL", "message": "缺少商户订单号"})

        with db.session() as conn:
            row = conn.execute("SELECT * FROM orders WHERE out_trade_no = ?", (out_trade_no,)).fetchone()
        if not row:
            logger.warning("收到未知订单回调: out_trade_no=%s", out_trade_no)
            return JSONResponse(status_code=200, content={"code": "SUCCESS", "message": "订单不存在"})

        # F10 修复：复用统一严格核验（整型金额、CNY 币种、appid/mchid、payer.openid、真实 success_time）
        ok, reason, tx_id, paid_at_iso = verify_wx_paid_payload(dict(row), resource, cfg)
        if not ok:
            logger.error("回调业务校验失败! out_trade_no=%s reason=%s", out_trade_no, reason)
            return JSONResponse(status_code=400, content={"code": "FAIL", "message": reason})

        order, newly_paid = _mark_order_paid(out_trade_no, tx_id, paid_at_iso)
        if order is None:
            return JSONResponse(status_code=400, content={"code": "FAIL", "message": "微信交易单号冲突或订单异常"})

        if newly_paid:
            logger.info(
                "订单支付成功 | out_trade_no=%s | wx_tx=%s | amount=%d分 | split=%s(%d分)",
                out_trade_no,
                tx_id,
                order["amount_fen"],
                bool(order["profit_sharing_enabled"]),
                order["commission_fen"],
            )
            background_tasks.add_task(_post_paid_side_effects, order)

        return JSONResponse(status_code=200, content={"code": "SUCCESS", "message": "成功"})

    # ---------- MOCK 联调专用接口 ----------

    @app.post("/api/mock/pay-success/{out_trade_no}")
    async def mock_pay_success(
        out_trade_no: str,
        trigger_split_now: bool = Query(default=True),
    ) -> dict[str, Any]:
        if not cfg.mock_mode:
            raise HTTPException(status_code=403, detail="仅 MOCK_MODE=true 允许调用模拟支付接口")
        fake_tx = f"420000MOCK{secrets.token_hex(6).upper()}"
        order, newly_paid = _mark_order_paid(out_trade_no, fake_tx, utc_now_iso())
        if not order:
            raise HTTPException(status_code=404, detail="订单不存在")
        if newly_paid:
            await _post_paid_side_effects(order)

        split_result = None
        if trigger_split_now and order["profit_sharing_enabled"]:
            split_result = process_order_split(db, pay_gateway, out_trade_no)

        return {
            "ok": True,
            "out_trade_no": out_trade_no,
            "transaction_id": fake_tx,
            "split_result": split_result,
        }

    # ---------- 老板 Web 总后台 ----------

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page() -> str:
        return ADMIN_HTML_PATH.read_text(encoding="utf-8")

    def _admin_meta() -> dict[str, Any]:
        runtime = db.get_runtime_config(cfg)
        return {
            "mock_mode": cfg.mock_mode,
            "public_base_url": cfg.public_base_url,
            "commission_rate_percent": runtime["commission_bps"] / 100,
            "runtime": runtime,
        }

    @app.post("/api/admin/login")
    def admin_login(req: AdminLoginReq, request: Request) -> dict[str, Any]:
        # F22 修复：按 IP 滑窗防爆破限流 + UTF-8 bytes 恒时比较支持中文密码（零 500）
        client_ip = (request.client.host if request.client else "unknown") or "unknown"
        retry_after = login_limiter.check_blocked(client_ip)
        if retry_after > 0:
            raise HTTPException(
                status_code=429,
                detail=f"密码错误次数过多，请 {retry_after} 秒后再试",
                headers={"Retry-After": str(retry_after)},
            )

        ok = hmac.compare_digest(req.password.encode("utf-8"), cfg.admin_password.encode("utf-8"))
        if not ok:
            login_limiter.record_failure(client_ip)
            raise HTTPException(status_code=401, detail="管理员密码错误")

        login_limiter.clear(client_ip)
        token = issue_token({"role": "admin"}, cfg.app_secret, ttl_seconds=86400 * 3)
        return {"token": token, **_admin_meta()}

    @app.get("/api/admin/me")
    def admin_me(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {"ok": True, **_admin_meta()}

    # 1) 经营总览大盘 + 摊主业绩排行 + F23 流式全量 CSV 导出
    def _days_filter_sql(days: int, col: str = "paid_at") -> tuple[str, list[Any]]:
        if days == 1:
            start_utc, end_utc = _beijing_day_utc_range(0)
            return f" AND {col} >= ? AND {col} < ?", [start_utc, end_utc]
        if days > 1:
            start_utc, _ = _beijing_day_utc_range(days - 1)
            return f" AND {col} >= ?", [start_utc]
        return "", []

    @app.get("/api/admin/overview")
    def admin_overview(
        days: int = Query(default=0, ge=0, le=365, description="0=累计，1=今日，7=近7天，30=近30天"),
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        extra_sql, params = _days_filter_sql(days, col="paid_at")
        where_sql = f"pay_status = 'PAID'{extra_sql}"

        with db.session() as conn:
            agg = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS paid_orders,
                    COALESCE(SUM(amount_fen), 0) AS gross_fen,
                    COALESCE(SUM(CASE WHEN split_status = 'SUCCESS' THEN commission_fen ELSE 0 END), 0) AS split_settled_fen,
                    COALESCE(SUM(CASE WHEN split_status IN ('PENDING', 'PROCESSING') THEN commission_fen ELSE 0 END), 0) AS split_pending_fen,
                    COALESCE(SUM(CASE WHEN split_status IN ('FAILED', 'FAILED_CLOSED') THEN commission_fen ELSE 0 END), 0) AS split_failed_fen,
                    COALESCE(SUM(CASE WHEN split_status IN ('FAILED', 'FAILED_CLOSED') THEN 1 ELSE 0 END), 0) AS split_failed_orders
                FROM orders
                WHERE {where_sql}
                """,
                tuple(params),
            ).fetchone()

            code_stats = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_codes,
                    COALESCE(SUM(CASE WHEN status = 'BOUND' THEN 1 ELSE 0 END), 0) AS bound_codes,
                    COALESCE(SUM(CASE WHEN status = 'UNBOUND' THEN 1 ELSE 0 END), 0) AS unbound_codes
                FROM promo_codes
                """
            ).fetchone()

            extra_o, params_o = _days_filter_sql(days, col="o.paid_at")
            ranking = conn.execute(
                f"""
                SELECT
                    o.distributor_openid,
                    COALESCE(d.display_name, o.distributor_openid) AS display_name,
                    COALESCE(d.phone, '') AS phone,
                    MAX(COALESCE(pc.label, o.promo_code)) AS promo_code,
                    COUNT(*) AS order_count,
                    COALESCE(SUM(o.amount_fen), 0) AS gmv_fen,
                    COALESCE(SUM(CASE WHEN o.split_status = 'SUCCESS' THEN o.commission_fen ELSE 0 END), 0) AS settled_commission_fen
                FROM orders o
                LEFT JOIN distributors d ON d.openid = o.distributor_openid
                LEFT JOIN promo_codes pc ON pc.code = o.promo_code
                WHERE o.pay_status = 'PAID'{extra_o} AND o.distributor_openid != ''
                GROUP BY o.distributor_openid
                ORDER BY gmv_fen DESC
                LIMIT 50
                """,
                tuple(params_o),
            ).fetchall()

        gross_fen = int(agg["gross_fen"]) if agg else 0
        split_settled_fen = int(agg["split_settled_fen"]) if agg else 0
        split_pending_fen = int(agg["split_pending_fen"]) if agg else 0
        split_failed_fen = int(agg["split_failed_fen"]) if agg else 0
        est_wx_fee_fen = (gross_fen * 6 + 500) // 1000
        est_net_fen = max(0, gross_fen - split_settled_fen - split_pending_fen - split_failed_fen - est_wx_fee_fen)

        return {
            "days": days,
            "summary": {
                "paid_orders": int(agg["paid_orders"]) if agg else 0,
                "gross_fen": gross_fen,
                "split_settled_fen": split_settled_fen,
                "split_pending_fen": split_pending_fen,
                "split_failed_fen": split_failed_fen,
                "split_failed_orders": int(agg["split_failed_orders"]) if agg else 0,
                "est_wx_fee_fen": est_wx_fee_fen,
                "est_net_fen": est_net_fen,
                "total_codes": int(code_stats["total_codes"]) if code_stats else 0,
                "bound_codes": int(code_stats["bound_codes"]) if code_stats else 0,
                "unbound_codes": int(code_stats["unbound_codes"]) if code_stats else 0,
            },
            "ranking": [dict(r) for r in ranking],
        }

    @app.get("/api/admin/orders/export-csv")
    def admin_export_orders_csv(
        days: int = Query(default=0, ge=0, le=365, description="0=全部，1=今日，7=近7天，30=近30天"),
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> StreamingResponse:
        """F23 修复：按主键游标分批流式全量导出，绝不 5000 截断。"""
        extra_sql, base_params = _days_filter_sql(days, col="COALESCE(o.paid_at, o.created_at)")

        def _csv_stream() -> Iterator[bytes]:
            header_buf = io.StringIO()
            csv.writer(header_buf).writerow([
                "商户订单号", "微信订单号", "商品档位", "推广码", "摊主",
                "实付(元)", "分账佣金(元)", "支付状态", "分账状态", "失败说明",
                "支付时间(北京)", "分账完成时间(北京)", "下单时间(北京)",
            ])
            yield header_buf.getvalue().encode("utf-8-sig")

            last_id: int | None = None
            batch_size = 500
            while True:
                if last_id is None:
                    id_sql = ""
                    params = list(base_params) + [batch_size]
                else:
                    id_sql = " AND o.id < ?"
                    params = list(base_params) + [last_id, batch_size]

                with db.session() as conn:
                    rows = conn.execute(
                        f"""
                        SELECT o.id, o.out_trade_no, o.transaction_id, o.product_title, o.promo_code,
                               COALESCE(d.display_name, '') AS distributor_name,
                               o.amount_fen, o.commission_fen, o.pay_status, o.split_status,
                               o.split_fail_reason, o.paid_at, o.split_finished_at, o.created_at
                        FROM orders o
                        LEFT JOIN distributors d ON d.openid = o.distributor_openid
                        WHERE 1=1{extra_sql}{id_sql}
                        ORDER BY o.id DESC
                        LIMIT ?
                        """,
                        tuple(params),
                    ).fetchall()

                if not rows:
                    break
                buf = io.StringIO()
                writer = csv.writer(buf)
                for r in rows:
                    writer.writerow([
                        _csv_safe_cell(r["out_trade_no"]),
                        _csv_safe_cell(r["transaction_id"]),
                        _csv_safe_cell(r["product_title"]),
                        _csv_safe_cell(r["promo_code"]),
                        _csv_safe_cell(r["distributor_name"]),
                        f"{r['amount_fen'] / 100:.2f}",
                        f"{r['commission_fen'] / 100:.2f}",
                        r["pay_status"],
                        r["split_status"],
                        _csv_safe_cell(translate_wx_split_error(r["split_fail_reason"] or "")),
                        _format_beijing_time(r["paid_at"]),
                        _format_beijing_time(r["split_finished_at"]),
                        _format_beijing_time(r["created_at"]),
                    ])
                yield buf.getvalue().encode("utf-8")
                last_id = int(rows[-1]["id"])
                if len(rows) < batch_size:
                    break

        filename = f"orders_reconcile_{days}d_{datetime.now(CN_TZ).strftime('%Y%m%d_%H%M')}.csv"
        return StreamingResponse(
            _csv_stream(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # 2) 商品与多档定价 CRUD
    @app.get("/api/admin/products")
    def admin_list_products(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        with db.session() as conn:
            rows = conn.execute("SELECT * FROM products ORDER BY sort_order ASC, id ASC").fetchall()
        return {"items": [_serialize_product(r) for r in rows]}

    @app.post("/api/admin/products")
    def admin_create_product(
        req: ProductUpsertReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        _validate_product_validity(req)
        now = utc_now_iso()
        with db.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO products (title, subtitle, price_fen, validity_type, validity_days, validity_until, sort_order, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req.title.strip(),
                    req.subtitle.strip(),
                    req.price_fen,
                    req.validity_type,
                    req.validity_days if req.validity_type == "DAYS" else 0,
                    req.validity_until.strip() if req.validity_type == "FIXED_DATE" else "",
                    req.sort_order,
                    1 if req.is_active else 0,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM products WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "item": _serialize_product(row)}

    @app.put("/api/admin/products/{product_id}")
    def admin_update_product(
        product_id: int,
        req: ProductUpsertReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        _validate_product_validity(req)
        now = utc_now_iso()
        with db.session() as conn:
            exists = conn.execute("SELECT id FROM products WHERE id = ?", (product_id,)).fetchone()
            if not exists:
                raise HTTPException(status_code=404, detail="商品不存在")
            conn.execute(
                """
                UPDATE products
                SET title = ?, subtitle = ?, price_fen = ?, validity_type = ?,
                    validity_days = ?, validity_until = ?, sort_order = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    req.title.strip(),
                    req.subtitle.strip(),
                    req.price_fen,
                    req.validity_type,
                    req.validity_days if req.validity_type == "DAYS" else 0,
                    req.validity_until.strip() if req.validity_type == "FIXED_DATE" else "",
                    req.sort_order,
                    1 if req.is_active else 0,
                    now,
                    product_id,
                ),
            )
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return {"ok": True, "item": _serialize_product(row)}

    # 3) 空码批次管理（F05 不可枚举随机凭证 + F31 严格 ASCII 前缀 + F32 导出防静默截断）
    @app.post("/api/admin/codes/generate")
    def admin_generate_codes(
        req: GenerateCodesReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        raw_prefix = req.prefix.strip().upper()
        # F31 修复：严格仅允许 ASCII 字母/数字作为前缀，与小程序扫码正则 100% 一致
        if not re.fullmatch(r"[A-Z0-9]{1,8}", raw_prefix):
            raise HTTPException(status_code=400, detail="编号前缀仅支持 1-8 位英文字母或数字（不支持中文或特殊符号）")

        batch_name = req.batch_name.strip() or datetime.now(CN_TZ).strftime("BATCH_%Y%m%d_%H%M")
        expires_at = _parse_beijing_date_end_utc(req.expires_date) if req.expires_date.strip() else None
        now = utc_now_iso()

        pattern = re.compile(rf"^{re.escape(raw_prefix)}(\d+)$")
        created_codes: list[dict[str, str]] = []

        with db.session(immediate=True) as conn:
            existing_rows = conn.execute(
                "SELECT label, code FROM promo_codes WHERE label LIKE ? OR code LIKE ?",
                (f"{raw_prefix}%", f"{raw_prefix}%"),
            ).fetchall()
            max_seq = 0
            for r in existing_rows:
                candidate_label = r["label"] or r["code"].split("_", 1)[0]
                m = pattern.match(candidate_label)
                if m:
                    max_seq = max(max_seq, int(m.group(1)))

            seq = max_seq + 1
            while len(created_codes) < req.count:
                label = f"{raw_prefix}{seq:04d}"
                seq += 1
                # F05 修复：可读编号 label（A0001）+ 不可枚举 10 位加密随机凭证
                code = f"{label}_{_gen_unguessable_token(10)}"
                exists = conn.execute("SELECT 1 FROM promo_codes WHERE code = ?", (code,)).fetchone()
                if exists:
                    continue
                conn.execute(
                    """
                    INSERT INTO promo_codes (code, label, batch_name, activation_code, status, expires_at, created_at)
                    VALUES (?, ?, ?, '', 'UNBOUND', ?, ?)
                    """,
                    (code, label, batch_name, expires_at, now),
                )
                created_codes.append({"label": label, "code": code, "url": cfg.qr_url_for_code(code)})

        return {
            "ok": True,
            "batch_name": batch_name,
            "expires_at": expires_at,
            "count": len(created_codes),
            "codes": created_codes,
        }

    @app.get("/api/admin/codes")
    def admin_list_codes(
        batch_name: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        with db.session() as conn:
            if batch_name:
                total = int(
                    conn.execute(
                        "SELECT COUNT(*) AS cnt FROM promo_codes WHERE batch_name = ?",
                        (batch_name,),
                    ).fetchone()["cnt"]
                )
                rows = conn.execute(
                    """
                    SELECT pc.*, d.display_name, d.phone, d.receiver_added,
                           (SELECT COUNT(*) FROM orders o WHERE o.promo_code = pc.code AND o.pay_status = 'PAID' AND o.distributor_openid != '') AS paid_orders,
                           (SELECT COALESCE(SUM(o.commission_fen), 0) FROM orders o WHERE o.promo_code = pc.code AND o.split_status = 'SUCCESS') AS settled_commission_fen
                    FROM promo_codes pc
                    LEFT JOIN distributors d ON d.id = pc.distributor_id
                    WHERE pc.batch_name = ?
                    ORDER BY pc.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (batch_name, limit, offset),
                ).fetchall()
            else:
                total = int(conn.execute("SELECT COUNT(*) AS cnt FROM promo_codes").fetchone()["cnt"])
                rows = conn.execute(
                    """
                    SELECT pc.*, d.display_name, d.phone, d.receiver_added,
                           (SELECT COUNT(*) FROM orders o WHERE o.promo_code = pc.code AND o.pay_status = 'PAID' AND o.distributor_openid != '') AS paid_orders,
                           (SELECT COALESCE(SUM(o.commission_fen), 0) FROM orders o WHERE o.promo_code = pc.code AND o.split_status = 'SUCCESS') AS settled_commission_fen
                    FROM promo_codes pc
                    LEFT JOIN distributors d ON d.id = pc.distributor_id
                    ORDER BY pc.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (limit, offset),
                ).fetchall()

        items = []
        for r in rows:
            item = dict(r)
            item["label"] = item.get("label") or item["code"]
            item["qr_url"] = cfg.qr_url_for_code(item["code"])
            item["is_expired"] = _is_iso_expired(item.get("expires_at"))
            items.append(item)
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    @app.get("/api/admin/distributors")
    def admin_list_distributors(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        with db.session() as conn:
            rows = conn.execute(
                """
                SELECT d.*,
                       (SELECT COALESCE(pc.label, pc.code) FROM promo_codes pc WHERE pc.distributor_openid = d.openid ORDER BY pc.id DESC LIMIT 1) AS promo_code,
                       (SELECT pc.status FROM promo_codes pc WHERE pc.distributor_openid = d.openid ORDER BY pc.id DESC LIMIT 1) AS code_status,
                       (SELECT COUNT(*) FROM orders o WHERE o.distributor_openid = d.openid AND o.pay_status = 'PAID') AS paid_orders,
                       (SELECT COALESCE(SUM(o.amount_fen), 0) FROM orders o WHERE o.distributor_openid = d.openid AND o.pay_status = 'PAID') AS gmv_fen,
                       (SELECT COALESCE(SUM(o.commission_fen), 0) FROM orders o WHERE o.distributor_openid = d.openid AND o.split_status = 'SUCCESS') AS settled_commission_fen
                FROM distributors d
                ORDER BY d.id DESC
                LIMIT 500
                """
            ).fetchall()
        return {"items": [dict(r) for r in rows]}

    @app.get("/api/admin/codes/{code}/qr.png")
    def admin_single_qr(
        code: str,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> Response:
        norm_code = code.strip().upper()
        with db.session() as conn:
            row = conn.execute("SELECT code, label FROM promo_codes WHERE code = ?", (norm_code,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"推广码 {norm_code} 不存在")
        png = render_qr_png(url=cfg.qr_url_for_code(row["code"]), label=row["label"] or row["code"])
        return Response(content=png, media_type="image/png")

    @app.get("/api/admin/codes/export-zip")
    def admin_export_zip(
        batch_name: str | None = Query(default=None),
        limit: int | None = Query(default=None, ge=1, le=MAX_ZIP_EXPORT_CODES),
        offset: int = Query(default=0, ge=0),
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> Response:
        """F32 修复：超过单次导出上限（2000）明确报 400 提示分批或传入 offset/limit 分段导出，绝不静默截断。"""
        with db.session() as conn:
            if batch_name:
                total = int(
                    conn.execute(
                        "SELECT COUNT(*) AS cnt FROM promo_codes WHERE batch_name = ?",
                        (batch_name,),
                    ).fetchone()["cnt"]
                )
                if total == 0:
                    raise HTTPException(status_code=404, detail="没有可导出的推广码")
                if limit is None and total > MAX_ZIP_EXPORT_CODES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"该批次共 {total} 个码，超过单次打包上限（{MAX_ZIP_EXPORT_CODES} 个），请使用 offset/limit 分段导出",
                    )
                eff_limit = limit or MAX_ZIP_EXPORT_CODES
                rows = conn.execute(
                    "SELECT label, code FROM promo_codes WHERE batch_name = ? ORDER BY id ASC LIMIT ? OFFSET ?",
                    (batch_name, eff_limit, offset),
                ).fetchall()
            else:
                total = int(conn.execute("SELECT COUNT(*) AS cnt FROM promo_codes").fetchone()["cnt"])
                if total == 0:
                    raise HTTPException(status_code=404, detail="没有可导出的推广码")
                if limit is None and total > MAX_ZIP_EXPORT_CODES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"全量共 {total} 个码，超过单次打包上限（{MAX_ZIP_EXPORT_CODES} 个），请填写批次名或使用 offset/limit 分段导出",
                    )
                eff_limit = limit or MAX_ZIP_EXPORT_CODES
                rows = conn.execute(
                    "SELECT label, code FROM promo_codes ORDER BY id ASC LIMIT ? OFFSET ?",
                    (eff_limit, offset),
                ).fetchall()

        if not rows:
            raise HTTPException(status_code=404, detail="当前分段范围内没有可导出的推广码")

        zip_bytes = build_qr_zip(
            (r["label"] or r["code"], r["code"], cfg.qr_url_for_code(r["code"])) for r in rows
        )
        utf8_name = f"promo_qrcodes_{batch_name or 'all'}.zip"
        ascii_fallback = "promo_qrcodes.zip"
        disposition = f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quote(utf8_name)}'
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": disposition,
                "X-Total-Codes": str(total),
                "X-Exported-Codes": str(len(rows)),
            },
        )

    @app.post("/api/admin/codes/{code}/status")
    def admin_update_code_status(
        code: str,
        req: CodeStatusReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        norm_code = code.strip().upper()
        with db.session() as conn:
            row = conn.execute("SELECT * FROM promo_codes WHERE code = ?", (norm_code,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="推广码不存在")
            if req.action == "DISABLE":
                conn.execute("UPDATE promo_codes SET status = 'DISABLED' WHERE code = ?", (norm_code,))
            elif req.action == "ENABLE":
                # N02 / N03 修复：历史冲突/可枚举被隔离旧码永久禁止重新启用，绝不允许解绑改绑或复活可猜空码！
                if int(row["legacy_quarantined"] or 0) == 1:
                    raise HTTPException(
                        status_code=400,
                        detail="该历史推广码因冲突或旧规则已永久隔离，不可重新启用或改绑",
                    )
                has_owner = bool(row["distributor_openid"] or row["distributor_id"])
                new_status = "BOUND" if has_owner else "UNBOUND"
                conn.execute("UPDATE promo_codes SET status = ? WHERE code = ?", (new_status, norm_code))
        return {"ok": True, "code": norm_code, "action": req.action}

    # 4) 订单查询 + 分账监控 + 翻页筛选
    @app.get("/api/admin/orders")
    def admin_list_orders(
        pay_status: str | None = Query(default=None),
        split_status: str | None = Query(default=None),
        promo_code: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        conds: list[str] = []
        params: list[Any] = []
        if pay_status:
            conds.append("o.pay_status = ?")
            params.append(pay_status.strip().upper())
        if split_status:
            ss = split_status.strip().upper()
            if ss == "FAILED_ALL":
                conds.append("o.split_status IN ('FAILED', 'FAILED_CLOSED')")
            else:
                conds.append("o.split_status = ?")
                params.append(ss)
        if promo_code:
            pc = promo_code.strip().upper()
            conds.append("(o.promo_code = ? OR pc.label = ?)")
            params.extend([pc, pc])
        where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""

        with db.session() as conn:
            total = int(
                conn.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM orders o
                    LEFT JOIN promo_codes pc ON pc.code = o.promo_code
                    {where_sql}
                    """,
                    tuple(params),
                ).fetchone()["cnt"]
            )
            rows = conn.execute(
                f"""
                SELECT o.*, d.display_name AS distributor_name, COALESCE(pc.label, o.promo_code) AS promo_label
                FROM orders o
                LEFT JOIN distributors d ON d.openid = o.distributor_openid
                LEFT JOIN promo_codes pc ON pc.code = o.promo_code
                {where_sql}
                ORDER BY o.id DESC
                LIMIT ? OFFSET ?
                """,
                tuple(params + [limit, offset]),
            ).fetchall()
            logs = conn.execute(
                "SELECT * FROM profit_sharing_logs ORDER BY id DESC LIMIT 100"
            ).fetchall()

        items = []
        for r in rows:
            item = dict(r)
            item["split_fail_readable"] = translate_wx_split_error(item.get("split_fail_reason") or "")
            item["created_at_cn"] = _format_beijing_time(item.get("created_at"))
            item["paid_at_cn"] = _format_beijing_time(item.get("paid_at"))
            item["next_split_at_cn"] = _format_beijing_time(item.get("next_split_at"))
            items.append(item)

        safe_logs = []
        for l in logs:
            item = dict(l)
            if isinstance(item.get("response_body"), bytes):
                item["response_body"] = item["response_body"].decode("utf-8", errors="replace")
            item["created_at_cn"] = _format_beijing_time(item.get("created_at"))
            safe_logs.append(item)

        return {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": items,
            "logs": safe_logs,
        }

    @app.post("/api/admin/orders/{out_trade_no}/retry-split")
    def admin_retry_split(
        out_trade_no: str,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        return process_order_split(db, pay_gateway, out_trade_no, force=True)

    @app.post("/api/admin/orders/cleanup-expired")
    async def admin_cleanup_expired(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        actions, recovered_orders = await asyncio.to_thread(
            sync_and_close_expired_orders, db, pay_gateway, cfg, _mark_order_paid
        )
        for order_obj in recovered_orders:
            await _post_paid_side_effects(order_obj)
        uploaded_cnt = await _retry_pending_shipping_uploads()
        return {
            "ok": True,
            "actions": actions,
            "recovered_count": len(recovered_orders),
            "shipping_retried_count": uploaded_cnt,
        }

    # 5) 全局参数在线修改
    @app.get("/api/admin/settings")
    def admin_get_settings(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {"settings": db.get_runtime_config(cfg)}

    @app.put("/api/admin/settings")
    def admin_update_settings(
        req: RuntimeSettingsReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        db.update_runtime_config({
            "commission_bps": str(req.commission_bps),
            "split_delay_seconds": str(req.split_delay_seconds),
            "order_expire_minutes": str(req.order_expire_minutes),
            "allow_self_purchase_split": "true" if req.allow_self_purchase_split else "false",
            "support_wechat": req.support_wechat.strip(),
            "support_phone": req.support_phone.strip(),
            "wx_subscribe_template_id": req.wx_subscribe_template_id.strip(),
            "wx_subscribe_fields": req.wx_subscribe_fields.strip() or "thing1,amount2,amount3,character_string4",
            "enable_wx_shipping_upload": "true" if req.enable_wx_shipping_upload else "false",
        })
        return {"ok": True, "settings": db.get_runtime_config(cfg)}

    return app


class _LazyASGIApp:
    """
    延迟到真正启动 ASGI 服务时才调用 create_app()（消除 import 副作用），
    并在 lifespan startup 失败时主动发送 lifespan.startup.failed，确保 uvicorn --lifespan on 立即非零退出。
    """

    def __init__(self) -> None:
        self._app: FastAPI | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self._app is None:
            try:
                self._app = create_app()
            except Exception as exc:
                if scope.get("type") == "lifespan":
                    msg = await receive()
                    if msg.get("type") == "lifespan.startup":
                        await send({"type": "lifespan.startup.failed", "message": str(exc)})
                        return
                raise
        await self._app(scope, receive, send)


app = _LazyASGIApp()
