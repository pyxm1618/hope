from __future__ import annotations

import hashlib
import json
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any

import psycopg
from fastapi import HTTPException

from ..wechat_pay import PayResult, WeChatPayError, WeChatPayGateway
from . import agreements
from .auth import reserved_pilot_code
from .code_inventory_facts import NORMAL_PAUSE_SQL
from .clock import (
    BJ_TZ,
    Clock,
    anniversary,
    order_deadline,
    claim_write_days,
    end_of_bj_day_utc,
)
from .ai_capacity import commitments, current_setting, lock_capacity
from .config import (
    AFTER_SALES_TERMS_VERSION,
    BUYER_WRITE_DAYS,
    CLAIM_WRITE_DAYS,
    COMMISSION_RULE_VERSION,
    FIXED_COMMISSION_FEN,
    MAX_GIFT_COUNT,
    ATTEMPTS_PER_PERSON,
    PRICING_VERSION,
    HopeSettings,
    price_fen_for_seats,
)
from .financial_diagnostics import split_log_json
from .jobs import enqueue_job
from .pg import PgDatabase


def _format_wx_rfc3339_bj(dt_utc: datetime) -> str:
    return dt_utc.astimezone(BJ_TZ).replace(microsecond=0).isoformat()


def _parse_wx_rfc3339(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


class OrderChannelScopeError(HTTPException):
    """No channel mutation or local release is allowed for an unbound original."""

    def __init__(self) -> None:
        super().__init__(409, "渠道结果与原单商户、应用或单号不符，请保留原单人工核实")


def _require_frozen_channel(cfg, order, gateway=None):
    frozen = (order["payment_appid"], order["payment_mchid"])
    if (not cfg.mock_mode and not all(frozen)) or frozen != (
        cfg.wx_appid,
        cfg.wxpay_mchid,
    ):
        raise OrderChannelScopeError()
    if gateway is not None:
        settings = gateway.settings
        if (
            frozen != (settings.wx_appid, settings.wxpay_mchid)
            or cfg.mock_mode != settings.mock_mode
        ):
            raise OrderChannelScopeError()


def _prepay_args(order):
    return dict(
        out_trade_no=order["out_trade_no"],
        # Historical orders must reproduce their original frozen prepay description.
        description=("元漫科技·时光存折" if order.get("return_entry_confirmed_at") else "HOPE跨年愿望")
                    + (f"（赠礼{order['seat_count']}份）" if order["gift_only"] else f"（{order['seat_count']}人份）"),
        amount_fen=order["amount_fen"],
        payer_openid=order["buyer_openid"],
        profit_sharing=order["profit_sharing_enabled"],
        time_expire=_format_wx_rfc3339_bj(order["order_expires_at"]),
    )


def _prepay_contract(order, settings):
    """Digest the exact business request, including fields injected by the SDK."""
    contract = dict(
        _prepay_args(order),
        currency="CNY",
        appid=settings.wx_appid,
        mchid=settings.wxpay_mchid,
        notify_url=settings.notify_url,
        channel=settings.wx_channel,
        mock=settings.mock_mode,
    )
    raw = json.dumps(
        contract, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _require_original_prepay(order, cfg, gateway):
    stored = order["prepay_contract_sha256"]
    if (
        not stored
        or stored != _prepay_contract(order, cfg.base)
        or stored != _prepay_contract(order, gateway.settings)
    ):
        raise HTTPException(409, "无法确认原单的完整下单参数，请先核对原单")


def _reject_contradicting_echo(data, order):
    if not isinstance(data, dict):
        raise OrderChannelScopeError()
    for field, frozen in (
        ("out_trade_no", "out_trade_no"),
        ("appid", "payment_appid"),
        ("mchid", "payment_mchid"),
    ):
        if field in data and data[field] != order[frozen]:
            raise OrderChannelScopeError()


def _assert_query_identity(data, order):
    if (
        data.get("out_trade_no") != order["out_trade_no"]
        or data.get("appid") != order["payment_appid"]
        or data.get("mchid") != order["payment_mchid"]
    ):
        raise OrderChannelScopeError()


def _is_wx_close_confirmed(res: PayResult, order) -> bool:
    """Close normally has no response body. Any contradicting echo invalidates it."""
    if not isinstance(res.data, dict):
        return False
    names = {
        "out_trade_no": "out_trade_no",
        "appid": "payment_appid",
        "mchid": "payment_mchid",
    }
    if any(k in res.data and res.data[k] != order[v] for k, v in names.items()):
        return False
    code = res.data.get("code")
    return ((res.http_status in (200,204) and not code)
            or (res.http_status==400 and code=="ORDER_CLOSED"))


FIRST_CONFIRMATION_MAX_CLOCK_SKEW = timedelta(seconds=60)


def compute_split_cap_check(
    amount_fen: int, cfg: HopeSettings, *, committed_refund_fen: int = 0,
) -> tuple[bool, int, int]:
    """Keep the frozen commission, cap it by the ratio and estimated net.

    Do not assume the merchant recovers the estimated original processing fee on
    a refund. WeChat's actual unsplit balance is a separate dispatch-time gate.
    Customer-paid amount can exclude third-party coupons, so it is not merchant net.
    """
    remaining = max(0, amount_fen - committed_refund_fen)
    ratio_limit = remaining * cfg.merchant_max_split_bps // 10000
    est_fee = (amount_fen * cfg.estimated_fee_bps + 9999) // 10000
    est_net = max(0, remaining - est_fee)
    return min(ratio_limit, est_net) >= FIXED_COMMISSION_FEN, ratio_limit, est_net


def purchase_history(conn, user_id: int) -> dict[str, bool]:
    """A delivered purchase counts even after a refund. A received gift never does.

    A one-time pre-opening retirement must identify the exact fully refunded,
    unpromoted test purchase. A later purchase counts normally, even if refunded.
    """
    return conn.execute(
        """WITH purchases AS (
            SELECT o.pay_status='REFUNDED' AND o.channel_payment_verified
              AND o.entry_source='ORGANIC' AND o.commission_fen=0 AND NOT o.profit_sharing_enabled
              AND EXISTS (
                  SELECT 1 FROM refunds r JOIN audit_events a
                    ON a.resource_type='ORDER' AND a.resource_id=o.out_trade_no
                    AND a.actor_type='SYSTEM' AND a.event_type='RETIRE_PREOPEN_PURCHASE'
                    AND a.metadata_json @> jsonb_build_object('order_id',o.id,'buyer_id',o.buyer_user_id)
                    AND a.created_at >= r.succeeded_at
                  WHERE r.order_id=o.id AND r.status='SUCCESS'
                    AND r.channel='WECHAT_API' AND r.wx_refund_id<>''
                    AND r.actual_refund_fen=o.amount_fen
              ) AS retired
            FROM orders o
            WHERE o.buyer_user_id=%s AND o.product_version=2 AND NOT o.gift_only
              AND (o.pay_status='PAID' OR EXISTS (SELECT 1 FROM experiences e WHERE e.order_id=o.id))
        ) SELECT EXISTS (SELECT 1 FROM purchases WHERE retired IS NOT TRUE) AS purchased,
                 EXISTS (SELECT 1 FROM purchases WHERE retired) AS retired_test""", (user_id,),
    ).fetchone()


def has_paid_order(conn, user_id: int) -> bool:
    return purchase_history(conn, user_id)["purchased"]


def _quote_kind_changed() -> HTTPException:
    return HTTPException(409, "本人的购买记录已变化，请重新核对赠送份数和金额",
                         headers={"X-Hope-Error": "CHECKOUT_QUOTE_CHANGED"})


def _check_new_purchase(conn, user_id: int, gift_only: bool) -> None:
    # Caller serializes new intents on the buyer row. Read pending first: if a
    # payment settles between these reads we must still see one of the two.
    pending = conn.execute(
        """SELECT 1 FROM orders WHERE buyer_user_id=%s AND product_version=2
           AND pay_status IN ('UNPAID','ANOMALY_REVIEW') LIMIT 1""", (user_id,),
    ).fetchone()
    if gift_only != has_paid_order(conn, user_id):
        raise _quote_kind_changed()
    if pending:
        raise HTTPException(409, "已有付款结果待核实，请先查看原单")


def get_checkout_quote(
    pg: PgDatabase,
    cfg: HopeSettings,
    clock: Clock,
    *,
    buyer_user_id: int,
    buyer_openid: str,
    entry_source: str,
    promo_entitlement_token: str = "",
) -> dict[str, Any]:
    now = clock.now_utc()
    min_d = max_d = default_d = anniversary(now)
    spans_midnight = now + timedelta(minutes=cfg.order_expire_minutes) >= end_of_bj_day_utc(now.astimezone(BJ_TZ).date())
    quote_valid_until = end_of_bj_day_utc(now.astimezone(BJ_TZ).date())

    promo_status = "NONE"
    promo_message = ""
    duplicate_warning = False
    vendor_label = ""

    with pg.transaction("api") as conn:
        gift_only = has_paid_order(conn, buyer_user_id)
    if gift_only:
        entry_source = "RENEWAL"

    if entry_source == "DIRECT_SCAN":
        if not promo_entitlement_token:
            promo_status = "INVALID"
            promo_message = "推广码已失效或未通过扫码进入，请重新扫描有效摊位码"
        else:
            with pg.transaction("api") as conn:
                ent = conn.execute(
                    """
                    SELECT e.id, e.status, e.expires_at, e.promo_code, e.distributor_openid,
                           p.status AS promo_status, p.paused_at,p.inventory_batch_id,p.delivered_at,p.expires_at AS promo_expires_at, p.label,
                           d.status AS dist_status, d.receiver_added, d.identity_verified
                    FROM promo_entitlements e
                    JOIN promo_codes p ON p.id = e.promo_code_id
                    JOIN distributors d ON d.id = e.distributor_id
                    WHERE e.token = %s AND e.buyer_user_id = %s
                    """,
                    (promo_entitlement_token, buyer_user_id),
                ).fetchone()
                if ent is None:
                    promo_status = "INVALID"
                    promo_message = "推广资格不存在，请重新扫描摊位码"
                elif reserved_pilot_code(conn, ent["inventory_batch_id"], ent["label"]):
                    promo_status = "INVALID"
                    promo_message = "该码不用于购买，请重新扫描有效摊位码"
                elif ent["promo_status"] != "BOUND" or ent["paused_at"] or (ent["inventory_batch_id"] and not ent["delivered_at"]) or (ent["promo_expires_at"] and ent["promo_expires_at"] <= now):
                    promo_status = "INVALID"
                    promo_message = "该摊位码已停用或过期，请重新扫码（本次不会扣款）"
                elif ent["dist_status"] != "ACTIVE" or not ent["receiver_added"] or not ent["identity_verified"]:
                    promo_status = "INVALID"
                    promo_message = "该摊主收款授权暂未就绪，请暂停购买"
                elif ent["status"] == "CONSUMED":
                    promo_status = "CONSUMED"
                    promo_message = "本次扫码资格已用于上一笔购买；如需再次购买请重新扫码或从首页直接购买"
                elif ent["expires_at"] <= now or ent["status"] in ("EXPIRED", "REVOKED"):
                    promo_status = "EXPIRED"
                    promo_message = "本次扫码已超过 30 分钟，请重新扫描摊位码"
                elif ent["distributor_openid"] == buyer_openid:
                    promo_status = "SELF_PURCHASE"
                    promo_message = "检测到摊主本人自购：可正常购买体验，但不计佣金"
                    vendor_label = ent["label"]
                else:
                    promo_status = "VALID"
                    vendor_label = ent["label"]
                    recent = conn.execute(
                        """
                        SELECT out_trade_no, paid_at
                        FROM orders
                        WHERE buyer_user_id = %s
                          AND distributor_openid = %s
                          AND entry_source = 'DIRECT_SCAN'
                          AND pay_status = 'PAID'
                          AND paid_at >= %s
                        ORDER BY paid_at DESC
                        LIMIT 1
                        """,
                        (buyer_user_id, ent["distributor_openid"], now - timedelta(minutes=30)),
                    ).fetchone()
                    if recent is not None:
                        duplicate_warning = True

    tiers = [
        {
            "seat_count": n,
            "giftable_count": n if gift_only else n - 1,
            "amount_fen": price_fen_for_seats(n, gift_only=gift_only),
            "label": f"送 {n} 份" if gift_only else "基础版（自己用或请一人）" if n == 2 else f"共 {n} 人",
        }
        for n in range(1 if gift_only else 2, MAX_GIFT_COUNT + (1 if gift_only else 2))
    ]

    return {
        "pricing_version": PRICING_VERSION,
        "gift_only": gift_only,
        "after_sales_terms_version": AFTER_SALES_TERMS_VERSION,
        "tiers": tiers,
        "unlock_date_min": min_d.isoformat(),
        "unlock_date_max": max_d.isoformat(),
        "unlock_date_default": default_d.isoformat(),
        "spans_midnight": spans_midnight,
        "midnight_notice": (
            "跨日付款时，按微信实际付款日重新计算开封日。"
            if spans_midnight
            else ""
        ),
        "quote_day": now.astimezone(BJ_TZ).date().isoformat(),
        "quote_valid_until": quote_valid_until.isoformat(),
        "product_version": 2,
        "write_window_hours": BUYER_WRITE_DAYS * 24,
        "claim_write_days": CLAIM_WRITE_DAYS,
        "order_expire_minutes": cfg.order_expire_minutes,
        "entry_source": entry_source,
        "promo_status": promo_status,
        "promo_message": promo_message,
        "vendor_label": vendor_label,
        "duplicate_purchase_warning": duplicate_warning,
        "after_sales_notice": agreements.SUMMARY,
    }


def _gen_out_trade_no(now: datetime) -> str:
    ts = now.astimezone(BJ_TZ).strftime("%Y%m%d%H%M%S")
    return f"HP{ts}{secrets.token_hex(6).upper()}"


def _release_entitlement_if_valid(conn: Any, entitlement_id: int | None, order_id: int, now: datetime) -> None:
    if entitlement_id is None:
        return
    conn.execute(
        """
        UPDATE promo_entitlements
        SET status = CASE
                WHEN EXISTS (SELECT 1 FROM promo_codes p WHERE p.id=promo_entitlements.promo_code_id
                    AND (p.status<>'BOUND' OR p.paused_at IS NOT NULL)) THEN 'REVOKED'
                WHEN expires_at > %s THEN 'ACTIVE' ELSE 'EXPIRED' END,
            locked_order_id = NULL,
            updated_at = %s
        WHERE id = %s AND status = 'LOCKED' AND locked_order_id = %s
        """,
        (now, now, entitlement_id, order_id),
    )


def _require_same_checkout_qualification(
    conn: Any, order: Any, *, buyer_user_id: int, entry_source: str, token: str,
) -> None:
    """Treat a changed direct-scan qualification as a new checkout context."""
    original_source = order["entry_source"]
    if "DIRECT_SCAN" not in (original_source, entry_source):
        return
    if original_source == entry_source:
        qualification = conn.execute(
            "SELECT id FROM promo_entitlements WHERE token=%s AND buyer_user_id=%s",
            (token, buyer_user_id),
        ).fetchone() if token else None
        original_id = order["checkout_promo_entitlement_id"]
        if qualification and original_id is not None and qualification["id"] == original_id:
            return
    raise HTTPException(409, "扫码资格已变化；请在原订单中查看或使用新的结账请求")


def _quoted_unlock_date(order):
    # The signed-in buyer may replay the original quote after paying across midnight.
    return anniversary(order["created_at"])


def _has_wish_capacity(conn, cfg: HopeSettings, now: datetime, new_seats: int = 0) -> bool:
    """One snapshot sees either an unpaid order or its fulfilled seats, and both
    sides of each AI reservation. Never debit attempts just to open a cashier.
    """
    limit = current_setting(conn, cfg.ai_day_attempt_budget)["day_limit"]
    totals = commitments(conn, now)
    return totals["used"] + totals["protected"] + new_seats * ATTEMPTS_PER_PERSON <= limit


def _checkout_with_capacity(conn, row, cfg, clock):
    if row["product_version"] != 2:
        raise HTTPException(404, "订单不存在")
    if row["pay_status"] == "UNPAID":
        now = clock.now_utc()
        if row["order_expires_at"] <= now:
            return _serialize_order_checkout(row, cfg, blocked_stage="EXPIRED")
        if not _has_wish_capacity(conn, cfg, now):
            return _serialize_order_checkout(row, cfg, blocked_stage="AI_CAPACITY")
    return _serialize_order_checkout(row, cfg)


def create_order(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    *,
    buyer_user_id: int,
    buyer_openid: str,
    seat_count: int,
    unlock_date_str: str,
    checkout_intent: str,
    agreed_after_sales: bool,
    entry_source: str,
    promo_entitlement_token: str = "",
    confirm_duplicate_purchase: bool = False,
    quote_day: str | None = None,
    terms_version: str | None = None,
    displayed_terms_version: str | None = None,
    return_entry_saved: bool = False,
    gift_only: bool = False,
) -> dict[str, Any]:
    if not agreed_after_sales:
        raise HTTPException(400, "请先阅读并确认售后与封存规则")
    if entry_source not in {"DIRECT_SCAN", "ORGANIC", "SHARE", "RENEWAL"}:
        raise HTTPException(400, "无效的下单来源")
    checkout_intent = checkout_intent.strip()
    if not checkout_intent or len(checkout_intent) > 64:
        raise HTTPException(400, "缺少有效的结账幂等标识 checkout_intent")

    try:
        amount_fen = price_fen_for_seats(seat_count, gift_only=gift_only)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, f"每单可送 1 至 {MAX_GIFT_COUNT} 份，请核对是否包含本人") from exc

    if gift_only:
        entry_source = "RENEWAL"

    try:
        unlock_date = date.fromisoformat(unlock_date_str.strip())
    except ValueError as exc:
        raise HTTPException(400, "开封日期格式无效，应为 YYYY-MM-DD") from exc

    now = clock.now_utc()
    # Check if checkout_intent already exists for this buyer
    resume: dict[str, Any] | None = None
    same_params = False
    need_close_prior: dict[str, Any] | None = None
    with pg.transaction("api") as conn:
        existing = conn.execute(
            """
            SELECT * FROM orders
            WHERE buyer_user_id = %s AND checkout_intent = %s
            FOR UPDATE
            """,
            (buyer_user_id, checkout_intent),
        ).fetchone()

        if existing is not None:
            if existing["gift_only"] != gift_only:
                raise _quote_kind_changed()
            _require_same_checkout_qualification(conn, existing, buyer_user_id=buyer_user_id,
                                                 entry_source=entry_source, token=promo_entitlement_token)
            same_params = (
                int(existing["seat_count"]) == int(seat_count)
                and _quoted_unlock_date(existing) == unlock_date
                and existing["entry_source"] == entry_source
            )
            if same_params:
                if existing["pay_status"] == "UNPAID" and existing["order_expires_at"] > now and existing["pay_params_json"]:
                    return _checkout_with_capacity(conn, existing, cfg, clock)
                if existing["pay_status"] == "UNPAID" and existing["order_expires_at"] > now:
                    resume = dict(existing)
                if existing["pay_status"] != "UNPAID":
                    return _checkout_with_capacity(conn, existing, cfg, clock)
            if existing["pay_status"] == "UNPAID":
                need_close_prior = dict(existing)
            else:
                raise HTTPException(
                    409,
                    f"该结账请求已关联订单 {existing['out_trade_no']}（状态：{existing['pay_status']}），请发起新的结账",
                )

    def check_quote(at: datetime) -> None:
        # Existing settled/prepay recovery returns above. Every HTTP creation,
        # including commits after lock contention, requires current disclosure.
        # Older pages echo the latest quote even though their embedded terms
        # never change. Require the independent edition from the rendered page.
        if terms_version is not None and displayed_terms_version != AFTER_SALES_TERMS_VERSION:
            raise HTTPException(409, "用户协议已更新，请刷新整个页面后重新确认。",
                                headers={"X-Hope-Error": "CHECKOUT_PAGE_CHANGED"})
        if terms_version is not None and terms_version != AFTER_SALES_TERMS_VERSION:
            raise HTTPException(409, "用户协议已更新，请刷新整个页面后重新确认。",
                                headers={"X-Hope-Error": "CHECKOUT_TERMS_CHANGED"})
        if quote_day is not None and quote_day != at.astimezone(BJ_TZ).date().isoformat():
            raise HTTPException(409, "报价日期已变更，请重新确认日期及售价",headers={"X-Hope-Error":"CHECKOUT_QUOTE_CHANGED"})
        if unlock_date != anniversary(at):
            raise HTTPException(409, "开封日按实际付款日的次年周年确定，请重新核对报价",
                                headers={"X-Hope-Error": "CHECKOUT_QUOTE_CHANGED"})

    if resume is not None:
        return _resume_missing_prepay(pg, pay_gw, cfg, clock, resume)
    if need_close_prior is not None:
        if (not same_params and not need_close_prior["pay_params_json"]
                and need_close_prior["prepay_error"] in ("","PREPAY_RETRYING")
                and now < min(need_close_prior["order_expires_at"],need_close_prior["updated_at"] + timedelta(seconds=30))):
            raise HTTPException(409, "原单支付请求仍在处理中，请稍后查看或重试原单")
        if not same_params:
            check_quote(clock.now_utc())
        try:
            synced = sync_order_with_wechat(pg, pay_gw, cfg, clock, out_trade_no=need_close_prior["out_trade_no"])
        except WeChatPayError:
            raise HTTPException(502, "原订单结果未明，请稍后查询") from None
        if synced["pay_status"] in ("PAID", "REFUNDED", "ANOMALY_REVIEW"):
            raise HTTPException(409, f"原订单 {synced['out_trade_no']} 已付款")
        if synced["pay_status"] == "UNPAID":
            # Fix B01: ONLY close local order & release entitlement when WeChat confirms close!
            try:
                _require_frozen_channel(cfg,need_close_prior,pay_gw)
                close_res = pay_gw.close_order(out_trade_no=synced["out_trade_no"])
            except WeChatPayError:
                raise HTTPException(502, "关闭原未付订单失败，原单结果未明") from None
            if not _is_wx_close_confirmed(close_res,need_close_prior):
                raise HTTPException(
                    502,
                    "微信关单未确认，原单保留待确认",
                )
            now_close = clock.now_utc()
            with pg.transaction("api") as conn:
                row = conn.execute(
                    "SELECT id, pay_status, promo_entitlement_id FROM orders WHERE out_trade_no = %s FOR UPDATE",
                    (synced["out_trade_no"],),
                ).fetchone()
                if row and row["pay_status"] == "UNPAID":
                    conn.execute(
                        "UPDATE orders SET pay_status = 'CLOSED', updated_at = %s WHERE id = %s",
                        (now_close, row["id"]),
                    )
                    _release_entitlement_if_valid(conn, row["promo_entitlement_id"], int(row["id"]), now_close)
                elif row and row["pay_status"] != "CLOSED":
                    raise HTTPException(409,"原单状态已变化，请先核对结果")
        if same_params:
            raise HTTPException(409, "原订单支付时间已过，请查看原订单状态后重新结账")
        raise HTTPException(409, "原订单选择已变化，请先查看原订单状态后重新结账")

    # Transaction 1: validate attribution, lock entitlement, create UNPAID order BEFORE external prepay
    entitlement_id: int | None = None
    checkout_promo_entitlement_id: int | None = None
    promo_code_snap = ""
    distributor_id_snap: int | None = None
    distributor_openid_snap = ""
    receiver_snapshot: dict[str, Any] = {}
    commission_rule = "NONE"
    commission_fen = 0
    profit_sharing_enabled = False

    try:
        with pg.transaction("api") as conn:
            conn.execute("SELECT id FROM users WHERE id=%s FOR NO KEY UPDATE",(buyer_user_id,)).fetchone()
            # Re-check checkout_intent inside insert transaction (handles concurrent same-intent race cleanly!)
            race_existing = conn.execute(
                "SELECT * FROM orders WHERE buyer_user_id = %s AND checkout_intent = %s FOR UPDATE",
                (buyer_user_id, checkout_intent),
            ).fetchone()
            if race_existing is not None:
                if race_existing["gift_only"] != gift_only:
                    raise _quote_kind_changed()
                _require_same_checkout_qualification(conn, race_existing, buyer_user_id=buyer_user_id,
                                                     entry_source=entry_source, token=promo_entitlement_token)
                same_params = (
                    int(race_existing["seat_count"]) == int(seat_count)
                    and _quoted_unlock_date(race_existing) == unlock_date
                    and race_existing["entry_source"] == entry_source
                )
                if same_params:
                    return _checkout_with_capacity(conn, race_existing, cfg, clock)
                raise HTTPException(409, f"该结账请求已关联订单 {race_existing['out_trade_no']}")

            # This buyer row is already locked; existing intent recovery above
            # consumes no slot. The limits bound *new*, unexpired obligations.
            counted_at=clock.now_utc()
            # Independent capped index ranges: exact threshold semantics, no need
            # to walk every old order or count beyond the configured limit.
            counts=conn.execute("""SELECT
                (SELECT count(*) FROM (SELECT 1 FROM orders WHERE buyer_user_id=%s
                 AND pay_status='UNPAID' AND order_expires_at>%s LIMIT %s) AS u) AS open,
                (SELECT count(*) FROM (SELECT 1 FROM orders WHERE buyer_user_id=%s
                 AND created_at>%s LIMIT %s) AS r) AS recent""",
                (buyer_user_id,counted_at,cfg.buyer_open_order_limit,
                 buyer_user_id,counted_at-timedelta(minutes=10),cfg.buyer_ten_minute_order_limit)).fetchone()
            if counts["open"] >= cfg.buyer_open_order_limit or counts["recent"] >= cfg.buyer_ten_minute_order_limit:
                raise HTTPException(429,"新订单过多，请先到「订单」查看原单或稍后再试",headers={"Retry-After":"60"})
            _check_new_purchase(conn, buyer_user_id, gift_only)
            if entry_source == "DIRECT_SCAN":
                if not promo_entitlement_token:
                    raise HTTPException(400, "推广码资格无效，请重新扫描有效摊位码（不可自动转为自然单）")
                # Match pause/revoke lock order: code first, then its qualification.
                conn.execute("""SELECT p.id FROM promo_codes p JOIN promo_entitlements e ON e.promo_code_id=p.id
                    WHERE e.token=%s AND e.buyer_user_id=%s FOR UPDATE OF p""",
                    (promo_entitlement_token,buyer_user_id)).fetchone()
                ent = conn.execute(
                    """
                    SELECT e.*, p.label, p.status AS promo_status, p.paused_at,p.inventory_batch_id,p.delivered_at,p.expires_at AS promo_expires_at,
                           d.status AS dist_status, d.receiver_added, d.identity_verified, d.display_name
                    FROM promo_entitlements e
                    JOIN promo_codes p ON p.id = e.promo_code_id
                    JOIN distributors d ON d.id = e.distributor_id
                    WHERE e.token = %s AND e.buyer_user_id = %s
                    FOR UPDATE OF e
                    """,
                    (promo_entitlement_token, buyer_user_id),
                ).fetchone()
                now = clock.now_utc()
                if ent is None:
                    raise HTTPException(400, "推广资格不存在，请重新扫码（不可静默转为自然单）")
                if reserved_pilot_code(conn, ent["inventory_batch_id"], ent["label"]):
                    raise HTTPException(400, "该码不用于购买，请重新扫描有效摊位码")
                if ent["promo_status"] != "BOUND" or ent["paused_at"] or (ent["inventory_batch_id"] and not ent["delivered_at"]) or (ent["promo_expires_at"] and ent["promo_expires_at"] <= now):
                    raise HTTPException(400, "该推广码已失效或停用，请重新扫描有效摊位码")
                if ent["dist_status"] != "ACTIVE" or not ent["receiver_added"] or not ent["identity_verified"]:
                    raise HTTPException(400, "该摊主分账接收资格未就绪，已暂停该码收款")
                if ent["status"] == "CONSUMED":
                    raise HTTPException(409, "本次扫码推广资格已使用（一码一次扫码仅计一笔新购），如需再次购买请重新扫码或从首页购买")
                if ent["status"] == "LOCKED":
                    # Fix I06: Verify FULL params (seat_count, unlock_date, entry_source) before returning locked order!
                    if ent["locked_order_id"]:
                        locked_ord = conn.execute("SELECT * FROM orders WHERE id = %s", (ent["locked_order_id"],)).fetchone()
                        if locked_ord and locked_ord["checkout_intent"] == checkout_intent:
                            same_params = (
                                int(locked_ord["seat_count"]) == int(seat_count)
                                and _quoted_unlock_date(locked_ord) == unlock_date
                                and locked_ord["entry_source"] == entry_source
                            )
                            if same_params:
                                return _checkout_with_capacity(conn, locked_ord, cfg, clock)
                            raise HTTPException(
                                409,
                                f"原订单 {locked_ord['out_trade_no']} 参数与当前选择不同，请先确认或关闭原订单",
                            )
                    raise HTTPException(409, "本次扫码资格已被另一笔待支付订单占用，请先完成或取消原订单")
                if ent["status"] != "ACTIVE" or ent["expires_at"] <= now:
                    conn.execute(
                        "UPDATE promo_entitlements SET status = 'EXPIRED', updated_at = %s WHERE id = %s AND status = 'ACTIVE'",
                        (now, ent["id"]),
                    )
                    raise HTTPException(400, "本次扫码资格已超过 30 分钟，请重新扫描摊位码")

                checkout_promo_entitlement_id = int(ent["id"])
                promo_code_snap = str(ent["promo_code"])
                distributor_id_snap = int(ent["distributor_id"])
                distributor_openid_snap = str(ent["distributor_openid"])

                if distributor_openid_snap == buyer_openid:
                    commission_rule = "NONE"
                    commission_fen = 0
                    profit_sharing_enabled = False
                    conn.execute(
                        "UPDATE promo_entitlements SET status = 'REVOKED', updated_at = %s WHERE id = %s",
                        (now, ent["id"]),
                    )
                else:
                    if not confirm_duplicate_purchase:
                        recent = conn.execute(
                            """
                            SELECT out_trade_no FROM orders
                            WHERE buyer_user_id = %s
                              AND distributor_openid = %s
                              AND entry_source = 'DIRECT_SCAN'
                              AND pay_status = 'PAID'
                              AND paid_at >= %s
                            LIMIT 1
                            """,
                            (buyer_user_id, distributor_openid_snap, now - timedelta(minutes=30)),
                        ).fetchone()
                        if recent is not None:
                            raise HTTPException(
                                409,
                                "您 30 分钟内已在此摊位成功购买过一单，请核实是否重复购买；确认再次购买请勾选确认",
                            )

                    can_split, ratio_limit, est_net = compute_split_cap_check(amount_fen, cfg)
                    if not can_split:
                        raise HTTPException(
                            503,
                            f"商户当前分账比例限额({ratio_limit}分)或预计可分净额({est_net}分)不足以足额分出 {cfg.fixed_commission_fen} 分，已暂停推广收款",
                        )

                    entitlement_id = int(ent["id"])
                    commission_rule = COMMISSION_RULE_VERSION
                    commission_fen = cfg.fixed_commission_fen
                    profit_sharing_enabled = True
                    receiver_snapshot = {
                        "type": "PERSONAL_OPENID",
                        "account": distributor_openid_snap,
                        "distributor_id": distributor_id_snap,
                        "display_name": ent["display_name"],
                        "appid": cfg.wx_appid,
                        "mchid": cfg.wxpay_mchid,
                        "rule_version": COMMISSION_RULE_VERSION,
                    }

            # Serialize admissions across API replicas and midnight. At READ COMMITTED
            # the next statement includes every prior admission after its commit.
            lock_capacity(conn)
            # All relevant row locks have been obtained. Validate the same instant
            # used in the newly persisted quote, independent of an earlier lock wait.
            now = clock.now_utc()
            check_quote(now)
            if not _has_wish_capacity(conn, cfg, now, int(seat_count)):
                raise HTTPException(503, "许愿服务暂时满额，已暂停新订单，请稍后再试")
            quote_valid_until = end_of_bj_day_utc(now.astimezone(BJ_TZ).date())
            order_expires_at = now + timedelta(minutes=cfg.order_expire_minutes)
            out_trade_no = _gen_out_trade_no(now)
            order_row = conn.execute(
                """
                INSERT INTO orders (
                    out_trade_no, buyer_user_id, buyer_openid, checkout_intent,
                    entry_source, promo_entitlement_id, checkout_promo_entitlement_id, promo_code, distributor_id, distributor_openid,
                    receiver_snapshot_json, pricing_version, commission_rule_version,
                    after_sales_terms_version, after_sales_agreed_at, return_entry_confirmed_at, product_version,
                    seat_count, gift_only, quantity, amount_fen, currency, commission_fen, profit_sharing_enabled,
                    payment_channel, payment_appid, payment_mchid,
                    unlock_date, quote_valid_until, order_expires_at, pay_status,
                    created_at, updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s, %s,
                    %s, %s, %s, 2,
                    %s, %s, 1, %s, 'CNY', %s, %s,
                    'h5', %s, %s,
                    %s, %s, %s, 'UNPAID',
                    %s, %s
                )
                RETURNING *
                """,
                (
                    out_trade_no,
                    buyer_user_id,
                    buyer_openid,
                    checkout_intent,
                    entry_source,
                    entitlement_id,
                    checkout_promo_entitlement_id,
                    promo_code_snap,
                    distributor_id_snap,
                    distributor_openid_snap,
                    json.dumps(receiver_snapshot, ensure_ascii=False),
                    PRICING_VERSION,
                    commission_rule,
                    AFTER_SALES_TERMS_VERSION,
                    now,
                    now if return_entry_saved else None,
                    int(seat_count),
                    gift_only,
                    amount_fen,
                    commission_fen,
                    profit_sharing_enabled,
                    cfg.wx_appid,
                    cfg.wxpay_mchid,
                    unlock_date,
                    quote_valid_until,
                    order_expires_at,
                    now,
                    now,
                ),
            ).fetchone()
            assert order_row is not None
            _require_frozen_channel(cfg,order_row,pay_gw)
            order_row=conn.execute(
                "UPDATE orders SET prepay_contract_sha256=%s WHERE id=%s RETURNING *",
                (_prepay_contract(order_row,cfg.base),order_row["id"]),
            ).fetchone()
            order_id = int(order_row["id"])
            if terms_version == AFTER_SALES_TERMS_VERSION:
                agreements.record_acceptance(conn, now, buyer_user_id, agreements.PURCHASE_EDITION[AFTER_SALES_TERMS_VERSION], "ORDER", order_id, "checkout")

            if entitlement_id is not None:
                conn.execute(
                    """
                    UPDATE promo_entitlements
                    SET status = 'LOCKED', locked_order_id = %s, updated_at = %s
                    WHERE id = %s AND status = 'ACTIVE'
                    """,
                    (order_id, now, entitlement_id),
                )

            enqueue_job(
                conn,
                job_type="ORDER_EXPIRE_SYNC",
                dedupe_key=f"order_expire:{out_trade_no}",
                payload={"out_trade_no": out_trade_no},
                run_after=order_expires_at + timedelta(seconds=5),
                now=now,
                max_attempts=6,
            )
    except psycopg.errors.UniqueViolation:
        # Fix B13: concurrent duplicate checkout_intent returns the winning order cleanly!
        with pg.transaction("api") as conn:
            winner = conn.execute(
                "SELECT * FROM orders WHERE buyer_user_id = %s AND checkout_intent = %s",
                (buyer_user_id, checkout_intent),
            ).fetchone()
            if winner is not None:
                if winner["gift_only"] != gift_only:
                    raise _quote_kind_changed()
                _require_same_checkout_qualification(conn, winner, buyer_user_id=buyer_user_id,
                                                     entry_source=entry_source, token=promo_entitlement_token)
                same_params = (
                    int(winner["seat_count"]) == int(seat_count)
                    and _quoted_unlock_date(winner) == unlock_date
                    and winner["entry_source"] == entry_source
                )
                if same_params:
                    return _checkout_with_capacity(conn, winner, cfg, clock)
                raise HTTPException(409, f"该结账请求已关联订单 {winner['out_trade_no']}")
        raise HTTPException(409, "结账请求并发冲突，请查看订单后重试")

    return _send_frozen_prepay(pg, pay_gw, cfg, clock, order_row)


def _original_prepay_gate(conn, row, clock: Clock, cfg: HopeSettings) -> tuple[datetime, str | None]:
    """Caller locks the order; obtain code -> qualification -> receiver before reading time."""
    qualification_id = row["promo_entitlement_id"]
    if qualification_id is not None:
        conn.execute("""SELECT p.id FROM promo_codes p JOIN promo_entitlements e ON e.promo_code_id=p.id
            WHERE e.id=%s FOR UPDATE OF p""", (qualification_id,)).fetchone()
        conn.execute("SELECT id FROM promo_entitlements WHERE id=%s FOR UPDATE", (qualification_id,)).fetchone()
        conn.execute("""SELECT d.id FROM distributors d JOIN promo_entitlements e ON e.distributor_id=d.id
            WHERE e.id=%s FOR SHARE OF d""", (qualification_id,)).fetchone()
    now = clock.now_utc()
    if row["order_expires_at"] <= now:
        return now, "EXPIRED"
    if row["anomaly_reason"]:
        return now, "REVIEW_ONLY"
    if qualification_id is not None:
        if not conn.execute(
            f"""SELECT 1 FROM promo_entitlements e JOIN promo_codes p ON p.id=e.promo_code_id
            JOIN distributors d ON d.id=e.distributor_id
            WHERE e.id=%(qualification)s AND e.status='LOCKED' AND e.locked_order_id=%(order)s
            AND e.entry_type='DIRECT_SCAN' AND e.buyer_user_id=%(buyer_id)s AND e.buyer_openid=%(buyer)s
            AND p.code=e.promo_code AND p.code=%(code)s AND p.status='BOUND'
            AND (p.inventory_batch_id IS NULL OR p.delivered_at IS NOT NULL)
            AND (p.expires_at IS NULL OR p.expires_at>%(now)s)
            AND p.distributor_id=e.distributor_id AND e.distributor_id=%(seller_id)s
            AND d.openid=e.distributor_openid AND p.distributor_openid=e.distributor_openid
            AND e.distributor_openid=%(seller)s AND d.status='ACTIVE'
            AND d.receiver_added AND d.identity_verified
            AND (p.paused_at IS NULL OR {NORMAL_PAUSE_SQL})
            """,
            {"qualification":row["promo_entitlement_id"],"order":row["id"],"buyer_id":row["buyer_user_id"],
             "buyer":row["buyer_openid"],"code":row["promo_code"],"now":now,
             "seller_id":row["distributor_id"],"seller":row["distributor_openid"]},
        ).fetchone():
            return now, "REVIEW_ONLY"
    if not _has_wish_capacity(conn, cfg, now):
        return now, "AI_CAPACITY"
    return now, None


def buyer_checkout_view(pg, pay_gw, cfg, clock, *, out_trade_no, buyer_user_id, buyer_openid):
    """Fresh, owned payment projection. Never changes or closes the original order."""
    with pg.transaction("api") as conn:
        row = conn.execute("""SELECT * FROM orders WHERE out_trade_no=%s AND buyer_user_id=%s
            AND buyer_openid=%s AND product_version=2 FOR UPDATE""", (out_trade_no,buyer_user_id,buyer_openid)).fetchone()
        if not row:
            raise HTTPException(404,"找不到该笔原订单")
        if row["pay_status"] != "UNPAID":
            return _serialize_order_checkout(row, cfg)
        try:
            _require_frozen_channel(cfg,row,pay_gw)
        except OrderChannelScopeError:
            return _serialize_order_checkout(row,cfg,blocked_stage="REVIEW_ONLY")
        _, blocked = _original_prepay_gate(conn,row,clock,cfg)
        return _serialize_order_checkout(row,cfg,blocked_stage=blocked)


def _resume_missing_prepay(pg, pay_gw, cfg, clock, original):
    """Retry the *same* merchant order and frozen payload, never open another order.
    A missing provider order permits this idempotent retry, not closure or release."""
    out = original["out_trade_no"]
    _require_frozen_channel(cfg,original,pay_gw)
    try:
        res = pay_gw.query_order(out_trade_no=out)
    except WeChatPayError:
        raise HTTPException(502, "原单结果未明，请稍后查看原单") from None
    data = res.data if isinstance(res.data, dict) else {}
    if res.http_status == 404:
        _reject_contradicting_echo(data,original)
    state = (
        data.get("trade_state")
        if res.http_status == 200 and data.get("out_trade_no") == out
        else None
    )
    if res.http_status == 200:
        _assert_query_identity(data, original)
    if state in {"SUCCESS", "CLOSED", "REVOKED"}:
        confirm_payment_from_wx_payload(
            pg, cfg, clock, resource=data, source="ACTIVE_QUERY", pool_name="api"
        )
    elif not (state=="NOTPAY" or (res.http_status==404 and data.get("code")=="ORDER_NOT_EXIST")):
        raise HTTPException(502, "原单支付结果待核实")
    with pg.transaction("api") as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE id=%s FOR UPDATE", (original["id"],)
        ).fetchone()
        if row["pay_status"] != "UNPAID":
            return _serialize_order_checkout(row, cfg)
        now, blocked = _original_prepay_gate(conn,row,clock,cfg)
        if blocked == "REVIEW_ONLY":
            raise HTTPException(409,"原订单推广或收款资格待核查，暂停继续付款")
        if blocked or row["pay_params_json"]:
            return _serialize_order_checkout(row,cfg,blocked_stage=blocked)
        _require_original_prepay(row,cfg,pay_gw)
        if row["prepay_error"] in ("", "PREPAY_RETRYING") and now < row[
            "updated_at"
        ] + timedelta(seconds=30):
            raise HTTPException(409, "原单支付请求处理中，请稍后重试原单")
        conn.execute(
            "UPDATE orders SET prepay_error='PREPAY_RETRYING',updated_at=%s WHERE id=%s",
            (now, row["id"]),
        )
    return _send_frozen_prepay(pg, pay_gw, cfg, clock, row)


