"""Parse the ordinary-merchant WeChat split bill format from the official workbook example.

This CSV lacks AppID, account type, and authoritative payout evidence. Import is
reconciliation-only; local, separately verified payment facts never change here.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
import re

from .bill_reconcile import BillError, ParsedBill, _identifier, _read, _receiver, _when

# https://pay.wechatpay.cn/doc/v3/merchant/4012289690 (public split bill example)
HEADER = "分账时间 分账发起方 分账方 微信订单号 微信分账/回退单号 分账明细单号 商户分账/回退单号 订单金额 分账接收方 金额 业务类型 处理状态 分账描述 备注".split()
SUMMARY = "总条数 分账成功出资金 分账失败已转回分账方 解冻资金给分账方 分账回退资金".split()
FORMAT = "wechat_official_split_v1"


def _official_fen(value: str) -> int:
    """The template shows 0.0 in the summary; require at most two decimals and never round."""
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
        raise BillError("官方分账账单金额格式不正确")
    integer, _, fraction = value.partition(".")
    return int(integer) * 100 + int(fraction.ljust(2, "0"))


def parse_official_split(raw: bytes, day: date, mchid: str, appid: str) -> ParsedBill:
    details, totals = _read(raw, HEADER, SUMMARY, workbook_integer=True)
    sums = {"split": 0, "failed_returned": 0, "unfreeze": 0, "split_return": 0}
    rows = []
    seen = set()
    for cells in details:
        (stamp, initiator, owner, transaction, external, detail, merchant_order,
         total, receiver, amount, business, state, _description, _remark) = cells
        # 微信示例允许发起方与资金所属商户不同。以分账方归属作范围约束；
        # 发起方只是经过格式校验的来源证据，不能替代本地原单和接收明细核验。
        if not re.fullmatch(r"[0-9]{1,32}", initiator) or not int(initiator):
            raise BillError("官方分账账单的发起方编号格式不正确")
        if owner != mchid:
            raise BillError("须使用当前普通商户自己的分账账单")
        booked_at = _when(stamp, day)
        total_fen, amount_fen = _official_fen(total), _official_fen(amount)
        if total_fen <= 0 or not 0 <= amount_fen <= total_fen:
            raise BillError("官方分账账单的单笔金额不正确")
        if business == "分出" and state == "成功" and amount_fen > 0:
            kind, bucket = "SPLIT", "split"
        elif business == "分出" and state in {"失败", "已转回分账方"} and amount_fen > 0:
            # A reported failure/returned amount is never a successful receiver payout.
            kind, bucket = "SPLIT_UNCONFIRMED", "failed_returned"
        elif business in {"解冻", "逾期解冻"} and state == "成功":
            if receiver != owner:
                raise BillError("官方分账账单中的解冻接收方与分账方不符")
            kind, bucket = "SPLIT_UNFREEZE", "unfreeze"
        elif business == "分账回退" and state == "成功" and amount_fen > 0:
            kind, bucket = "SPLIT_RETURN", "split_return"
        else:
            raise BillError("官方分账账单含有未支持的业务类型或处理状态，须先核验")
        key = _identifier(detail)
        if key in seen:
            raise BillError("官方分账账单含有重复明细编号")
        seen.add(key)
        sums[bucket] += amount_fen
        rows.append({
            "kind":kind, "key":key, "at":booked_at, "transaction_id":_identifier(transaction),
            "wx_order_id":_identifier(external), "out_order_no":_identifier(merchant_order),
            "bill_order_amount_fen":total_fen, "receiver_digest":_receiver(receiver),
            "amount_fen":amount_fen, "official_billing":True,
            "bill_event":("EXPIRED_UNFREEZE" if business == "逾期解冻" else kind),
        })
    if list(sums.values()) != [_official_fen(value) for value in totals]:
        raise BillError("官方分账账单明细金额与汇总不一致")
    rows.sort(key=lambda row: (row["kind"], row["key"]))
    # AppID here scopes the local reconciliation, not a claim the CSV supplied it.
    digest = hashlib.sha256(json.dumps(
        [FORMAT,mchid,appid,day.isoformat(),rows], sort_keys=True, separators=(",",":"),
    ).encode()).hexdigest()
    return ParsedBill(hashlib.sha256(raw).hexdigest(),digest,FORMAT,rows,0,sums)
