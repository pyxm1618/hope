"""Minimal, non-payout channel evidence. Never copy a private receiver list or raw response."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re

from psycopg.types.json import Jsonb

_KEY = re.compile(r"[A-Za-z0-9_@|.*-]{1,96}\Z")


def _key(v):
    return isinstance(v, str) and v != "0" and bool(_KEY.fullmatch(v))


def _utc_time(v):
    if not isinstance(v, str) or "T" not in v:
        return None
    try:
        stamp = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return (
            stamp.astimezone(timezone.utc).isoformat()
            if stamp.utcoffset() is not None
            else None
        )
    except (ValueError, OverflowError):
        return None


def residual_finality(order, intent, http_status, data) -> str | None:
    """Determine only the original UF's financial outcome, not bill matchability.

    WeChat ordinary-merchant response contract omits top-level appid/mchid.
    The callers have already bound the authenticated gateway to the frozen
    order; any scope WeChat does include must agree, and the sole receiver
    must be that merchant. A bill additionally needs a known posting time.
    """
    out = intent["unfreeze_out_order_no"]
    tx = order["transaction_id"]
    if (
        http_status not in (200, 201)
        or not isinstance(data, dict)
        or not order["channel_payment_verified"]
        or not order["profit_sharing_enabled"]
        or not order["payment_mchid"]
        or not _key(tx)
        or not _key(out)
        or out != "UF_" + order["out_trade_no"]
        or intent["transaction_id"] != tx
        or data.get("transaction_id") != tx
        or data.get("out_order_no") != out
        or ("mchid" in data and data["mchid"] != order["payment_mchid"])
        or ("appid" in data and data["appid"] != order["payment_appid"])
        or not _key(data.get("order_id"))
        or data.get("state") != "FINISHED"
        or not isinstance(data.get("receivers"), list)
        or len(data["receivers"]) != 1
    ):
        return None
    detail = data["receivers"][0]
    if (
        not isinstance(detail, dict)
        or detail.get("type") != "MERCHANT_ID"
        or detail.get("account") != order["payment_mchid"]
        or detail.get("result") not in ("SUCCESS", "CLOSED")
        or not _key(detail.get("detail_id"))
        or type(detail.get("amount")) is not int
        or not 0 <= detail["amount"] <= order["amount_fen"]
    ):
        return None
    return detail["result"]


def capture(conn, order, intent, data, *, residual=False):
    # Caller holds order then intent. A statement itself never calls this function.
    if (
        not isinstance(data, dict)
        or not order["channel_payment_verified"]
        or not order["profit_sharing_enabled"]
    ):
        return
    tx = order["transaction_id"]
    out = intent["unfreeze_out_order_no"] if residual else intent["out_order_no"]
    if (
        not _key(out)
        or not _key(tx)
        or intent["transaction_id"] != tx
        or data.get("transaction_id") != tx
        or ("mchid" in data and data["mchid"] != order["payment_mchid"])
        or ("appid" in data and data["appid"] != order["payment_appid"])
        or data.get("out_order_no") != out
        or data.get("state") != "FINISHED"
        or not _key(data.get("order_id"))
        or not isinstance(data.get("receivers"), list)
    ):
        return
    receivers = data["receivers"]
    if any(not isinstance(x, dict) for x in receivers):
        return
    merchants = [x for x in receivers if x.get("type") == "MERCHANT_ID"]
    # HOPE dispatches exactly one fixed personal receiver on PS and none on UF.
    # Accept only the exact known plan, not an arbitrary payout to the merchant.
    others = [x for x in receivers if x.get("type") != "MERCHANT_ID"]
    if residual:
        if others:
            return
    elif not (
        len(others) == 1
        and others[0].get("type") == intent["receiver_type"] == "PERSONAL_OPENID"
        and others[0].get("account") == intent["receiver_openid"]
        and others[0].get("result") == "SUCCESS"
        and _key(others[0].get("detail_id"))
        and type(others[0].get("amount")) is int
        and others[0]["amount"] == intent["amount_fen"]
    ):
        return
    if len(merchants) != 1:
        return
    d = merchants[0]
    paid = _utc_time(d.get("finish_time"))
    if (
        d.get("account") != order["payment_mchid"]
        or d.get("result") != "SUCCESS"
        or not _key(d.get("detail_id"))
        or any(x.get("detail_id") == d["detail_id"] for x in others)
        or not paid
        or type(d.get("amount")) is not int
        or not 0 < d["amount"] <= order["amount_fen"]
        or (not residual and d["amount"] + others[0]["amount"] > order["amount_fen"])
    ):
        return
    lane = "residual" if residual else "split"
    fact = {
        "tx": tx,
        "out": out,
        "wx": data["order_id"],
        "detail": d["detail_id"],
        "fen": d["amount"],
        "at": paid,
        "merchant": order["payment_mchid"],
        "app": order["payment_appid"],
        "total": order["amount_fen"],
    }
    proofs = dict(intent["merchant_unfreeze_proofs"])
    if lane in proofs and proofs[lane] != fact:
        # Contradictory verified responses permanently require human review.
        fact = {"conflicting": True}
    proofs[lane] = fact
    conn.execute(
        "UPDATE profit_sharing_intents SET merchant_unfreeze_proofs=%s WHERE id=%s",
        (Jsonb(proofs), intent["id"]),
    )


def matches(row, local, mchid, appid):
    if (
        not local
        or not row.get("official_billing")
        or row.get("bill_event") != "SPLIT_UNFREEZE"
        or row.get("receiver_digest")
        != hashlib.sha256(mchid.encode("ascii")).hexdigest()
        or row.get("kind") != "SPLIT_UNFREEZE"
        or row.get("amount_fen", 0) <= 0
        or not local["channel_payment_verified"]
    ):
        return False
    proofs = local["merchant_unfreeze_proofs"]
    target = {
        "tx": row["transaction_id"],
        "out": row["out_order_no"],
        "wx": row["wx_order_id"],
        "detail": row["key"],
        "fen": row["amount_fen"],
        "at": _utc_time(row["at"]),
        "merchant": mchid,
        "app": appid,
        "total": row["bill_order_amount_fen"],
    }
    # The official parser has already validated money owner AND unfreeze receiver.
    if (
        target["tx"] != local["transaction_id"]
        or local["order_amount_fen"] != target["total"]
        or not target["at"]
    ):
        return False
    candidates = [
        (lane, p)
        for lane, p in proofs.items()
        if isinstance(p, dict) and p.get("detail") == target["detail"]
    ]
    if len(candidates) != 1:
        return False
    # CSV booking times carry whole seconds. The provider may return fractional
    # finish_time; retain its full value at intake. Compare the same UTC second
    # only when reconciling, never a +/- 1 second tolerance.
    lane, fact = candidates[0]
    observed = _utc_time(fact.get("at"))
    if not observed:
        return False
    comparable = {
        **fact,
        "at": datetime.fromisoformat(observed).replace(microsecond=0).isoformat(),
    }
    return comparable == target and (
        (
            lane == "split"
            and local["out_order_no"] == target["out"]
            and local["wx_order_id"] == target["wx"]
            and local["status"] == "SUCCESS"
        )
        or (
            lane == "residual"
            and local["unfreeze_executed"]
            and local["unfreeze_out_order_no"] == target["out"]
        )
    )
