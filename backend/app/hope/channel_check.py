"""Read-only normalization of operator payment and receiver checks."""
import hashlib

from ..wechat_pay import WeChatPayError
from .financial_diagnostics import safe_financial_reason
from .orders import _parse_wx_rfc3339
from .profit_sharing import _channel_event_time, _verify_receiver_success


def session_reference(cookie_digest: str) -> str:
    return "OPS-" + hashlib.sha256(("hope-channel-review:" + cookie_digest).encode()).hexdigest()[:16].upper()


def _fen(value):
    return value if type(value) is int and 0 <= value <= 10**12 else None


def _query(call, **kwargs):
    try:
        result = call(**kwargs)
    except WeChatPayError:
        return {"http_status": None,"outcome":"UNAVAILABLE"}, {}
    return {"http_status": result.http_status,"outcome":"UNAVAILABLE"}, (
        result.data if result.http_status == 200 and isinstance(result.data,dict) else {})


def inspect_channels(gateway, order, cfg):
    payment, raw = _query(gateway.query_order,out_trade_no=order["out_trade_no"])
    allowed = {"SUCCESS","NOTPAY","USERPAYING","CLOSED","REFUND","REVOKED","PAYERROR"}
    state = raw.get("trade_state")
    if isinstance(state,str) and state in allowed:
        payment["outcome"] = state
        if state in {"SUCCESS","REFUND"}:
            money=raw.get("amount") if isinstance(raw.get("amount"),dict) else {}
            payer=raw.get("payer") if isinstance(raw.get("payer"),dict) else {}
            total,payer_fen=_fen(money.get("total")),_fen(money.get("payer_total"))
            stamp=_parse_wx_rfc3339(raw.get("success_time")) if isinstance(raw.get("success_time"),str) else None
            currency=money.get("currency")
            same = {
                "ORDER_NUMBER":raw.get("out_trade_no")==order["out_trade_no"],
                "MERCHANT_APP":raw.get("mchid")==cfg.wxpay_mchid and raw.get("appid")==cfg.wx_appid,
                "TRANSACTION":bool(order["transaction_id"]) and raw.get("transaction_id")==order["transaction_id"],
                "TOTAL":total==order["amount_fen"],
                "PAYER":payer.get("openid")==order["buyer_openid"],
                "CURRENCY":currency=="CNY",
                "SUCCESS_TIME":stamp is not None and stamp==order["paid_at"],
                "CUSTOMER_PAID":payer_fen is not None and total is not None and payer_fen<=total
                        and payer_fen==order["payer_total_fen"],
            }
            payment.update(matches_local=all(same.values()),differences=[key for key,matched in same.items() if not matched],
                           evidence={"currency":"CNY" if currency=="CNY" else None,
                                     "success_time":stamp.isoformat() if stamp else None,
                                     "total_fen":total,"local_total_fen":order["amount_fen"],
                                     "payer_fen":payer_fen,"local_payer_fen":order["payer_total_fen"]})
        elif order["paid_at"] is not None:
            payment["differences"]=["TRADE_STATE"]
    split = {"outcome":"NOT_APPLICABLE"}
    if order["transaction_id"] and order["split_no"]:
        split, raw = _query(gateway.query_profitsharing,transaction_id=order["transaction_id"],out_order_no=order["split_no"])
        if raw:
            state,detail_id,external_no,reason=_verify_receiver_success(raw,expected_tx_id=order["transaction_id"],
                  expected_out_order_no=order["split_no"],expected_openid=order["receiver_openid"],
                  expected_amount=order["split_fen"])
            split.update(outcome=state,reason=safe_financial_reason(reason))
            if state=="SUCCESS":
                detail=next((v for v in raw.get("receivers",[]) if isinstance(v,dict)
                    and v.get("type")=="PERSONAL_OPENID" and v.get("account")==order["receiver_openid"]
                    and v.get("detail_id")==detail_id),{})
                stamp=_channel_event_time(detail.get("finish_time"))
                comparisons = {
                    "DETAIL":detail_id==order["split_detail_id"],
                    "CHANNEL_ORDER":bool(external_no) and external_no==order["split_channel_no"],
                    "SUCCESS_TIME":stamp is not None and stamp==order["split_channel_at"],
                }
                split.update(evidence={"amount_fen":order["split_fen"],"success_time":stamp.isoformat() if stamp else None},
                             differences=[key for key,matched in comparisons.items() if not matched],
                             matches_local=all(comparisons.values()))
    return payment,split
