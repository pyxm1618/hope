"""Read-only-to-finance reconciliation. A reviewed statement is evidence, not a payment callback."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .clock import BJ_TZ, Clock
from .pg import PgDatabase
from . import unfreeze_evidence

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 8000

TX_HEADER = (
    "交易时间 公众账号ID 商户号 特约商户号 设备号 微信订单号 商户订单号 用户标识 交易类型 交易状态 "
    "付款银行 货币种类 应结订单金额 代金券金额 微信退款单号 商户退款单号 退款金额 充值券退款金额 "
    "退款类型 退款状态 商品名称 商户数据包 手续费 费率 订单金额 申请退款金额 费率备注"
).split()
TX_SUMMARY = "总交易单数 应结订单总金额 退款总金额 充值券退款总金额 手续费总金额 订单总金额 申请退款总金额".split()
SPLIT_HEADER = (
    "商户号 AppID 账日 动账时间 类型 微信订单号 商户分账单号 微信分账单号 分账明细单号 "
    "接收方类型 接收方账号 金额（元）"
).split()
SPLIT_SUMMARY = ["总记录数", "总分账（元）", "总回退（元）"]

ID = re.compile(r"[A-Za-z0-9_@|.*-]{1,96}\Z")
MONEY = re.compile(r"-?\d{1,12}\.\d{2}\Z", flags=re.ASCII)


class BillError(ValueError):
    """Safe, constant diagnostics. Never echo CSV values or lines."""


@dataclass(frozen=True)
class ParsedBill:
    file_digest: str
    content_digest: str
    format: str
    rows: list[dict[str, Any]]
    ignored_app_rows: int
    totals_fen: dict[str, int]


def _field(value: str) -> str:
    return value.removeprefix("`")


def _identifier(value: str) -> str:
    if not ID.fullmatch(value) or value == "0":
        raise BillError("账单编号缺失或格式无法核验")
    return value


def _receiver(value: str) -> str:
    return hashlib.sha256(_identifier(value).encode("ascii")).hexdigest()


def _fen(value: str) -> int:
    if not MONEY.fullmatch(value) or value.startswith("-"):
        raise BillError("金额必须是元，精确到两位小数")
    return int(value.replace(".", ""))


def _fee_millifen(value: str) -> int:
    """Compare signed WeChat fees in 1/1000 fen without rounding individual rows."""
    if MONEY.fullmatch(value):
        return int(value.replace(".", "")) * 1000
    if not re.fullmatch(r"-?[0-9]{1,12}\.[0-9]{5}", value):
        raise BillError("手续费须为元，精确到两位或五位小数")
    return int(value.replace(".", ""))


def _when(value: str, day: date) -> str:
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise BillError("账单时间格式不正确") from exc
    if len(value) != 19 or value[10] != " " or stamp.tzinfo is not None or stamp.date() != day:
        raise BillError("账单含有不属于选定北京时间账日的记录")
    return stamp.replace(tzinfo=BJ_TZ).isoformat()


def _read(raw: bytes, header: list[str], summary: list[str], *, workbook_integer: bool = False) -> tuple[list[list[str]], list[str]]:
    if not raw or len(raw) > MAX_BYTES:
        raise BillError("账单为空或超过大小上限")
    try:
        value = raw.decode("utf-8-sig")
        if "\x00" in value:
            raise BillError("账单不是支持的文本文件")
        lines = list(csv.reader(io.StringIO(value, newline=""), strict=True))
    except (UnicodeError, csv.Error) as exc:
        raise BillError("账单须为未压缩的 UTF-8 CSV 文本") from exc
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) < 3 or lines[0] != header or lines[-2] != summary:
        raise BillError("账单标题或汇总与选定格式不符")
    if len(lines) - 3 > MAX_ROWS or any(len(x) != len(header) for x in lines[1:-2]):
        raise BillError("账单明细列数或记录数超出支持范围")
    if len(lines[-1]) != len(summary):
        raise BillError("账单缺少完整汇总")
    rows = [[_field(cell) for cell in row] for row in lines[1:-2]]
    ending = [_field(cell) for cell in lines[-1]]
    count = ending[0]
    if workbook_integer and re.fullmatch(r"[0-9]{1,8}\.0{1,2}", count):
        count = count.split(".",1)[0]
    if not re.fullmatch(r"[0-9]{1,8}", count) or int(count) != len(rows):
        raise BillError("账单详单数量与汇总不一致")
    return rows, ending[1:]


def parse_bill(raw: bytes, bill_kind: str, day: date, mchid: str, appid: str) -> ParsedBill:
    rows: list[dict[str, Any]] = []
    totals: dict[str, int] = {}
    ignored = 0
    if bill_kind == "TRANSACTION":
        details, supplied = _read(raw, TX_HEADER, TX_SUMMARY)
        check = [0] * 6
        for record in details:
            entry = dict(zip(TX_HEADER, record, strict=True))
            when = _when(entry["交易时间"], day)
            if entry["商户号"] != mchid or entry["特约商户号"] != "0":
                raise BillError("须使用当前普通商户的交易账单")
            amounts = [_fee_millifen(entry[k]) if k == "手续费" else _fen(entry[k]) for k in (
                "应结订单金额", "退款金额", "充值券退款金额", "手续费", "订单金额", "申请退款金额")]
            check = [a + b for a, b in zip(check, amounts, strict=True)]
            if entry["公众账号ID"] != appid:
                ignored += 1
                continue
            if entry["货币种类"] != "CNY":
                raise BillError("暂只支持人民币账单")
            info = {
                "at": when,
                "trade_no": _identifier(entry["商户订单号"]),
                "transaction_id": _identifier(entry["微信订单号"]),
            }
            status = entry["交易状态"]
            if status == "SUCCESS":
                if amounts[4] <= 0 or amounts[5] or amounts[1]:
                    raise BillError("交易账单的支付金额无效")
                rows.append(dict(info, kind="PAYMENT", key=info["trade_no"], amount_fen=amounts[4]))
            elif status in {"REFUND", "REVOKED"}:
                state = entry["退款状态"]
                if amounts[5] <= 0 or amounts[4] or state not in {"SUCCESS", "PROCESSING", "FAIL", "CHANGE"}:
                    raise BillError("退款或撤销账单的金额、状态无效")
                rows.append(dict(info, kind=status, key=_identifier(entry["商户退款单号"]),
                                 wx_refund_id=_identifier(entry["微信退款单号"]),
                                 amount_fen=amounts[5], state=state))
            else:
                raise BillError("当前 AppID 的账单含有未支持的交易状态")
        if check != [_fee_millifen(n) if i == 3 else _fen(n) for i, n in enumerate(supplied)]:
            raise BillError("账单金额与汇总不一致")
        totals = {
            "payment": sum(r["amount_fen"] for r in rows if r["kind"] == "PAYMENT"),
            "refund_requested": sum(r["amount_fen"] for r in rows if r["kind"] in {"REFUND", "REVOKED"}),
        }
        fmt = "wechat_transaction_all"
    elif bill_kind == "SPLIT":
        from .bill_official_split import HEADER, parse_official_split
        try:
            header = next(csv.reader(io.StringIO(raw[:4096].decode("utf-8-sig", errors="replace"))), [])
        except csv.Error:
            header = []
        if header == HEADER:
            return parse_official_split(raw, day, mchid, appid)
        details, supplied = _read(raw, SPLIT_HEADER, SPLIT_SUMMARY)
        totals = {"split": 0, "split_return": 0}
        for record in details:
            (row_mch, row_app, row_day, when, kind, wx_tx, out_order, wx_order, detail_id,
             receiver_type, receiver_account, amount) = record
            if (row_mch, row_app, row_day) != (mchid, appid, day.isoformat()):
                raise BillError("分账记录与当前商户、应用或账日不符")
            if kind not in {"SPLIT", "SPLIT_RETURN"} or receiver_type not in {"PERSONAL_OPENID", "MERCHANT_ID"}:
                raise BillError("分账记录类型或接收方类型无效")
            fen = _fen(amount)
            if fen <= 0:
                raise BillError("分账金额必须为正")
            totals[kind.lower()] += fen
            key = _identifier(detail_id)
            rows.append({"kind": kind, "key": key, "at": _when(when, day), "transaction_id": _identifier(wx_tx),
                         "out_order_no": _identifier(out_order), "wx_order_id": _identifier(wx_order),
                         "receiver_type": receiver_type, "receiver_digest": _receiver(receiver_account), "amount_fen": fen})
        if list(totals.values()) != [_fen(n) for n in supplied]:
            raise BillError("分账金额与汇总不一致")
        fmt = "split_review_v1"
    else:
        raise BillError("不支持的账单类型")

    rows.sort(key=lambda r: (r["kind"], r["key"]))
    if len({(r["kind"], r["key"]) for r in rows}) != len(rows):
        raise BillError("账单含有重复明细编号，须复核后整单导入")
    # The exact digest binds preview/commit. Canonical digest treats harmless order/BOM differences as a repeat.
    digest = hashlib.sha256(json.dumps(
        [fmt, mchid, appid, day.isoformat(), ignored, rows], ensure_ascii=True, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    return ParsedBill(hashlib.sha256(raw).hexdigest(), digest, fmt, rows, ignored, totals)

def _scope(cfg: Any, clock: Clock, day: date) -> tuple[str, str]:
    if day >= clock.now_utc().astimezone(BJ_TZ).date():
        raise HTTPException(400, "请选择已结束的北京时间账日")
    return cfg.wxpay_mchid, cfg.wx_appid


def _day_of(stamp: datetime | None) -> date | None:
    return stamp.astimezone(BJ_TZ).date() if stamp else None


def _detect(conn: Any, kind: str, day: date, mchid: str, appid: str,
            rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Compare both directions, using original business keys, not event days for joins."""
    start = datetime.combine(day, time.min, tzinfo=BJ_TZ)
    end = start + timedelta(days=1)
    txn_ids = [r["transaction_id"] for r in rows]
    result: dict[tuple[str, str, str], dict[str, Any]] = {}

    def add(event: str, key: str, reason: str, **evidence: Any) -> None:
        alert_key = (event, key, reason)
        if reason == "AMOUNT_MISMATCH":
            # One split row can disagree on both gross order amount and actual
            # receiver amount. Keep both sets of evidence under the stable key.
            result.setdefault(alert_key, {}).update(evidence)
        else:
            result[alert_key] = evidence

    if kind == "TRANSACTION":
        orders = conn.execute("""
            SELECT out_trade_no, transaction_id, CASE WHEN NOT historical_payment_clock_review THEN paid_at END AS paid_at, pay_status, amount_fen, payer_total_fen,
                   (channel_payment_verified OR pay_status IN ('PAID','REFUNDED')) AS paid_verified
            FROM orders WHERE payment_mchid=%s AND payment_appid=%s AND
              (out_trade_no=ANY(%s) OR transaction_id=ANY(%s) OR
               ((channel_payment_verified OR pay_status IN ('PAID','REFUNDED')) AND paid_at >= %s AND paid_at < %s))
            """, (mchid, appid, [r["trade_no"] for r in rows], txn_ids, start, end)).fetchall()
        refunds = conn.execute("""
            SELECT r.out_refund_no, r.wx_refund_id, r.requested_fen,
                   CASE WHEN r.status='MANUAL_COMPLETED' THEN r.overlapping_wx_refund_fen ELSE r.actual_refund_fen END AS actual_refund_fen,
                   r.requested_at, CASE WHEN r.overlapping_wx_seen_at IS NOT NULL THEN 'SUCCESS' ELSE r.status END AS status,
                   r.channel,COALESCE(r.overlapping_wx_seen_at,r.attribution_verified_at) AS attribution_verified_at, o.out_trade_no, o.transaction_id
            FROM refunds r JOIN orders o ON o.id=r.order_id
            WHERE o.payment_mchid=%s AND o.payment_appid=%s AND
                (r.out_refund_no=ANY(%s) OR r.wx_refund_id=ANY(%s) OR
                 (r.channel='WECHAT_API' AND (r.status IN ('SUCCESS','SHORT_REFUND_REVIEW') OR r.overlapping_wx_seen_at IS NOT NULL)
                     AND r.requested_at >= %s AND r.requested_at < %s))
            """, (mchid, appid, [r["key"] for r in rows if r["kind"] == "REFUND"],
                  [r["wx_refund_id"] for r in rows if r["kind"] == "REFUND"], start, end)).fetchall()
        order_map = {r["out_trade_no"]: r for r in orders}
        order_tx = {r["transaction_id"]: r for r in orders if r["transaction_id"]}
        refund_map = {r["out_refund_no"]: r for r in refunds}
        refund_wx = {r["wx_refund_id"]: r for r in refunds if r["wx_refund_id"]}
        seen_pay: set[str] = set()
        seen_refund: set[str] = set()
        for r in rows:
            event, key = r["kind"], r["key"]
            evidence = {"order_ref": r["trade_no"], "bill_amount_fen": r["amount_fen"]}
            if event == "REVOKED":
                add(event, key, "INSUFFICIENT_EVIDENCE", **evidence)
            elif event == "PAYMENT":
                local = order_map.get(key) or order_tx.get(r["transaction_id"])
                if not local:
                    add(event, key, "EXTERNAL_ONLY", **evidence)
                    continue
                seen_pay.add(local["out_trade_no"])
                if local["out_trade_no"] != key or (local["transaction_id"] and local["transaction_id"] != r["transaction_id"]):
                    add(event, key, "IDENTIFIER_MISMATCH", **evidence)
                if not local["paid_verified"] or not local["transaction_id"] or not local["paid_at"]:
                    add(event, key, "INSUFFICIENT_EVIDENCE", **evidence, local_state=local["pay_status"])
                else:
                    if local["amount_fen"] != r["amount_fen"]:
                        add(event, key, "AMOUNT_MISMATCH", **evidence, local_verified_fen=local["amount_fen"],
                            local_payer_fen=local["payer_total_fen"])
                    if _day_of(local["paid_at"]) != day:
                        add(event, key, "CROSS_DAY_PENDING", **evidence, local_day=_day_of(local["paid_at"]).isoformat())
            else:
                assert event == "REFUND"
                local = refund_map.get(key) or refund_wx.get(r["wx_refund_id"])
                if not local:
                    add(event, key, "EXTERNAL_ONLY", **evidence, bill_state=r["state"])
                    continue
                seen_refund.add(local["out_refund_no"])
                if (local["out_refund_no"] != key or local["out_trade_no"] != r["trade_no"]
                    or (local["transaction_id"] and local["transaction_id"] != r["transaction_id"])
                    or (local["wx_refund_id"] and local["wx_refund_id"] != r["wx_refund_id"])):
                    add(event, key, "IDENTIFIER_MISMATCH", **evidence)
                evidence.update(local_requested_fen=local["requested_fen"], local_verified_fen=local["actual_refund_fen"],
                                bill_state=r["state"], local_state=local["status"])
                if (local["requested_fen"] != r["amount_fen"] or
                    (local["actual_refund_fen"] is not None and local["actual_refund_fen"] != r["amount_fen"])):
                    add(event, key, "AMOUNT_MISMATCH", **evidence)
                if local["channel"] != "WECHAT_API" or not local["transaction_id"] or not local["wx_refund_id"] or (
                    local["status"] != "SUCCESS" or local["actual_refund_fen"] is None or
                    not local["attribution_verified_at"] or r["state"] in {"FAIL", "CHANGE"}
                ):
                    add(event, key, "INSUFFICIENT_EVIDENCE", **evidence)
        for o in orders:
            if (o["paid_verified"] and _day_of(o["paid_at"]) == day
                and o["out_trade_no"] not in seen_pay):
                add("PAYMENT", o["out_trade_no"], "LOCAL_ONLY", order_ref=o["out_trade_no"],
                    local_verified_fen=o["amount_fen"])
        candidates = {r["out_refund_no"]: r for r in refunds if r["channel"] == "WECHAT_API" and
                      r["status"] in {"SUCCESS", "SHORT_REFUND_REVIEW"} and _day_of(r["requested_at"]) == day
                      and r["out_refund_no"] not in seen_refund}
        other_refunds = conn.execute("""
            SELECT br.event_key FROM hope_bill_rows br JOIN hope_bill_imports b ON b.id=br.bill_id
            WHERE b.mchid=%s AND b.bill_day<>%s AND br.event_kind='REFUND' AND br.event_key=ANY(%s)
            """, (mchid, day, list(candidates))).fetchall() if candidates else []
        for other in other_refunds:
            candidates.pop(other["event_key"], None)
        for key, local in candidates.items():
            # The booking day is acceptance, not our request day or the successful payout day.
            add("REFUND", key, "CROSS_DAY_PENDING", order_ref=local["out_trade_no"],
                local_verified_fen=local["actual_refund_fen"])
    else:
        splits = conn.execute("""
            SELECT s.out_order_no, s.transaction_id, s.wx_order_id, s.wx_detail_id, s.receiver_type,
                   s.receiver_openid, s.amount_fen, s.status, s.channel_event_at, s.merchant_unfreeze_proofs,
                   s.unfreeze_out_order_no, s.unfreeze_executed, o.channel_payment_verified, o.out_trade_no, o.pay_status, o.amount_fen AS order_amount_fen
            FROM profit_sharing_intents s JOIN orders o ON o.id=s.order_id
            WHERE o.payment_mchid=%s AND o.payment_appid=%s AND
                (s.out_order_no=ANY(%s) OR s.wx_detail_id=ANY(%s) OR s.transaction_id=ANY(%s) OR
                 (s.status='SUCCESS' AND s.channel_event_at >= %s AND s.channel_event_at < %s))
            """, (mchid, appid, [r["out_order_no"] for r in rows], [r["key"] for r in rows], txn_ids,
                  start, end)).fetchall()
        by_out = {s["out_order_no"]: s for s in splits}
        by_detail = {s["wx_detail_id"]: s for s in splits if s["wx_detail_id"]}
        by_tx = {s["transaction_id"]: s for s in splits}
        seen: set[str] = set()
        for r in rows:
            event, key = r["kind"], r["key"]
            local = by_out.get(r["out_order_no"]) or by_detail.get(key) or by_tx.get(r["transaction_id"])
            evidence = {"bill_amount_fen": r["amount_fen"]}
            official = bool(r.get("official_billing"))
            if event in {"SPLIT_RETURN", "SPLIT_UNFREEZE", "SPLIT_UNCONFIRMED"}:
                # These rows are not receiver payouts. Recover separate facts from original channel queries.
                if official and unfreeze_evidence.matches(r, local, mchid, appid):
                    # Intentionally do NOT mark a personal payout as seen here.
                    continue
                if official:
                    evidence["bill_event"] = r["bill_event"]
                add(event, key, "INSUFFICIENT_EVIDENCE", **evidence, order_ref=local["out_trade_no"] if local else None)
                continue
            if not local:
                # The raw official sheet has no AppID; this could belong to another product.
                add(event, key, "INSUFFICIENT_EVIDENCE" if official else "EXTERNAL_ONLY", **evidence)
                continue
            seen.add(local["out_order_no"])
            evidence["order_ref"] = local["out_trade_no"]
            if (local["out_order_no"] != r["out_order_no"] or local["transaction_id"] != r["transaction_id"] or
                (local["wx_detail_id"] and local["wx_detail_id"] != key) or
                (local["wx_order_id"] and local["wx_order_id"] != r["wx_order_id"])):
                add(event, key, "IDENTIFIER_MISMATCH", **evidence)
            if ((not official and local["receiver_type"] != r["receiver_type"])
                or not local["receiver_openid"] or _receiver(local["receiver_openid"]) != r["receiver_digest"]):
                add(event, key, "RECEIVER_MISMATCH", **evidence)
            if official and local["order_amount_fen"] != r["bill_order_amount_fen"]:
                add(event, key, "AMOUNT_MISMATCH", **evidence,
                    bill_order_amount_fen=r["bill_order_amount_fen"], local_order_amount_fen=local["order_amount_fen"])
            if local["amount_fen"] != r["amount_fen"]:
                field = "local_verified_fen" if local["status"] == "SUCCESS" else "local_expected_fen"
                add(event, key, "AMOUNT_MISMATCH", **evidence, **{field: local["amount_fen"]})
            if (local["status"] != "SUCCESS" or local["pay_status"] not in {"PAID", "REFUNDED"} or
                not (local["wx_detail_id"] and local["wx_order_id"] and local["channel_event_at"])):
                add(event, key, "INSUFFICIENT_EVIDENCE", **evidence, local_state=local["status"])
            elif _day_of(local["channel_event_at"]) != day:
                add(event, key, "CROSS_DAY_PENDING", **evidence, local_day=_day_of(local["channel_event_at"]).isoformat())
        for s in splits:
            if (s["status"] == "SUCCESS" and _day_of(s["channel_event_at"]) == day
                and s["out_order_no"] not in seen):
                add("SPLIT", s["wx_detail_id"], "LOCAL_ONLY", order_ref=s["out_trade_no"],
                    local_verified_fen=s["amount_fen"])
    return result

