from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from .config import Settings
from .db import Database, utc_now_iso
from .wechat_pay import PayResult, WeChatPayError, WeChatPayGateway, translate_wx_split_error

logger = logging.getLogger("wx_dist.split_worker")

RETRY_BACKOFF_SECONDS = [60, 180, 600, 1800, 3600, 7200]
SPLIT_LOCK_SECONDS = 45

RETRYABLE_ERROR_CODES = {
    "ORDER_NOT_READY",
    "PROCESSING",
    "SYSTEM_ERROR",
    "FREQUENCY_LIMITED",
    "RATELIMIT_EXCEEDED",
    "NETWORK_ERROR",
}

CLOSABLE_TRADE_STATES = {"NOTPAY", "CLOSED", "REVOKED", "PAYERROR"}
ORDER_NOT_EXIST_CODES = {"ORDER_NOT_EXIST", "ORDERNOTEXIST"}
TERMINAL_SPLIT_STATUSES = ("SUCCESS", "UNFREEZED", "FAILED_CLOSED")


def compute_commission_fen(amount_fen: int, commission_bps: int) -> int:
    """精确按分向下取整计算分账佣金，绝不超过微信普通商户 30% 上限。"""
    safe_bps = max(0, min(commission_bps, 3000))
    if amount_fen <= 0 or safe_bps == 0:
        return 0
    return (amount_fen * safe_bps) // 10000


def parse_wx_rfc3339_to_utc_iso(raw_time: str | None) -> str | None:
    """将微信 success_time (RFC3339，须含时区偏移或 Z) 归一化为 UTC ISO 字符串。"""
    if not raw_time:
        return None
    text = str(raw_time).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def verify_wx_paid_payload(
    order: dict[str, Any],
    payload: dict[str, Any],
    settings: Settings,
) -> tuple[bool, str, str, str | None]:
    """
    F09 / F10 / N07 统一支付成功业务核验（供支付回调、买家主动查单、超时补单三处共用）：
    - 生产模式严格要求 currency=='CNY'、payer.openid 匹配、以及合法 RFC3339 success_time（绝不退化为“现在”）；
    - MOCK 模式若传了 currency 或 success_time 也必须合法。
    """
    trade_state = str(payload.get("trade_state") or "").upper()
    if trade_state != "SUCCESS":
        return False, f"非支付成功状态: {trade_state}", "", None

    tx_id = str(payload.get("transaction_id") or "").strip()
    if not tx_id:
        return False, "缺少微信交易单号 transaction_id", "", None

    res_out_trade_no = str(payload.get("out_trade_no") or "").strip()
    if res_out_trade_no != order["out_trade_no"]:
        return False, f"商户订单号不匹配: got={res_out_trade_no}", "", None

    res_appid = str(payload.get("appid") or "").strip()
    expected_appid = order.get("payment_appid") or settings.wx_appid
    if expected_appid and res_appid != expected_appid:
        return False, f"appid 不匹配: expected={expected_appid} got={res_appid}", "", None

    res_mchid = str(payload.get("mchid") or "").strip()
    if settings.wxpay_mchid and res_mchid != settings.wxpay_mchid:
        return False, f"mchid 不匹配: expected={settings.wxpay_mchid} got={res_mchid}", "", None

    amount_obj = payload.get("amount")
    if not isinstance(amount_obj, dict) or "total" not in amount_obj:
        return False, "缺少支付金额 amount.total", "", None

    raw_total = amount_obj.get("total")
    if type(raw_total) is not int:
        return False, f"支付金额必须为严格整型分币: got={raw_total!r}", "", None
    if raw_total != int(order["amount_fen"]):
        return False, f"支付金额不匹配: expected={order['amount_fen']} got={raw_total}", "", None

    # N07 修复：生产模式强制要求 currency 存在且等于 CNY
    currency = amount_obj.get("currency")
    if currency is None or str(currency).strip() == "":
        if not settings.mock_mode:
            return False, "生产模式支付报文缺少币种 amount.currency", "", None
    elif str(currency).upper() != "CNY":
        return False, f"支付币种不匹配: got={currency}", "", None

    payer_obj = payload.get("payer")
    payer_openid = ""
    if isinstance(payer_obj, dict):
        payer_openid = str(payer_obj.get("openid") or "").strip()
    if payer_openid:
        if payer_openid != order["buyer_openid"]:
            return False, f"付款人 openid 不匹配: expected={order['buyer_openid']} got={payer_openid}", "", None
    elif not settings.mock_mode:
        return False, "生产模式支付报文缺少 payer.openid", "", None

    # N07 修复：生产模式强制要求合法 RFC3339 success_time；MOCK 模式若提供了非空 success_time 也必须合法
    raw_success_time = payload.get("success_time")
    paid_at_iso = parse_wx_rfc3339_to_utc_iso(raw_success_time)
    if not settings.mock_mode:
        if not paid_at_iso:
            return False, f"生产模式缺少或格式非法的支付时间 success_time: {raw_success_time!r}", "", None
    else:
        if raw_success_time is not None and str(raw_success_time).strip() != "" and not paid_at_iso:
            return False, f"支付时间 success_time 格式非法: {raw_success_time!r}", "", None

    return True, "", tx_id, paid_at_iso