def prepare_existing_order(pg, pay_gw, cfg, clock, *, out_trade_no, buyer_user_id, buyer_openid):
    """Explicit recovery only: existing owner, frozen payment request, no new order."""
    with pg.transaction("api") as conn:
        row=conn.execute("""SELECT * FROM orders WHERE out_trade_no=%s AND buyer_user_id=%s
                         AND buyer_openid=%s AND product_version=2 FOR UPDATE""",(out_trade_no,buyer_user_id,buyer_openid)).fetchone()
        if not row:
            raise HTTPException(404,"找不到该笔原订单")
        _require_frozen_channel(cfg,row,pay_gw)
        if row["pay_status"]!="UNPAID":
            return _serialize_order_checkout(row,cfg)
        now, blocked = _original_prepay_gate(conn,row,clock,cfg)
        if blocked == "REVIEW_ONLY":
            raise HTTPException(409,"原订单推广或收款资格待核查，暂停继续付款")
        if blocked or row["pay_params_json"]:
            return _serialize_order_checkout(row,cfg,blocked_stage=blocked)
        if row["prepay_error"] in ("", "PREPAY_RETRYING") and now<row["updated_at"]+timedelta(seconds=30):
            return _serialize_order_checkout(row,cfg)
    return _resume_missing_prepay(pg,pay_gw,cfg,clock,row)