def _audit(conn: Any, now: datetime, operator: str, action: str, resource: str, ref: int,
           metadata: dict[str, Any], *, actor_type: str = "ADMIN") -> None:
    conn.execute("""
        INSERT INTO audit_events (actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (actor_type, operator, action, resource, str(ref), Jsonb(metadata), now))


def _checked(conn: Any, bill: dict[str, Any], appid: str, now: datetime) -> None:
    bill_id = bill["id"]
    rows = [r["evidence"] for r in conn.execute(
        "SELECT evidence FROM hope_bill_rows WHERE bill_id=%s", (bill_id,)).fetchall()]
    detected = _detect(conn, bill["bill_kind"], bill["bill_day"], bill["mchid"], appid, rows)
    initial = {(r["event_kind"], r["event_key"], r["reason"]): r for r in conn.execute(
        "SELECT id,event_kind,event_key,reason,evidence,present FROM hope_bill_differences WHERE bill_id=%s",
        (bill_id,)).fetchall()}
    with conn.cursor() as cur:
        if detected:
            cur.executemany("""
                INSERT INTO hope_bill_differences
                (bill_id,event_kind,event_key,reason,evidence,status,first_seen_at,last_checked_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,'OPEN',%s,%s,%s)
                ON CONFLICT (bill_id,event_kind,event_key,reason) DO UPDATE
                SET status=CASE WHEN NOT hope_bill_differences.present OR
                        hope_bill_differences.evidence<>EXCLUDED.evidence THEN 'OPEN' ELSE hope_bill_differences.status END,
                    next_step=CASE WHEN NOT hope_bill_differences.present OR
                        hope_bill_differences.evidence<>EXCLUDED.evidence THEN '' ELSE hope_bill_differences.next_step END,
                    evidence=EXCLUDED.evidence,present=TRUE,last_checked_at=EXCLUDED.last_checked_at,
                    updated_at=CASE WHEN NOT hope_bill_differences.present OR
                        hope_bill_differences.evidence<>EXCLUDED.evidence THEN EXCLUDED.updated_at ELSE hope_bill_differences.updated_at END,
                    occurrences=hope_bill_differences.occurrences+1
                """, [(bill_id, *key, Jsonb(evidence), now, now, now) for key, evidence in detected.items()])
        cleared = [r["id"] for key, r in initial.items() if key not in detected and r["present"]]
        if cleared:
            cur.execute("""
                UPDATE hope_bill_differences SET present=FALSE,status='RESOLVED',next_step='复核已无该差异',
                    last_checked_at=%s,updated_at=%s WHERE id=ANY(%s)""", (now, now, cleared))
    conn.execute("UPDATE hope_bill_imports SET checked_at=%s WHERE id=%s", (now, bill_id))


def _persist_parsed_bill(conn: Any, kind: str, day: date, mchid: str, appid: str,
                         parsed: ParsedBill, now: datetime, actor: str, *,
                         import_source: str = "OPERATOR_REVIEW") -> tuple[dict[str, Any], bool]:
    new = conn.execute("""
        INSERT INTO hope_bill_imports
           (mchid,bill_day,bill_kind,format,content_digest,file_digest,row_count,imported_by,imported_at,checked_at,import_source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (mchid,bill_day,bill_kind) DO NOTHING RETURNING *
        """, (mchid, day, kind, parsed.format, parsed.content_digest, parsed.file_digest, len(parsed.rows),
              actor, now, now, import_source)).fetchone()
    if not new:
        existing = conn.execute("""
            SELECT id,content_digest,import_source FROM hope_bill_imports WHERE mchid=%s AND bill_day=%s AND bill_kind=%s
            """, (mchid, day, kind)).fetchone()
        assert existing is not None
        return existing, False
    if parsed.rows:
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO hope_bill_rows (bill_id,event_kind,event_key,evidence) VALUES (%s,%s,%s,%s)",
                            [(new["id"], r["kind"], r["key"], Jsonb(r)) for r in parsed.rows])
    _checked(conn, new, appid, now)
    _audit(conn, now, actor, "BILL_IMPORTED", "BILL", new["id"],
           {"format": parsed.format, "rows": len(parsed.rows), "source": import_source},
           actor_type="ADMIN" if import_source == "OPERATOR_REVIEW" else "WORKER")
    return new, True


def apply_bill(pg: PgDatabase, cfg: Any, clock: Clock, kind: str, day: date, raw: bytes,
               requested_digest: str | None, *, operator: str) -> dict[str, Any]:
    mchid, appid = _scope(cfg, clock, day)
    try:
        parsed = parse_bill(raw, kind, day, mchid, appid)
    except BillError as exc:
        raise HTTPException(422, str(exc)) from exc
    summary: dict[str, Any] = {"bill_kind": kind, "bill_day": day, "format": parsed.format,
                               "file_digest": parsed.file_digest, "rows": len(parsed.rows),
                               "ignored_app_rows": parsed.ignored_app_rows, "totals_fen": parsed.totals_fen}
    if requested_digest is None:
        return dict(summary, status="PREVIEW")
    if requested_digest != parsed.file_digest:
        raise HTTPException(409, "账单文件内容已变化，请重新预览核对后确认")
    with pg.transaction("api") as conn:
        bill, created = _persist_parsed_bill(conn, kind, day, mchid, appid, parsed, clock.now_utc(), operator)
        if not created and (bill["content_digest"] != parsed.content_digest or bill["import_source"] == "MOCK_FIXTURE"):
            raise HTTPException(409, "该商户、账日及类型已有不同账单来源或内容；不会覆盖审核证据")
        return dict(summary, status="IMPORTED" if created else "ALREADY_IMPORTED", id=bill["id"])


def recheck_bill(pg: PgDatabase, cfg: Any, clock: Clock, kind: str, day: date, *, operator: str) -> dict[str, Any]:
    mchid, appid = _scope(cfg, clock, day)
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        bill = conn.execute("""
            SELECT * FROM hope_bill_imports WHERE mchid=%s AND bill_day=%s AND bill_kind=%s FOR UPDATE
            """, (mchid, day, kind)).fetchone()
        if not bill:
            return {"status": "WAITING_BILL", "label": "待取账"}
        _checked(conn, bill, appid, now)
        _audit(conn, now, operator, "BILL_RECHECKED", "BILL", bill["id"], {})
    return {"status": "CHECKED", "checked_at": now}


def bill_status(pg: PgDatabase, cfg: Any, clock: Clock, kind: str, day: date, *,
                after: int = 0) -> dict[str, Any]:
    mchid, appid = _scope(cfg, clock, day)
    with pg.transaction("api") as conn:
        bill = conn.execute("""
            SELECT id,format,row_count,imported_at,checked_at,file_digest,import_source FROM hope_bill_imports
            WHERE mchid=%s AND bill_day=%s AND bill_kind=%s FOR SHARE
            """, (mchid, day, kind)).fetchone()
        if not bill:
            fetch = conn.execute("""
                SELECT status,attempts,last_attempt_at FROM hope_wechat_bill_fetch
                WHERE mchid=%s AND appid=%s AND bill_day=%s AND bill_kind=%s
                """, (mchid, appid, day, kind)).fetchone()
            return {"status": "WAITING_BILL", "label": "待取账", "differences": [], "next_after": None,
                    "official_fetch": fetch}
        counts = conn.execute("""
            SELECT count(*) FILTER (WHERE present) AS present,
                   count(*) FILTER (WHERE present AND status<>'RESOLVED') AS unresolved
            FROM hope_bill_differences WHERE bill_id=%s
            """, (bill["id"],)).fetchone()
        differences = conn.execute("""
            SELECT id,event_kind,event_key,reason,evidence,status,present,occurrences,
                   first_seen_at,last_checked_at,assignee,next_step
            FROM hope_bill_differences WHERE bill_id=%s AND id>%s ORDER BY id LIMIT 51
            """, (bill["id"], after)).fetchall()
        if counts["unresolved"]:
            status, label = "NEEDS_REVIEW", "有差异待核实"
        elif counts["present"]:
            status, label = "REVIEWED_WITH_DIFFERENCES", "已处置，差异仍存在"
        else:
            status, label = "COMPARED", "在本账单范围内未发现差异"
        return {"status": status, "label": label, "kind": kind, "day": day, "bill": bill,
                "counts": counts, "differences": differences[:50],
                "next_after": differences[49]["id"] if len(differences) > 50 else None}


def disposition(pg: PgDatabase, cfg: Any, clock: Clock, row_id: int, *, operator: str, status: str,
                next_step: str) -> dict[str, Any]:
    next_step = next_step.strip()
    if status not in {"OPEN", "IN_REVIEW", "WAITING_EXTERNAL", "RESOLVED"} or not next_step or len(next_step) > 300:
        raise HTTPException(422, "请填写有效状态和 1–300 字的处理依据／下一步")
    now = clock.now_utc()
    with pg.transaction("api") as conn:
        bill = conn.execute("""
            SELECT b.id FROM hope_bill_imports b JOIN hope_bill_differences d ON d.bill_id=b.id
            WHERE b.mchid=%s AND d.id=%s FOR UPDATE OF b
            """, (cfg.wxpay_mchid, row_id)).fetchone()
        if not bill:
            raise HTTPException(404, "差异不存在")
        row = conn.execute("SELECT status,present FROM hope_bill_differences WHERE id=%s", (row_id,)).fetchone()
        if not row["present"]:
            raise HTTPException(409, "当前已观测不到此差异，无需手动处置")
        conn.execute("""
            UPDATE hope_bill_differences SET status=%s,assignee=%s,next_step=%s,updated_at=%s WHERE id=%s
            """, (status, operator, next_step, now, row_id))
        _audit(conn, now, operator, "BILL_DIFFERENCE_DISPOSITION", "BILL_DIFFERENCE", row_id,
               {"previous": row["status"], "new": status})
        return {"id": row_id, "status": status, "updated_at": now}