def _next_retry_iso(attempts: int) -> str:
    if attempts >= 48:
        # R09 增强：超过常规 48 次退避后，仍保持每 6 小时慢速兜底重试（绝不彻底放弃资金解冻队列）
        delay = 21600
    else:
        idx = min(max(attempts - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)
        delay = RETRY_BACKOFF_SECONDS[idx]
    return (datetime.now(timezone.utc) + timedelta(seconds=delay)).replace(microsecond=0).isoformat()


def _log_split_action(
    db: Database,
    *,
    order_id: int,
    out_trade_no: str,
    out_order_no: str,
    action: str,
    result: PayResult,
) -> None:
    safe_body = result.raw_body if isinstance(result.raw_body, str) else str(result.raw_body)
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO profit_sharing_logs (order_id, out_trade_no, out_order_no, action, http_status, response_body, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id,
                out_trade_no,
                out_order_no,
                action,
                result.http_status,
                safe_body[:4000],
                utc_now_iso(),
            ),
        )


def _lease_still_valid(db: Database, *, order_id: int, lock_owner: str) -> bool:
    """
    N06 修复：在发起任何额外外部资金请求（如自动解冻）之前，原子确认当前租约仍归本线程所有、未过期、且订单未进入终态！
    """
    if not lock_owner:
        return False
    now_iso = utc_now_iso()
    with db.session() as conn:
        row = conn.execute(
            """
            SELECT 1 FROM orders
            WHERE id = ?
              AND split_lock_owner = ?
              AND split_lock_until IS NOT NULL
              AND split_lock_until > ?
              AND split_status NOT IN ('SUCCESS', 'UNFREEZED', 'FAILED_CLOSED')
            """,
            (order_id, lock_owner, now_iso),
        ).fetchone()
        return row is not None


def _guarded_update_order(
    db: Database,
    *,
    order_id: int,
    lock_owner: str,
    sql_set: str,
    params: tuple[Any, ...],
) -> bool:
    """F08 修复：所有分账/解冻状态写入均带租约所有者与非终态条件更新。"""
    with db.session(immediate=True) as conn:
        cur = conn.execute(
            f"""
            UPDATE orders
            SET {sql_set}
            WHERE id = ?
              AND split_lock_owner = ?
              AND split_status NOT IN ('SUCCESS', 'UNFREEZED', 'FAILED_CLOSED')
            """,
            params + (order_id, lock_owner),
        )
        return cur.rowcount > 0