def _send_frozen_prepay(pg, pay_gw, cfg, clock, order):
    out_trade_no = order["out_trade_no"]
    # The order/prepay reservation has committed. Recheck just before handing
    # its exact data to WeChat, without holding any database lock over network I/O.
    with pg.transaction("api") as conn:
        order = conn.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE",(order["id"],)).fetchone()
        _require_frozen_channel(cfg,order,pay_gw)
        if order["pay_status"] != "UNPAID":
            return _serialize_order_checkout(order,cfg)
        _, blocked = _original_prepay_gate(conn,order,clock,cfg)
        if blocked == "REVIEW_ONLY":
            raise HTTPException(409,"原订单推广或收款资格待核查，暂停继续付款")
        if blocked or order["pay_params_json"]:
            return _serialize_order_checkout(order,cfg,blocked_stage=blocked)
        _require_original_prepay(order,cfg,pay_gw)
    try:
        prepay_res = pay_gw.create_miniprogram_payment(**_prepay_args(order))
    except WeChatPayError as exc:
        safe_code = json.loads(split_log_json(exc.raw_body)).get(
            "code", "PROVIDER_ERROR"
        )
        with pg.transaction("api") as conn:
            conn.execute(
                "UPDATE orders SET prepay_error=%s,updated_at=%s WHERE out_trade_no=%s AND pay_status='UNPAID' AND pay_params_json IS NULL",
                (safe_code, clock.now_utc(), out_trade_no),
            )
        raise HTTPException(
            502, "暂未能发起微信支付，请先查看订单"
        ) from None

    now_save = clock.now_utc()
    with pg.transaction("api") as conn:
        updated = conn.execute(
            """
            UPDATE orders
            SET pay_params_json = %s::jsonb, prepay_error = '', updated_at = %s
            WHERE out_trade_no = %s AND pay_status='UNPAID' AND order_expires_at > %s
                AND pay_params_json IS NULL
            RETURNING *
            """,
            (
                json.dumps(prepay_res.get("pay_params", {}), ensure_ascii=False),
                now_save,
                out_trade_no,
                now_save,
            ),
        ).fetchone()
        if updated is None:
            updated = conn.execute(
                "SELECT * FROM orders WHERE out_trade_no=%s", (out_trade_no,)
            ).fetchone()

        return _checkout_with_capacity(conn, updated, cfg, clock)