def _evaluate_unfreeze_response(
    db: Database,
    order: dict[str, Any],
    uf_res: PayResult,
    *,
    unfreeze_out_no: str,
    merchant_id: str,
    lock_owner: str,
    attempts: int,
    raw_reason: str,
    is_zero_commission: bool,
) -> dict[str, Any]:
    """
    N04 修复：严格按微信支付《解冻剩余资金》异步协议评估解冻结果！
    - 必须 HTTP 200/201 且 transaction_id 与 out_order_no 存在且严格匹配；
    - state == 'PROCESSING' -> 进入 UNFREEZING 并设退避时间，下轮调用 query_profitsharing(unfreeze_out_no) 查终态；
    - state == 'FINISHED' -> 必须有本商户的资金解冻明细 result == 'SUCCESS' 且无 CLOSED/PENDING 失败项；
    - 空 JSON / 错单号 / 接收方 CLOSED / 5xx -> 绝不可宣称已解冻终态，保持 UNFREEZING 或待复核并退避！
    """
    now = utc_now_iso()
    order_id = order["id"]
    data = uf_res.data or {}
    terminal_status = "UNFREEZED" if is_zero_commission else "FAILED_CLOSED"

    if uf_res.http_status in (200, 201):
        resp_tx = str(data.get("transaction_id") or "").strip()
        resp_out_no = str(data.get("out_order_no") or "").strip()
        state = str(data.get("state") or "").upper()
        wx_order_id = str(data.get("order_id") or order.get("wx_split_order_id") or "")
        receivers = data.get("receivers")

        # 严格校验单号存在且匹配，拒绝空 JSON {} 或串单响应
        if not resp_tx or resp_tx != order["transaction_id"] or not resp_out_no or resp_out_no != unfreeze_out_no:
            next_at = _next_retry_iso(attempts)
            err_tag = f"UNFREEZE_MISMATCH: tx={resp_tx} out={resp_out_no}"
            updated = _guarded_update_order(
                db,
                order_id=order_id,
                lock_owner=lock_owner,
                sql_set="""
                    split_status = 'UNFREEZING',
                    unfreeze_out_order_no = ?,
                    unfreeze_is_zero_commission = ?,
                    split_attempts = ?,
                    split_fail_reason = ?,
                    next_split_at = ?,
                    updated_at = ?
                """,
                params=(unfreeze_out_no, 1 if is_zero_commission else 0, attempts, (raw_reason or err_tag)[:300], next_at, now),
            )
            if not updated:
                return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
            return {
                "split_status": "UNFREEZING",
                "unfreezed": False,
                "retryable": next_at is not None,
                "raw_reason": raw_reason or err_tag,
                "reason": translate_wx_split_error(raw_reason or err_tag),
                "next_split_at": next_at,
            }

        if state == "FINISHED":
            # 若包含 receivers，必须确认商户解冻明细确实 SUCCESS 且没有 CLOSED/PENDING
            receiver_ok = False
            if isinstance(receivers, list) and len(receivers) > 0:
                has_merchant_success = any(
                    isinstance(r, dict)
                    and str(r.get("type") or "") == "MERCHANT_ID"
                    and str(r.get("account") or "") == merchant_id
                    and str(r.get("result") or "").upper() == "SUCCESS"
                    for r in receivers
                )
                has_any_bad = any(
                    isinstance(r, dict) and str(r.get("result") or "").upper() != "SUCCESS"
                    for r in receivers
                )
                receiver_ok = has_merchant_success and not has_any_bad
            if receiver_ok:
                updated = _guarded_update_order(
                    db,
                    order_id=order_id,
                    lock_owner=lock_owner,
                    sql_set="""
                        split_status = ?,
                        unfreeze_out_order_no = ?,
                        unfreeze_is_zero_commission = ?,
                        wx_split_order_id = ?,
                        split_attempts = ?,
                        split_fail_reason = ?,
                        split_finished_at = ?,
                        next_split_at = NULL,
                        updated_at = ?
                    """,
                    params=(
                        terminal_status,
                        unfreeze_out_no,
                        1 if is_zero_commission else 0,
                        wx_order_id,
                        attempts,
                        "" if is_zero_commission else raw_reason[:300],
                        now,
                        now,
                    ),
                )
                if not updated:
                    return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
                return {
                    "split_status": terminal_status,
                    "unfreezed": True,
                    "terminal": True,
                    "raw_reason": raw_reason,
                    "reason": (
                        "零佣金订单已解冻完结"
                        if is_zero_commission
                        else f"{translate_wx_split_error(raw_reason)}；已确认解冻整笔资金回商户余额，请核对后线下补发佣金"
                    ),
                }

            # FINISHED 但接收方 CLOSED 或明细不合规 -> 绝不标记已解冻终态！
            bad_tag = f"UNFREEZE_RECEIVER_FAILED: {raw_reason or 'RECEIVER_UNCONFIRMED'}"
            updated = _guarded_update_order(
                db,
                order_id=order_id,
                lock_owner=lock_owner,
                sql_set="""
                    split_status = 'UNFREEZING',
                    unfreeze_out_order_no = ?,
                    unfreeze_is_zero_commission = ?,
                    wx_split_order_id = ?,
                    split_attempts = ?,
                    split_fail_reason = ?,
                    next_split_at = ?,
                    updated_at = ?
                """,
                params=(unfreeze_out_no, 1 if is_zero_commission else 0, wx_order_id, attempts, bad_tag[:300], _next_retry_iso(attempts), now),
            )
            if not updated:
                return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
            return {
                "split_status": "UNFREEZING",
                "next_split_at": _next_retry_iso(attempts),
                "unfreezed": False,
                "raw_reason": bad_tag,
                "reason": translate_wx_split_error(bad_tag),
            }

        # PROCESSING 或未知非终态 -> 持久化 UNFREEZING 并排入定时查询解冻结果队列（超过 48 次后降频 6h 慢轮询绝不弃单）
        next_at = _next_retry_iso(attempts)
        updated = _guarded_update_order(
            db,
            order_id=order_id,
            lock_owner=lock_owner,
            sql_set="""
                split_status = 'UNFREEZING',
                unfreeze_out_order_no = ?,
                unfreeze_is_zero_commission = ?,
                wx_split_order_id = ?,
                split_attempts = ?,
                split_fail_reason = ?,
                next_split_at = ?,
                updated_at = ?
            """,
            params=(
                unfreeze_out_no,
                1 if is_zero_commission else 0,
                wx_order_id,
                attempts,
                raw_reason[:300],
                next_at,
                now,
            ),
        )
        if not updated:
            return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
        return {
            "split_status": "UNFREEZING",
            "unfreezed": False,
            "retryable": next_at is not None,
            "raw_reason": raw_reason,
            "reason": "微信解冻受理处理中，系统将自动查询确认解冻结果",
            "next_split_at": next_at,
        }

    # 非 200 响应：保留 FAILED（若是已受理查单遇 5xx 则保持 UNFREEZING）并持续退避重试（绝不彻底放弃解冻兜底）
    next_at = _next_retry_iso(attempts)
    keep_status = "UNFREEZING" if order.get("split_status") == "UNFREEZING" else "FAILED"
    updated = _guarded_update_order(
        db,
        order_id=order_id,
        lock_owner=lock_owner,
        sql_set="""
            split_status = ?,
            unfreeze_out_order_no = ?,
            unfreeze_is_zero_commission = ?,
            split_attempts = ?,
            split_fail_reason = ?,
            next_split_at = ?,
            updated_at = ?
        """,
        params=(keep_status, unfreeze_out_no, 1 if is_zero_commission else 0, attempts, raw_reason[:300], next_at, now),
    )
    if not updated:
        return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
    return {
        "split_status": keep_status,
        "unfreezed": False,
        "raw_reason": raw_reason,
        "reason": translate_wx_split_error(raw_reason),
        "next_split_at": next_at,
    }