def _serialize_order_checkout(row: dict[str, Any], cfg: HopeSettings, *, blocked_stage: str | None = None) -> dict[str, Any]:
    pay_params = row.get("pay_params_json") if not blocked_stage else None
    if isinstance(pay_params, str):
        pay_params = json.loads(pay_params)
    return {
        "order_id": int(row["id"]),
        "product_version": row["product_version"],
        "claim_write_days": claim_write_days(row),
        "purchase_edition": agreements.PURCHASE_EDITION.get(row["after_sales_terms_version"]),
        "quote_valid_until": row["quote_valid_until"].isoformat(),
        "out_trade_no": row["out_trade_no"],
        "pay_status": row["pay_status"],
        "gift_only": row["gift_only"],
        "seat_count": int(row["seat_count"]),
        "amount_fen": int(row["amount_fen"]),
        "commission_fen": int(row["commission_fen"]),
        "profit_sharing_enabled": bool(row["profit_sharing_enabled"]),
        "entry_source": row["entry_source"],
        "unlock_date": row["unlock_date"].isoformat() if isinstance(row["unlock_date"], date) else str(row["unlock_date"]),
        "order_expires_at": row["order_expires_at"].isoformat() if row.get("order_expires_at") else None,
        "paid_at": row["paid_at"].isoformat() if row.get("paid_at") else None,
        "write_deadline_at": row["write_deadline_at"].isoformat() if row.get("write_deadline_at") else None,
        "prepay_stage": (blocked_stage or ("PREPARING" if not pay_params and row["prepay_error"] in ("","PREPAY_RETRYING")
                         else "CHECK_ORIGINAL" if not pay_params else "READY")) if row["pay_status"]=="UNPAID" else None,
        "pay_params": pay_params if (row["pay_status"]=="UNPAID" and row["payment_appid"]==cfg.wx_appid
                                      and row["payment_mchid"]==cfg.wxpay_mchid) else None,
        "mock": cfg.mock_mode,
        "anomaly_reason": row.get("anomaly_reason", ""),
    }


def recover_checkout_intent(
    pg: PgDatabase, cfg: HopeSettings, *, buyer_user_id: int, checkout_intent: str,
) -> dict[str, Any]:
    """Look up the exact buyer-bound idempotency key; absence NEVER authorizes a fresh key."""
    if not 4 <= len(checkout_intent) <= 64:
        raise HTTPException(400, "结账幂等标识格式无效")
    with pg.transaction("api") as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE buyer_user_id = %s AND checkout_intent = %s",
            (buyer_user_id, checkout_intent),
        ).fetchone()
        return {"order": _checkout_with_capacity(conn, row, cfg, pg.clock) if row else None}


def _gen_experience_no(now: datetime) -> str:
    return f"EXP{now.astimezone(BJ_TZ).strftime('%Y%m%d')}{secrets.token_hex(4).upper()}"


def confirm_payment_from_wx_payload(
    pg: PgDatabase,
    cfg: HopeSettings,
    clock: Clock,
    *,
    resource: dict[str, Any],
    source: str = "NOTIFY",
    pool_name: str = "notify",
) -> dict[str, Any]:
    """
    Shared payment confirmation logic for both WeChat async notify and active order query.
    Fixes B04 & B05:
    - Strictly requires non-empty appid, mchid, currency='CNY', transaction_id, payer.openid, amount.total, success_time!
    - Checks whether first-time confirmation arrives AFTER write window (original product contract):
      quarantines as ANOMALY_REVIEW (preserves payment evidence, blocks auto-split, no silent extension)!
    """
    trade_state = str(resource.get("trade_state", "")).upper()
    out_trade_no = str(resource.get("out_trade_no", "")).strip()
    transaction_id = str(resource.get("transaction_id") or "").strip()
    if not out_trade_no:
        raise HTTPException(400, "支付回调缺少 out_trade_no")

    with pg.transaction(pool_name) as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE out_trade_no = %s FOR UPDATE",
            (out_trade_no,),
        ).fetchone()
        if order is None:
            raise HTTPException(404, f"订单不存在: {out_trade_no}")

        now = clock.now_utc()
        upgrading_cash_evidence = (
            order["pay_status"] == "ANOMALY_REVIEW" and (not order["channel_payment_verified"] or order["paid_at"] is None)
            and order["write_deadline_at"] is None and trade_state == "SUCCESS"
        )
        if order["pay_status"] in ("PAID", "REFUNDED", "ANOMALY_REVIEW") and not upgrading_cash_evidence:
            # A second, complete receipt for the same late payment can supply
            # its missing amount. Never replay checkout or fulfillment here.
            if trade_state == "SUCCESS" and _late_payment(order) and can_verify_original(order):
                _require_frozen_channel(cfg, order)
                customer = _matching_payer_total(resource, order)
                if customer is not None:
                    _record_late_amount(conn, order, customer, now, "SYSTEM", source)
            exp = conn.execute("SELECT id, experience_no FROM experiences WHERE order_id = %s", (order["id"],)).fetchone()
            return {
                "out_trade_no": out_trade_no,
                "pay_status": order["pay_status"],
                "gift_only": order["gift_only"],
                "experience_id": int(exp["id"]) if exp else None,
                "experience_no": exp["experience_no"] if exp else None,
                "idempotent": True,
            }

        if trade_state != "SUCCESS":
            if trade_state in ("CLOSED", "REVOKED") and order["pay_status"] == "UNPAID":
                _require_frozen_channel(cfg,order)
                _assert_query_identity(resource,order)
                conn.execute(
                    "UPDATE orders SET pay_status = 'CLOSED', updated_at = %s WHERE id = %s",
                    (now, order["id"]),
                )
                _release_entitlement_if_valid(conn, order["promo_entitlement_id"], int(order["id"]), now)
                return {"out_trade_no":out_trade_no,"pay_status":"CLOSED","trade_state":trade_state}
            return {"out_trade_no": out_trade_no, "pay_status": order["pay_status"], "trade_state": trade_state}

        # Fix B04: strict mandatory field presence & exact match against frozen order snapshot
        anomalies: list[str] = []
        wx_appid = str(resource.get("appid") or "").strip()
        wx_mchid = str(resource.get("mchid") or "").strip()
        payer = resource.get("payer") if isinstance(resource.get("payer"), dict) else {}
        payer_openid = str(payer.get("openid") or "").strip()
        amount_obj = resource.get("amount") if isinstance(resource.get("amount"), dict) else {}
        wx_total = amount_obj.get("total")
        wx_payer_total = amount_obj.get("payer_total")
        wx_currency = str(amount_obj.get("currency") or "").strip().upper()
        paid_at = _parse_wx_rfc3339(resource.get("success_time"))

        if not transaction_id:
            anomalies.append("MISSING_TRANSACTION_ID")
        if not wx_appid or wx_appid != str(order["payment_appid"]):
            anomalies.append(f"APPID_MISMATCH:{wx_appid or 'MISSING'}")
        if not wx_mchid or wx_mchid != str(order["payment_mchid"]):
            anomalies.append(f"MCHID_MISMATCH:{wx_mchid or 'MISSING'}")
        if not payer_openid or payer_openid != order["buyer_openid"]:
            anomalies.append("PAYER_OPENID_MISMATCH")
        if wx_currency != "CNY":
            anomalies.append(f"CURRENCY_MISMATCH:{wx_currency or 'MISSING'}")
        if type(wx_total) is not int or wx_total != order["amount_fen"]:
            anomalies.append(f"AMOUNT_MISMATCH:{wx_total}!={order['amount_fen']}")
        if paid_at is None:
            anomalies.append("INVALID_SUCCESS_TIME")
        channel_payment_verified = not anomalies
        verified_time = paid_at
        receipt_bound = order["first_confirmed_at"] if order["channel_payment_verified"] else now
        if paid_at is not None:
            if paid_at < order["created_at"] - FIRST_CONFIRMATION_MAX_CLOCK_SKEW:
                anomalies.append("PAYMENT_CLOCK_BEFORE_ORDER")
                verified_time = None
            if paid_at > receipt_bound + FIRST_CONFIRMATION_MAX_CLOCK_SKEW:
                verified_time = None
            if now >= order_deadline(order, paid_at):
                anomalies.append("FULFILLMENT_WINDOW_EXPIRED_BEFORE_CONFIRM")
            elif paid_at > receipt_bound + FIRST_CONFIRMATION_MAX_CLOCK_SKEW:
                anomalies.append("PAYMENT_CLOCK_AHEAD_OF_CONFIRMATION")

        payer_total_int = wx_payer_total if (
            type(wx_payer_total) is int and type(wx_total) is int and 0 <= wx_payer_total <= wx_total
        ) else None

        if upgrading_cash_evidence:
            can_upgrade = (channel_payment_verified and verified_time is not None
                           and (not order["transaction_id"] or order["transaction_id"] == transaction_id))
            if can_upgrade:
                # Correct only the evidence. The original quarantine remains an
                # explicit operational decision; do not issue an experience,
                # consume an entitlement, or schedule a split here.
                conn.execute(
                    """UPDATE orders SET channel_payment_verified = TRUE, transaction_id = %s,
                           payer_total_fen = %s, paid_at = %s, first_confirmed_at = CASE WHEN channel_payment_verified THEN first_confirmed_at ELSE %s END, updated_at = %s
                       WHERE id = %s""",
                    (transaction_id, payer_total_int, paid_at, now, now, order["id"]),
                )
                conn.execute(
                    """INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type,
                           resource_id, reason, created_at)
                       VALUES ('SYSTEM', %s, 'ORDER_QUARANTINE_CASH_VERIFIED', 'ORDER', %s,
                           'Authenticated payment fact verified; fulfillment remains quarantined', %s)""",
                    (source, out_trade_no, now),
                )
            return {
                "out_trade_no": out_trade_no,
                "pay_status": "ANOMALY_REVIEW",
                "anomaly_reason": order["anomaly_reason"],
                "experience_id": None,
                "idempotent": not can_upgrade,
            }

        # A channel payment can be real even after local close. Never acquire or
        # consume a released entitlement again, regardless of its current owner.
        if order["pay_status"] == "CLOSED":
            anomalies.insert(0,"PAYMENT_AFTER_LOCAL_CLOSE")
        entitlement_detached = False
        if order["promo_entitlement_id"] is not None:
            ent = conn.execute(
                "SELECT status, locked_order_id FROM promo_entitlements WHERE id = %s FOR UPDATE",
                (order["promo_entitlement_id"],),
            ).fetchone()
            entitlement_detached = order["pay_status"] == "CLOSED" or not (
                ent and ent["status"] == "LOCKED" and ent["locked_order_id"] == order["id"]
            )
            if entitlement_detached:
                anomalies.append("PAYMENT_AFTER_PROMO_ENTITLEMENT_RELEASE")

        if anomalies:
            reason = ";".join(anomalies)
            conn.execute(
                """
                UPDATE orders
                SET pay_status = 'ANOMALY_REVIEW',
                    transaction_id = COALESCE(NULLIF(%s, ''), transaction_id),
                    payer_total_fen = %s,
                    paid_at = COALESCE(%s, paid_at),
                    channel_reported_paid_at = %s,
                    first_confirmed_at = COALESCE(first_confirmed_at, %s),
                    anomaly_reason = %s,
                    promo_entitlement_detached = %s,
                    channel_payment_verified = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    transaction_id if channel_payment_verified else "",
                    payer_total_int if channel_payment_verified else None,
                    verified_time if channel_payment_verified else None,
                    paid_at if channel_payment_verified else None,
                    now,
                    reason[:500],
                    entitlement_detached,
                    channel_payment_verified,
                    now,
                    order["id"],
                ),
            )
            if order["promo_entitlement_id"] is not None and not entitlement_detached:
                conn.execute(
                    """
                    UPDATE promo_entitlements
                    SET status = 'CONSUMED', consumed_order_id = %s, consumed_at = %s, updated_at = %s
                    WHERE id = %s AND status = 'LOCKED' AND locked_order_id = %s
                    """,
                    (order["id"], now, now, order["promo_entitlement_id"], order["id"]),
                )
            conn.execute(
                """
                INSERT INTO audit_events (actor_type, actor_id, event_type, resource_type, resource_id, reason, metadata_json, created_at)
                VALUES ('SYSTEM', %s, 'ORDER_ANOMALY_QUARANTINED', 'ORDER', %s, %s, %s::jsonb, %s)
                """,
                (
                    source,
                    out_trade_no,
                    reason[:500],
                    json.dumps({"channel_payment_verified": channel_payment_verified}),
                    now,
                ),
            )
            return {
                "out_trade_no": out_trade_no,
                "pay_status": "ANOMALY_REVIEW",
                "anomaly_reason": reason,
                "experience_id": None,
            }

        return _fulfill_verified_order(conn,cfg,order,now,paid_at,transaction_id,payer_total_int)


def _fulfill_verified_order(conn,cfg,order,now,paid_at,transaction_id,payer_total_int):
    """Caller holds order lock and has checked the channel fact and fulfillment gates."""
    out_trade_no = order["out_trade_no"]
    assert paid_at is not None
    write_deadline_at = order_deadline(order, paid_at)
    unlock_date = anniversary(paid_at)
    conn.execute(
        """
        UPDATE orders
        SET pay_status = 'PAID',
            channel_payment_verified = TRUE,
            transaction_id = %s,
            payer_total_fen = %s,
            paid_at = %s,
            first_confirmed_at = COALESCE(first_confirmed_at, %s),
            write_deadline_at = %s, unlock_date = %s,
            updated_at = %s
        WHERE id = %s
        """,
        (transaction_id, payer_total_int, paid_at, now, write_deadline_at, unlock_date, now, order["id"]),
    )

    if order["promo_entitlement_id"] is not None:
        conn.execute(
            """
            UPDATE promo_entitlements
            SET status = 'CONSUMED',
                locked_order_id = %s,
                consumed_order_id = %s,
                consumed_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (order["id"], order["id"], now, now, order["promo_entitlement_id"]),
        )

    for attempt in range(4):
        exp_no = _gen_experience_no(now)
        try:
            with conn.transaction():
                exp = conn.execute(
                    """
                    INSERT INTO experiences (
                        experience_no, order_id, buyer_user_id, seat_count,
                        unlock_date, paid_at, write_deadline_at, claim_write_days, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (order_id) DO UPDATE SET updated_at = experiences.updated_at
                    RETURNING id, experience_no
                    """,
                    (
                        exp_no,
                        order["id"],
                        order["buyer_user_id"],
                        order["seat_count"],
                        unlock_date,
                        paid_at,
                        write_deadline_at,
                        claim_write_days(order),
                        now,
                        now,
                    ),
                ).fetchone()
            break
        except psycopg.errors.UniqueViolation as exc:
            if exc.diag.constraint_name != "experiences_experience_no_key" or attempt == 3:
                raise

    if exp is None:
        raise RuntimeError("EXPERIENCE_INSERT_NO_RESULT")
    exp_id = int(exp["id"])

    if not order["gift_only"]:
        conn.execute(
            """
            INSERT INTO seats (
                experience_id, seat_index, role, mode, status,
                holder_user_id, claimed_at, created_at, updated_at
            )
            VALUES (%s, 1, 'BUYER', 'SELF_WRITE', 'CLAIMED', %s, %s, %s, %s)
            ON CONFLICT (experience_id, seat_index) DO NOTHING
            """,
            (exp_id, order["buyer_user_id"], paid_at, now, now),
        )
    conn.execute(
        """INSERT INTO seats (experience_id, seat_index, role, mode, status, created_at, updated_at)
           SELECT %s, n, 'COMPANION', 'UNASSIGNED', 'AVAILABLE', %s, %s
           FROM generate_series(%s::int, %s::int) n
           ON CONFLICT (experience_id, seat_index) DO NOTHING""",
        (exp_id, now, now, 1 if order["gift_only"] else 2, order["seat_count"]),
    )

    if order["profit_sharing_enabled"] and int(order["commission_fen"]) == FIXED_COMMISSION_FEN:
        eligible_at = paid_at + timedelta(seconds=cfg.split_delay_seconds)
        out_order_no = f"PS_{out_trade_no}"
        conn.execute(
            """
            INSERT INTO profit_sharing_intents (
                order_id, out_trade_no, transaction_id, out_order_no,
                rule_version, receiver_type, receiver_openid, amount_fen,
                status, eligible_at, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, 'PERSONAL_OPENID', %s, %s, 'PENDING', %s, %s, %s)
            ON CONFLICT (order_id) DO NOTHING
            """,
            (
                order["id"],
                out_trade_no,
                transaction_id,
                out_order_no,
                COMMISSION_RULE_VERSION,
                order["distributor_openid"],
                FIXED_COMMISSION_FEN,
                eligible_at,
                now,
                now,
            ),
        )
        enqueue_job(
            conn,
            job_type="PROFIT_SHARE",
            dedupe_key=f"split:{out_trade_no}",
            payload={"order_id": int(order["id"]), "out_trade_no": out_trade_no},
            run_after=eligible_at,
            now=now,
            max_attempts=15,
        )

    enqueue_job(
        conn,
        job_type="EXPERIENCE_DEADLINE_CLEANUP",
        dedupe_key=f"deadline_cleanup:{exp_id}",
        payload={"experience_id": exp_id},
        run_after=write_deadline_at,
        now=now,
        max_attempts=5,
    )

    return {
        "out_trade_no": out_trade_no,
        "pay_status": "PAID",
        "gift_only": order["gift_only"],
        "experience_id": exp_id,
        "experience_no": exp["experience_no"],
        "paid_at": paid_at.isoformat(),
        "write_deadline_at": write_deadline_at.isoformat(),
        "unlock_date": unlock_date.isoformat(),
        "idempotent": False,
    }