def _try_auto_unfreeze_on_permanent_failure(
    db: Database,
    pay_gateway: WeChatPayGateway,
    order: dict[str, Any],
    *,
    lock_owner: str,
    attempts: int,
    raw_reason: str,
    is_zero_commission: bool = False,
) -> dict[str, Any]:
    """
    F06 / N04 / N06 统一自动解冻入口：
    1. 发起任何外部解冻请求前先原子校验租约仍有效且订单未进入终态（N06，杜绝旧线程发多余资金请求）；
    2. 持久化解冻单号 unfreeze_out_order_no；
    3. 严格通过 _evaluate_unfreeze_response 判断受理态(UNFREEZING)与确认终态(FAILED_CLOSED/UNFREEZED)。
    """
    if not _lease_still_valid(db, order_id=order["id"], lock_owner=lock_owner):
        return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}

    unfreeze_out_no = order.get("unfreeze_out_order_no") or f"UF_{order['out_trade_no']}"
    if not order.get("unfreeze_out_order_no"):
        ok_save = _guarded_update_order(
            db,
            order_id=order["id"],
            lock_owner=lock_owner,
            sql_set="unfreeze_out_order_no = ?, unfreeze_is_zero_commission = ?, updated_at = ?",
            params=(unfreeze_out_no, 1 if is_zero_commission else 0, utc_now_iso()),
        )
        if not ok_save:
            return {"split_status": "STALE_LEASE", "stale_lease": True, "unfreezed": False}
        order["unfreeze_out_order_no"] = unfreeze_out_no

    try:
        uf_res = pay_gateway.unfreeze_order(
            transaction_id=order["transaction_id"],
            out_order_no=unfreeze_out_no,
            description=(
                "无分账金额，自动解冻剩余资金"
                if is_zero_commission
                else f"分账失败自动解冻({order['out_trade_no'][-12:]})"
            ),
        )
    except WeChatPayError as exc:
        uf_res = PayResult(
            http_status=exc.status_code or 503,
            raw_body=exc.raw_body or str(exc),
            data={"code": "NETWORK_ERROR", "message": str(exc)},
        )

    _log_split_action(
        db,
        order_id=order["id"],
        out_trade_no=order["out_trade_no"],
        out_order_no=unfreeze_out_no,
        action="UNFREEZE",
        result=uf_res,
    )
    return _evaluate_unfreeze_response(
        db,
        order,
        uf_res,
        unfreeze_out_no=unfreeze_out_no,
        merchant_id=pay_gateway.settings.wxpay_mchid or ("1600001234" if pay_gateway.settings.mock_mode else ""),
        lock_owner=lock_owner,
        attempts=attempts,
        raw_reason=raw_reason,
        is_zero_commission=is_zero_commission,
    )