def sync_order_with_wechat(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    *,
    out_trade_no: str,
    check_quarantined_payment: bool = False,
    pool_name: str = "api",
) -> dict[str, Any]:
    with pg.transaction(pool_name) as conn:
        order = conn.execute("SELECT * FROM orders WHERE out_trade_no = %s", (out_trade_no,)).fetchone()
        if order is None:
            raise HTTPException(404, "订单不存在")
        if order["pay_status"] != "UNPAID" and not (
            check_quarantined_payment and (
                (order["pay_status"] == "ANOMALY_REVIEW" and (not order["channel_payment_verified"] or order["paid_at"] is None)
                 and order["write_deadline_at"] is None)
                or (order["pay_status"] == "CLOSED" and clock.now_utc() < order["updated_at"] + timedelta(hours=24))
            )
        ):
            return _serialize_order_checkout(order, cfg)

    _require_frozen_channel(cfg,order,pay_gw)
    res = pay_gw.query_order(out_trade_no=out_trade_no)
    confirmed_unpaid = False
    if res.http_status == 404:
        _reject_contradicting_echo(res.data,order)
    if res.http_status in (200, 201):
        if not isinstance(res.data,dict):
            raise OrderChannelScopeError()
        state = str(res.data.get("trade_state", "")).upper()
        _assert_query_identity(res.data,order)
        # A locally unfulfilled purchase can still be in the cashier. Only
        # a matched provider response can establish a resumable non-payment.
        confirmed_unpaid = res.http_status == 200 and state == "NOTPAY"
        if state in ("SUCCESS", "CLOSED", "REVOKED") and res.data.get("out_trade_no") == out_trade_no:
            confirm_payment_from_wx_payload(
                pg, cfg, clock, resource=res.data, source="ACTIVE_QUERY", pool_name=pool_name
            )

    with pg.transaction(pool_name) as conn:
        refreshed = conn.execute("SELECT * FROM orders WHERE out_trade_no = %s", (out_trade_no,)).fetchone()
        assert refreshed is not None
        if pool_name != "api":
            # Background reconciliation never launches a cashier or reads AI budgets.
            return _serialize_order_checkout(refreshed, cfg, blocked_stage="REVIEW_ONLY")
        receipt = _checkout_with_capacity(conn, refreshed, cfg, clock)
        receipt["unpaid_confirmed"] = confirmed_unpaid and refreshed["pay_status"] == "UNPAID"
        return receipt