def _evaluate_split_response(
    db: Database,
    pay_gateway: WeChatPayGateway,
    order: dict[str, Any],
    res: PayResult,
    attempts: int,
    *,
    lock_owner: str,
    from_query: bool = False,
) -> dict[str, Any]:
    now = utc_now_iso()
    order_id = order["id"]
    data = res.data or {}

    if res.http_status in (200, 201):
        if not _guarded_update_order(db, order_id=order_id, lock_owner=lock_owner,
                sql_set="split_missing_count=0, split_missing_since=NULL",
                params=()):
            return {"split_status": "STALE_LEASE", "stale_lease": True}
        # N05 修复：transaction_id 与 out_order_no 必须【存在且匹配】，缺失直接拒绝！
        resp_tx = str(data.get("transaction_id") or "").strip()
        resp_out_no = str(data.get("out_order_no") or "").strip()
        if (
            not resp_tx
            or resp_tx != order["transaction_id"]
            or not resp_out_no
            or resp_out_no != order["out_order_no"]
        ):
            mismatch = f"SPLIT_RESULT_MISMATCH: tx={resp_tx or '<missing>'} out_order_no={resp_out_no or '<missing>'}"
            updated = _guarded_update_order(
                db,
                order_id=order_id,
                lock_owner=lock_owner,
                sql_set="""
                    split_status = 'PROCESSING',
                    split_attempts = ?,
                    split_fail_reason = ?,
                    next_split_at = ?,
                    updated_at = ?
                """,
                params=(attempts, mismatch[:300], _next_retry_iso(attempts), now),
            )
            if not updated:
                return {"split_status": "STALE_LEASE", "stale_lease": True}
            return {"split_status": "PROCESSING", "raw_reason": mismatch, "reason": translate_wx_split_error(mismatch)}

        if not _guarded_update_order(db, order_id=order_id, lock_owner=lock_owner,
                sql_set="split_replay_eligible=0", params=()):
            return {"split_status": "STALE_LEASE", "stale_lease": True}
        wx_order_id = data.get("order_id", order.get("wx_split_order_id", ""))
        state = str(data.get("state") or "").upper()
        receivers = data.get("receivers") or []

        if state == "FINISHED":
            matched_receiver = None
            for r in receivers:
                if not isinstance(r, dict):
                    continue
                r_type = str(r.get("type") or "")
                r_account = str(r.get("account") or "")
                r_amount = r.get("amount")
                if (
                    r_type == "PERSONAL_OPENID"
                    and r_account == order["distributor_openid"]
                    and type(r_amount) is int
                    and r_amount == int(order["commission_fen"])
                ):
                    matched_receiver = r
                    break

            if not matched_receiver:
                mismatch = (
                    f"SPLIT_RESULT_MISMATCH: 未找到匹配的个人分账明细(account={order['distributor_openid']}, amount={order['commission_fen']})"
                )
                updated = _guarded_update_order(
                    db,
                    order_id=order_id,
                    lock_owner=lock_owner,
                    sql_set="""
                        split_status = 'PROCESSING',
                        wx_split_order_id = ?,
                        split_attempts = ?,
                        split_fail_reason = ?,
                        next_split_at = ?,
                        updated_at = ?
                    """,
                    params=(wx_order_id, attempts, mismatch[:300], _next_retry_iso(attempts), now),
                )
                if not updated:
                    return {"split_status": "STALE_LEASE", "stale_lease": True}
                return {"split_status": "PROCESSING", "raw_reason": mismatch, "reason": translate_wx_split_error(mismatch)}

            rec_result = str(matched_receiver.get("result") or "").upper()
            fail_reason = str(matched_receiver.get("fail_reason") or "")

            if rec_result == "SUCCESS":
                updated = _guarded_update_order(
                    db,
                    order_id=order_id,
                    lock_owner=lock_owner,
                    sql_set="""
                        split_status = 'SUCCESS',
                        wx_split_order_id = ?,
                        split_attempts = ?,
                        split_fail_reason = '',
                        split_finished_at = ?,
                        next_split_at = NULL,
                        updated_at = ?
                    """,
                    params=(wx_order_id, attempts, now, now),
                )
                if not updated:
                    return {"split_status": "STALE_LEASE", "stale_lease": True}
                return {"split_status": "SUCCESS", "wx_split_order_id": wx_order_id}

            if rec_result == "CLOSED":
                raw_reason = fail_reason or "RECEIVER_CLOSED"
                updated = _guarded_update_order(
                    db,
                    order_id=order_id,
                    lock_owner=lock_owner,
                    sql_set="""
                        split_status = 'FAILED_CLOSED',
                        wx_split_order_id = ?,
                        split_attempts = ?,
                        split_fail_reason = ?,
                        next_split_at = NULL,
                        updated_at = ?
                    """,
                    params=(wx_order_id, attempts, raw_reason[:300], now),
                )
                if not updated:
                    return {"split_status": "STALE_LEASE", "stale_lease": True}
                return {
                    "split_status": "FAILED_CLOSED",
                    "terminal": True,
                    "raw_reason": raw_reason,
                    "reason": f"{translate_wx_split_error(raw_reason)}；资金已随微信终态解冻退回商户余额，不可原单重分，请人工核对补发",
                }

        next_at = _next_retry_iso(attempts)
        updated = _guarded_update_order(
            db,
            order_id=order_id,
            lock_owner=lock_owner,
            sql_set="""
                split_status = 'PROCESSING',
                wx_split_order_id = ?,
                split_attempts = ?,
                next_split_at = ?,
                updated_at = ?
            """,
            params=(wx_order_id, attempts, next_at, now),
        )
        if not updated:
            return {"split_status": "STALE_LEASE", "stale_lease": True}
        return {"split_status": "PROCESSING", "next_split_at": next_at}

    err_code = str(data.get("code", "")).upper()
    err_msg = str(data.get("message") or data.get("raw") or res.raw_body)
    raw_combined = f"{err_code}: {err_msg}" if err_code else err_msg
    readable_reason = translate_wx_split_error(raw_combined)

    is_retryable = (
        res.http_status >= 500
        or res.http_status == 429
        or err_code in RETRYABLE_ERROR_CODES
        or "订单处理中" in err_msg
        or "结算" in err_msg
        or "稍后重试" in err_msg
    )

    if from_query:
        # Require successive documented no-record responses, separated by at least
        # one minute, before retrying the SAME split ID. Any unknown response breaks the sequence.
        missing = bool(order.get("split_replay_eligible")) and res.http_status == 404 and err_code in ORDER_NOT_EXIST_CODES
        count = int(order.get("split_missing_count") or 0) + 1 if missing else 0
        since = (order.get("split_missing_since") or now) if missing else None
        retry_same = count >= 3 and (datetime.fromisoformat(now) - datetime.fromisoformat(since)).total_seconds() >= 60
        if not _guarded_update_order(db, order_id=order_id, lock_owner=lock_owner,
                sql_set="split_missing_count=?, split_missing_since=?",
                params=(0 if retry_same else count, None if retry_same else since)):
            return {"split_status": "STALE_LEASE", "stale_lease": True}
        if retry_same:
            next_at = _next_retry_iso(attempts)
            if not _guarded_update_order(db, order_id=order_id, lock_owner=lock_owner,
                    sql_set="split_status='PENDING', split_fail_reason='RECONCILE_ORIGINAL_ID', next_split_at=?, updated_at=?",
                    params=(next_at, now)):
                return {"split_status": "STALE_LEASE", "stale_lease": True}
            return {"split_status": "PENDING", "retryable": True, "next_split_at": next_at}

    # A failed lookup says nothing about the original transfer. Uncertain
    # submissions also retain the SAME idempotency key across retries; never
    # unlock or suggest another payout solely because a counter ran out.
    if from_query or is_retryable or order.get("split_fail_reason") == "RECONCILE_ORIGINAL_ID":
        next_at = _next_retry_iso(attempts)
        target_status = "PROCESSING" if (from_query or order.get("split_fail_reason") == "RECONCILE_ORIGINAL_ID" or res.http_status >= 500 or err_code in {"PROCESSING", "SYSTEM_ERROR", "NETWORK_ERROR"}) else "PENDING"
        if target_status == "PROCESSING" and not from_query:
            if not _guarded_update_order(db, order_id=order_id, lock_owner=lock_owner,
                    sql_set="split_replay_eligible=1", params=()):
                return {"split_status": "STALE_LEASE", "stale_lease": True}

        updated = _guarded_update_order(
            db,
            order_id=order_id,
            lock_owner=lock_owner,
            sql_set="""
                split_status = ?,
                split_attempts = ?,
                split_fail_reason = ?,
                next_split_at = ?,
                updated_at = ?
            """,
            params=(target_status, attempts, raw_combined[:300], next_at, now),
        )
        if not updated:
            return {"split_status": "STALE_LEASE", "stale_lease": True}
        return {
            "split_status": target_status,
            "retryable": True,
            "raw_reason": raw_combined,
            "reason": readable_reason,
            "next_split_at": next_at,
        }

    # 永久性分账拒绝 -> 校验租约仍有效后再触发自动解冻（N06 + N04）
    return _try_auto_unfreeze_on_permanent_failure(
        db,
        pay_gateway,
        order,
        lock_owner=lock_owner,
        attempts=attempts,
        raw_reason=raw_combined,
        is_zero_commission=False,
    )