def expire_and_close_order_job(
    pg: PgDatabase,
    pay_gw: WeChatPayGateway,
    cfg: HopeSettings,
    clock: Clock,
    *,
    out_trade_no: str,
    pool_name: str = "worker",
) -> str:
    """
    Fix B01: Query WeChat first; only close local order & release entitlement if
    WeChat explicitly confirms close (HTTP 200/204 or ORDER_CLOSED).
    If query/close fails or returns 5xx -> return CLOSE_RETRY so job retries and order stays UNPAID!
    """
    try:
        synced = sync_order_with_wechat(pg, pay_gw, cfg, clock, out_trade_no=out_trade_no,pool_name=pool_name)
    except OrderChannelScopeError:
        return "CLOSE_RETRY"
    if synced["pay_status"] != "UNPAID":
        return synced["pay_status"]

    now = clock.now_utc()
    with pg.transaction(pool_name) as conn:
        row = conn.execute("SELECT id, out_trade_no, payment_appid, payment_mchid, order_expires_at, pay_status FROM orders WHERE out_trade_no = %s", (out_trade_no,)).fetchone()
        if not row or row["pay_status"] != "UNPAID":
            return row["pay_status"] if row else "MISSING"
        if row["order_expires_at"] > now:
            return "NOT_YET_EXPIRED"

    try:
        _require_frozen_channel(cfg,row,pay_gw)
        close_res = pay_gw.close_order(out_trade_no=out_trade_no)
    except (WeChatPayError,OrderChannelScopeError):
        return "CLOSE_RETRY"
    if not _is_wx_close_confirmed(close_res,row):
        return "CLOSE_RETRY"

    now2 = clock.now_utc()
    with pg.transaction(pool_name) as conn:
        row = conn.execute(
            "SELECT id, pay_status, promo_entitlement_id FROM orders WHERE out_trade_no = %s FOR UPDATE",
            (out_trade_no,),
        ).fetchone()
        if row and row["pay_status"] == "UNPAID":
            conn.execute("UPDATE orders SET pay_status = 'CLOSED', updated_at = %s WHERE id = %s", (now2, row["id"]))
            _release_entitlement_if_valid(conn, row["promo_entitlement_id"], int(row["id"]), now2)
            return "CLOSED"
        return row["pay_status"] if row else "MISSING"