def _acquire_split_lock(db: Database, out_trade_no: str) -> tuple[dict[str, Any] | None, str]:
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = now_dt.isoformat()
    lock_until = (now_dt + timedelta(seconds=SPLIT_LOCK_SECONDS)).isoformat()
    lock_owner = secrets.token_hex(12)

    with db.session(immediate=True) as conn:
        updated = conn.execute(
            """
            UPDATE orders
            SET split_lock_until = ?, split_lock_owner = ?, updated_at = ?
            WHERE out_trade_no = ?
              AND (split_lock_until IS NULL OR split_lock_until <= ?)
            """,
            (lock_until, lock_owner, now_iso, out_trade_no, now_iso),
        )
        if updated.rowcount == 0:
            return None, ""
        row = conn.execute("SELECT * FROM orders WHERE out_trade_no = ?", (out_trade_no,)).fetchone()
        return (dict(row) if row else None), lock_owner


def _release_split_lock(db: Database, out_trade_no: str, lock_owner: str) -> None:
    if not lock_owner:
        return
    with db.session() as conn:
        conn.execute(
            "UPDATE orders SET split_lock_until = NULL, split_lock_owner = '' WHERE out_trade_no = ? AND split_lock_owner = ?",
            (out_trade_no, lock_owner),
        )