def _late_payment(order):
    return (order["pay_status"] == "ANOMALY_REVIEW"
            and "PAYMENT_AFTER_LOCAL_CLOSE" in order["anomaly_reason"].split(";")
            and order["channel_payment_verified"] and order["write_deadline_at"] is None)


def _original_proof_scope(order):
    return bool((order["pay_status"] == "PAID" or _late_payment(order))
                and order["transaction_id"] and order["buyer_openid"] and order["paid_at"]
                and not order["historical_payment_clock_review"])


def can_verify_original(order):
    """Eligibility to obtain evidence does not depend on inclusion in a sales report."""
    return _original_proof_scope(order) and (
        not order["channel_payment_verified"] or order["payer_total_fen"] is None
        or order["first_confirmed_at"] is None)


def _matching_payer_total(data, order):
    amount = data.get("amount") if isinstance(data.get("amount"), dict) else {}
    payer = data.get("payer") if isinstance(data.get("payer"), dict) else {}
    gross, customer = amount.get("total"), amount.get("payer_total")
    if (data.get("trade_state") != "SUCCESS"
            or data.get("out_trade_no") != order["out_trade_no"]
            or data.get("appid") != order["payment_appid"] or data.get("mchid") != order["payment_mchid"]
            or data.get("transaction_id") != order["transaction_id"] or payer.get("openid") != order["buyer_openid"]
            or _parse_wx_rfc3339(data.get("success_time")) != order["paid_at"]
            or amount.get("currency") != order["currency"] or order["currency"] != "CNY"
            or type(gross) is not int or gross != order["amount_fen"]
            or type(customer) is not int or not 0 <= customer <= gross
            or (order["payer_total_fen"] is not None and order["payer_total_fen"] != customer)):
        return None
    return customer


def _record_late_amount(conn, order, customer, now, actor_type, actor_id):
    # Called under the order lock. Quarantine and all payment jobs stay unchanged.
    conn.execute("UPDATE orders SET payer_total_fen=%s, updated_at=%s WHERE id=%s",
                 (customer, now, order["id"]))
    conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                    VALUES(%s,%s,'LATE_PAYMENT_AMOUNT_VERIFIED','ORDER',%s,'MATCHED_ORIGINAL_CHANNEL_PROOF',%s)""",
                 (actor_type, actor_id, order["out_trade_no"], now))


def verify_legacy_paid_order(pg,pay_gw,cfg,clock,*,out_trade_no,operator_id):
    """Explicit operator backfill of payment *proof*, with no new financial action."""
    facts=("out_trade_no","payment_appid","payment_mchid","buyer_openid","transaction_id",
           "paid_at","amount_fen","currency","pay_status","anomaly_reason")
    with pg.transaction("api") as conn:
        order=conn.execute("SELECT * FROM orders WHERE out_trade_no=%s",(out_trade_no,)).fetchone()
        if not order:
            raise HTTPException(404,"找不到原订单")
        _require_frozen_channel(cfg,order,pay_gw)
        if not _original_proof_scope(order):
            raise HTTPException(409,"缺少可复核的原交易记录，保持待核，不可退款")
        if not can_verify_original(order):
            return {"status":"ALREADY_VERIFIED"}
        snapshot=tuple(order[key] for key in facts)
    try:
        res=pay_gw.query_order(out_trade_no=out_trade_no)
    except WeChatPayError:
        raise HTTPException(409,"暂未核实原交易，保持待核，不可退款") from None
    data=res.data
    if res.http_status!=200 or not isinstance(data,dict) or data.get("trade_state")!="SUCCESS":
        raise HTTPException(409,"暂未核实原交易，保持待核，不可退款")
    _assert_query_identity(data,order)
    customer = _matching_payer_total(data, order)
    if customer is None:
        raise HTTPException(409,"渠道实付凭证与历史原单不一致，保持待核，不可退款")
    with pg.transaction("api") as conn:
        current=conn.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE",(order["id"],)).fetchone()
        if (not current or not _original_proof_scope(current) or tuple(current[key] for key in facts)!=snapshot
                or current["payer_total_fen"] not in (order["payer_total_fen"],customer)):
            raise HTTPException(409,"原单状态已变更，请重新核实")
        if not can_verify_original(current):
            return {"status":"ALREADY_VERIFIED"}
        now=clock.now_utc()
        if _late_payment(current):
            _record_late_amount(conn,current,customer,now,"ADMIN",operator_id)
            return {"status":"VERIFIED_ORIGINAL"}
        conn.execute("""UPDATE orders SET channel_payment_verified=TRUE,payer_total_fen=%s,
            first_confirmed_at=COALESCE(first_confirmed_at,%s),updated_at=%s WHERE id=%s""",
            (customer,now,now,current["id"]))
        conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
            VALUES('ADMIN',%s,'HISTORICAL_ORIGINAL_PAYMENT_VERIFIED','ORDER',%s,'MATCHED_ORIGINAL_CHANNEL_PROOF',%s)""",
            (operator_id,out_trade_no,now))
        # Resume only a never-dispatched intent fenced by this exact missing fact.
        intent=conn.execute("SELECT * FROM profit_sharing_intents WHERE order_id=%s FOR UPDATE",(current["id"],)).fetchone()
        if (intent and intent["status"]=="MANUAL_REVIEW" and intent["last_error"]=="SPLIT_ORIGINAL_UNVERIFIED"
                and not intent["request_dispatched"] and intent["transaction_id"]==current["transaction_id"]):
            resumed=conn.execute("""UPDATE background_jobs SET status='PENDING',lease_until=NULL,lease_owner='',
                needs_escalation=FALSE,last_error='',run_after=%s,updated_at=%s,max_attempts=GREATEST(max_attempts,attempts+1)
                WHERE job_type='PROFIT_SHARE' AND dedupe_key=%s AND status='FAILED'
                AND last_error='SPLIT_ORIGINAL_UNVERIFIED' RETURNING id""",(now,now,"split:"+out_trade_no)).fetchone()
            if resumed:
                conn.execute("UPDATE profit_sharing_intents SET status='PENDING',last_error='',updated_at=%s WHERE id=%s",(now,intent["id"]))
        return {"status":"VERIFIED_ORIGINAL"}


def retry_failed_close_review(pg, pay_gw, cfg, clock, out_trade_no, operator_id):
    """Only the existing, expired merchant order: no manual force-close or unlock."""
    with pg.transaction("api") as conn:
        row = conn.execute(
            """
            SELECT o.pay_status FROM orders o JOIN background_jobs j ON j.dedupe_key='order_expire:'||o.out_trade_no
            WHERE o.out_trade_no=%s AND o.payment_mchid=%s AND o.payment_appid=%s
                AND o.order_expires_at<=%s AND j.status='FAILED' AND j.job_type='ORDER_EXPIRE_SYNC'
            """,
            (out_trade_no, cfg.wxpay_mchid, cfg.wx_appid, clock.now_utc()),
        ).fetchone()
        if not row:
            raise HTTPException(409, "原单不在本商户的关单待核队列")
        conn.execute(
            """INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
            VALUES ('ADMIN',%s,'ORDER_CLOSE_RECHECK','ORDER',%s,'Recheck original channel order only',%s)""",
            (operator_id, out_trade_no, clock.now_utc()),
        )
    try:
        result = (row["pay_status"] if row["pay_status"]!="UNPAID" else expire_and_close_order_job(
            pg, pay_gw, cfg, clock, out_trade_no=out_trade_no, pool_name="api"
        ))
    except WeChatPayError:
        result = "CLOSE_RETRY"
    if result in {"CLOSED","PAID","REFUNDED"}:
        with pg.transaction("api") as conn:
            current=conn.execute("""SELECT pay_status,channel_payment_verified FROM orders WHERE out_trade_no=%s
               AND payment_mchid=%s AND payment_appid=%s FOR UPDATE""",
                (out_trade_no,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
            if current and (current["pay_status"]=="CLOSED" or
                    (current["pay_status"] in {"PAID","REFUNDED"} and current["channel_payment_verified"])):
                if conn.execute("""UPDATE background_jobs SET status='SUCCEEDED',needs_escalation=FALSE,
                      lease_until=NULL,last_error='',updated_at=%s WHERE dedupe_key=%s
                      AND job_type='ORDER_EXPIRE_SYNC' AND status='FAILED'""",
                    (clock.now_utc(),"order_expire:"+out_trade_no)).rowcount:
                    conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                        VALUES('ADMIN',%s,'ORDER_CLOSE_RECONCILED','ORDER',%s,%s,%s)""",
                        (operator_id,out_trade_no,current["pay_status"],clock.now_utc()))
    return {"status":result}