def process_order_split(
    db: Database,
    pay_gateway: WeChatPayGateway,
    out_trade_no: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """对单笔已支付的分账订单执行分账/查单/独立解冻状态机确认。"""
    with db.session() as conn:
        exists = conn.execute("SELECT id FROM orders WHERE out_trade_no = ?", (out_trade_no,)).fetchone()
        if not exists:
            return {"ok": False, "reason": "订单不存在"}

    order, lock_owner = _acquire_split_lock(db, out_trade_no)
    if not order:
        return {"ok": False, "locked": True, "reason": "该订单正在分账处理中，请稍后刷新"}

    try:
        if order["pay_status"] != "PAID":
            return {"ok": False, "reason": f"订单状态为 {order['pay_status']}，不可分账"}
        if not order["profit_sharing_enabled"]:
            return {"ok": False, "reason": "非分账订单"}
        if order["split_status"] in ("SUCCESS", "UNFREEZED"):
            return {"ok": True, "split_status": order["split_status"], "already_done": True}
        if order["split_status"] == "FAILED_CLOSED":
            return {
                "ok": False,
                "terminal": True,
                "split_status": "FAILED_CLOSED",
                "reason": translate_wx_split_error(order["split_fail_reason"])
                or "微信已终态关闭该分账单且资金已解冻退回商户，无法原单重分，请线下补发",
            }
        if not order["transaction_id"]:
            return {"ok": False, "reason": "缺少微信支付订单号 transaction_id"}

        out_order_no = order["out_order_no"] or f"PS_{order['out_trade_no']}"
        if not order["out_order_no"]:
            with db.session() as conn:
                conn.execute(
                    "UPDATE orders SET out_order_no = ?, updated_at = ? WHERE id = ? AND split_lock_owner = ?",
                    (out_order_no, utc_now_iso(), order["id"], lock_owner),
                )
            order["out_order_no"] = out_order_no

        attempts = int(order["split_attempts"]) + 1

        # 情况 0 (N04 修复)：处于 UNFREEZING 解冻受理中 -> 查询解冻单终态（绝不再发个人分账）
        if order["split_status"] == "UNFREEZING":
            unfreeze_out_no = order.get("unfreeze_out_order_no") or f"UF_{order['out_trade_no']}"
            is_zero = bool(order.get("unfreeze_is_zero_commission"))
            if pay_gateway.settings.mock_mode and hasattr(pay_gateway, "register_mock_expected"):
                pay_gateway.register_mock_expected(
                    out_order_no=unfreeze_out_no,
                    transaction_id=order["transaction_id"],
                    receiver_type="MERCHANT_ID",
                    account=pay_gateway.settings.wxpay_mchid or "1600001234",
                    amount=0,
                )
            try:
                qres = pay_gateway.query_profitsharing(
                    transaction_id=order["transaction_id"],
                    out_order_no=unfreeze_out_no,
                )
            except WeChatPayError as exc:
                qres = PayResult(
                    http_status=exc.status_code or 503,
                    raw_body=exc.raw_body or str(exc),
                    data={"code": "NETWORK_ERROR", "message": str(exc)},
                )
            _log_split_action(
                db,
                order_id=order["id"],
                out_trade_no=order["out_trade_no"],
                out_order_no=unfreeze_out_no,
                action="UNFREEZE_QUERY",
                result=qres,
            )
            outcome = _evaluate_unfreeze_response(
                db,
                order,
                qres,
                unfreeze_out_no=unfreeze_out_no,
                merchant_id=pay_gateway.settings.wxpay_mchid or ("1600001234" if pay_gateway.settings.mock_mode else ""),
                lock_owner=lock_owner,
                attempts=attempts,
                raw_reason=order.get("split_fail_reason") or "",
                is_zero_commission=is_zero,
            )
            return {"ok": bool(outcome.get("unfreezed")), **outcome}

        # 情况 0b：之前解冻遇网络失败留在 FAILED（定时调度触发，非 force） -> 重试解冻
        if order["split_status"] == "FAILED":
            outcome = _try_auto_unfreeze_on_permanent_failure(
                db,
                pay_gateway,
                order,
                lock_owner=lock_owner,
                attempts=attempts,
                raw_reason=order["split_fail_reason"] or "PERMANENT_SPLIT_FAILURE",
                is_zero_commission=bool(order.get("unfreeze_is_zero_commission")),
            )
            return {"ok": bool(outcome.get("unfreezed")), **outcome}

        # 情况 1：PROCESSING -> 查询个人分账单终态
        if order["split_status"] == "PROCESSING":
            # N12 修复：MOCK 模式下补齐分账查询的五要素期望契约，不影响真实 SDK 签名
            if pay_gateway.settings.mock_mode and hasattr(pay_gateway, "register_mock_expected"):
                pay_gateway.register_mock_expected(
                    out_order_no=out_order_no,
                    transaction_id=order["transaction_id"],
                    receiver_type="PERSONAL_OPENID",
                    account=order["distributor_openid"],
                    amount=int(order["commission_fen"]),
                )
            try:
                res = pay_gateway.query_profitsharing(
                    transaction_id=order["transaction_id"],
                    out_order_no=out_order_no,
                )
            except WeChatPayError as exc:
                res = PayResult(
                    http_status=exc.status_code or 503,
                    raw_body=exc.raw_body or str(exc),
                    data={"code": "NETWORK_ERROR", "message": str(exc)},
                )
            _log_split_action(
                db,
                order_id=order["id"],
                out_trade_no=order["out_trade_no"],
                out_order_no=out_order_no,
                action="QUERY",
                result=res,
            )
            outcome = _evaluate_split_response(
                db, pay_gateway, order, res, attempts, lock_owner=lock_owner, from_query=True
            )
            return {"ok": outcome.get("split_status") in ("SUCCESS", "PROCESSING"), **outcome}

        # 情况 2：佣金为 0 或无分销员 -> 走独立解冻状态机（N04 修复：不再直接把 200+PROCESSING 写成 UNFREEZED）
        if int(order["commission_fen"]) <= 0 or not order["distributor_openid"]:
            outcome = _try_auto_unfreeze_on_permanent_failure(
                db,
                pay_gateway,
                order,
                lock_owner=lock_owner,
                attempts=attempts,
                raw_reason="",
                is_zero_commission=True,
            )
            return {"ok": outcome.get("split_status") in ("UNFREEZED", "UNFREEZING"), **outcome}

        # 情况 2b (F26)：本地二次硬守卫 30% 上限
        max_allowed = compute_commission_fen(int(order["amount_fen"]), 3000)
        if int(order["commission_fen"]) > max_allowed:
            raw_reason = (
                f"COMMISSION_EXCEEDS_30_PERCENT_LIMIT: commission={order['commission_fen']} > max_30pct={max_allowed}"
            )
            logger.error("本地拦截超30%%上限的分账订单: out_trade_no=%s %s", out_trade_no, raw_reason)
            outcome = _try_auto_unfreeze_on_permanent_failure(
                db,
                pay_gateway,
                order,
                lock_owner=lock_owner,
                attempts=attempts,
                raw_reason=raw_reason,
                is_zero_commission=False,
            )
            return {"ok": False, **outcome}

        # 情况 3：发起正式个人分账
        with db.session() as conn:
            dist = conn.execute(
                "SELECT real_name FROM distributors WHERE openid = ?",
                (order["distributor_openid"],),
            ).fetchone()
        real_name = dist["real_name"] if dist else ""

        try:
            res = pay_gateway.request_profitsharing(
                transaction_id=order["transaction_id"],
                out_order_no=out_order_no,
                receiver_openid=order["distributor_openid"],
                amount_fen=int(order["commission_fen"]),
                description=f"推广码{order['promo_code']}分销佣金",
                real_name=real_name or None,
            )
        except WeChatPayError as exc:
            res = PayResult(
                http_status=exc.status_code or 503,
                raw_body=exc.raw_body or str(exc),
                data={"code": "NETWORK_ERROR", "message": str(exc)},
            )

        _log_split_action(
            db,
            order_id=order["id"],
            out_trade_no=order["out_trade_no"],
            out_order_no=out_order_no,
            action="REQUEST",
            result=res,
        )
        outcome = _evaluate_split_response(
            db, pay_gateway, order, res, attempts, lock_owner=lock_owner, from_query=False
        )
        return {"ok": outcome.get("split_status") in ("SUCCESS", "PROCESSING"), **outcome}
    finally:
        _release_split_lock(db, out_trade_no, lock_owner)


def process_due_splits(db: Database, pay_gateway: WeChatPayGateway, limit: int = 20) -> list[dict[str, Any]]:
    now = utc_now_iso()
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT out_trade_no FROM orders
            WHERE pay_status = 'PAID'
              AND profit_sharing_enabled = 1
              AND (
                    split_status IN ('PENDING', 'PROCESSING', 'UNFREEZING')
                    OR (split_status = 'FAILED' AND next_split_at IS NOT NULL)
                  )
              AND (next_split_at IS NULL OR next_split_at <= ?)
              AND (split_lock_until IS NULL OR split_lock_until <= ?)
            ORDER BY COALESCE(next_split_at, paid_at, created_at) ASC, id ASC
            LIMIT ?
            """,
            (now, now, limit),
        ).fetchall()

    results = []
    for r in rows:
        try:
            outcome = process_order_split(db, pay_gateway, r["out_trade_no"])
            results.append({"out_trade_no": r["out_trade_no"], **outcome})
        except Exception as exc:
            logger.exception("处理订单分账异常 %s", r["out_trade_no"])
            results.append({"out_trade_no": r["out_trade_no"], "ok": False, "reason": str(exc)})
    return results


def _mark_sync_backoff(db: Database, out_trade_no: str, current_attempts: int) -> str:
    next_attempts = current_attempts + 1
    next_at = _next_retry_iso(next_attempts)
    with db.session() as conn:
        conn.execute(
            """
            UPDATE orders
            SET sync_attempts = ?, next_sync_at = ?, updated_at = ?
            WHERE out_trade_no = ? AND pay_status = 'UNPAID'
            """,
            (next_attempts, next_at, utc_now_iso(), out_trade_no),
        )
    return next_at


def sync_and_close_expired_orders(
    db: Database,
    pay_gateway: WeChatPayGateway,
    settings: Settings,
    on_paid_recovered: Callable[[str, str, str | None], tuple[dict[str, Any] | None, bool]] | None = None,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now = utc_now_iso()
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM orders
            WHERE pay_status = 'UNPAID'
              AND order_expires_at IS NOT NULL
              AND order_expires_at <= ?
              AND (next_sync_at IS NULL OR next_sync_at <= ?)
            ORDER BY COALESCE(next_sync_at, order_expires_at) ASC, id ASC
            LIMIT ?
            """,
            (now, now, limit),
        ).fetchall()

    actions: list[dict[str, Any]] = []
    recovered_orders: list[dict[str, Any]] = []

    for r in rows:
        order = dict(r)
        out_trade_no = order["out_trade_no"]
        attempts = int(order.get("sync_attempts") or 0)
        try:
            qres = pay_gateway.query_order(out_trade_no=out_trade_no)
            data = qres.data or {}
            trade_state = str(data.get("trade_state", "")).upper()
            err_code = str(data.get("code", "")).upper()

            if qres.http_status == 200 and trade_state == "SUCCESS":
                ok, reason, tx_id, paid_at_iso = verify_wx_paid_payload(order, data, settings)
                if ok:
                    if on_paid_recovered:
                        order_obj, newly_paid = on_paid_recovered(out_trade_no, tx_id, paid_at_iso)
                        if order_obj and newly_paid:
                            recovered_orders.append(order_obj)
                    actions.append({"out_trade_no": out_trade_no, "action": "RECOVERED_PAID"})
                else:
                    logger.error(
                        "补单业务校验不通过，严禁误关单，已退避等待人工核查 | out_trade_no=%s reason=%s",
                        out_trade_no,
                        reason,
                    )
                    _mark_sync_backoff(db, out_trade_no, attempts)
                    actions.append({"out_trade_no": out_trade_no, "action": "SKIPPED_VALIDATION_FAILED", "reason": reason})
                continue

            can_close = (
                (qres.http_status == 200 and trade_state in CLOSABLE_TRADE_STATES)
                or (qres.http_status == 404 and err_code in ORDER_NOT_EXIST_CODES)
            )
            if not can_close:
                _mark_sync_backoff(db, out_trade_no, attempts)
                actions.append({
                    "out_trade_no": out_trade_no,
                    "action": "SKIPPED_RETRY",
                    "http_status": qres.http_status,
                    "trade_state": trade_state or err_code,
                })
                continue

            if qres.http_status == 200 and trade_state == "NOTPAY":
                try:
                    close_res = pay_gateway.close_order(out_trade_no=out_trade_no)
                except WeChatPayError as close_exc:
                    logger.warning("调用微信关单异常，跳过并退避 %s: %s", out_trade_no, close_exc)
                    _mark_sync_backoff(db, out_trade_no, attempts)
                    actions.append({"out_trade_no": out_trade_no, "action": "SKIPPED_CLOSE_ERROR"})
                    continue
                if close_res.http_status not in (200, 204):
                    logger.warning(
                        "微信关单被拒(可能用户刚付款 ORDERPAID)，跳过并退避 | out_trade_no=%s http=%s",
                        out_trade_no,
                        close_res.http_status,
                    )
                    _mark_sync_backoff(db, out_trade_no, attempts)
                    actions.append({
                        "out_trade_no": out_trade_no,
                        "action": "SKIPPED_CLOSE_REJECTED",
                        "http_status": close_res.http_status,
                    })
                    continue

            with db.session() as conn:
                conn.execute(
                    """
                    UPDATE orders
                    SET pay_status = 'CLOSED',
                        split_status = 'NONE',
                        next_split_at = NULL,
                        next_sync_at = NULL,
                        updated_at = ?
                    WHERE out_trade_no = ? AND pay_status = 'UNPAID'
                    """,
                    (utc_now_iso(), out_trade_no),
                )
            actions.append({"out_trade_no": out_trade_no, "action": "AUTO_CLOSED"})
        except Exception as exc:
            logger.warning("扫描过期订单异常(跳过并退避) %s: %s", out_trade_no, exc)
            _mark_sync_backoff(db, out_trade_no, attempts)
            actions.append({"out_trade_no": out_trade_no, "action": "SKIPPED_EXCEPTION", "reason": str(exc)})

    return actions, recovered_orders


async def run_split_scheduler(
    db: Database,
    pay_gateway: WeChatPayGateway,
    settings: Settings,
    stop_event: asyncio.Event,
    on_paid_recovered: Callable[[str, str, str | None], tuple[dict[str, Any] | None, bool]] | None = None,
    on_post_paid_async: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    on_retry_shipping_async: Callable[[], Awaitable[int]] | None = None,
) -> None:
    interval = 3 if settings.mock_mode else 15
    while not stop_event.is_set():
        try:
            split_results = await asyncio.to_thread(process_due_splits, db, pay_gateway)
            if split_results:
                logger.info("自动分账扫描完成: %s", split_results)

            expired_actions, recovered_orders = await asyncio.to_thread(
                sync_and_close_expired_orders, db, pay_gateway, settings, on_paid_recovered
            )
            if expired_actions:
                logger.info("超时订单扫描完成: %s", expired_actions)
            if recovered_orders and on_post_paid_async:
                for order_obj in recovered_orders:
                    await on_post_paid_async(order_obj)

            if on_retry_shipping_async:
                uploaded_cnt = await on_retry_shipping_async()
                if uploaded_cnt:
                    logger.info("自动补报微信小程序发货信息成功: %d 笔", uploaded_cnt)
        except Exception:
            logger.exception("后台调度异常")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
