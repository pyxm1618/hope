from __future__ import annotations

import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout
from wechatpayv3 import WeChatPay, WeChatPayType

from .config import Settings

logger = logging.getLogger("wx_dist.pay")

DEFAULT_HTTP_TIMEOUT = (5, 15)
NOTIFY_REPLAY_WINDOW_SECONDS = 300  # 微信支付官方建议的 5 分钟防重放窗口

# 微信分账失败原因 -> 大白话中文处理建议
WX_ERROR_EXPLANATIONS: dict[str, str] = {
    "RECEIVER_REAL_NAME_NOT_VERIFIED": "摊主微信号未做实名认证，请联系摊主在微信「我-服务-钱包-身份信息」实名后再处理",
    "ACCOUNT_ABNORMAL": "摊主微信零钱账户异常或已注销，无法入账，请核实账户并等待对账确认",
    "RECEIVER_RECEIPT_LIMIT": "摊主个人微信零钱本月分账收款已达 20 万元上限，无法继续分账",
    "RECEIVER_HIGH_RISK": "微信风控拦截该摊主收款（高风险账户），请联系摊主核实并线下结算",
    "NO_RELATION": "该摊主未成功加入分账接收方名单，请核实接收方关系并等待对账确认",
    "NO_AUTH": "商户号未开通分账权限或权限已关闭，请登录微信支付商户平台检查分账状态",
    "RULE_LIMIT": "分账金额超过商户号设置的最大分账比例，请核对微信商户后台是否已设为 30%",
    "COMMISSION_EXCEEDS_30_PERCENT_LIMIT": "本地拦截：该笔订单历史佣金超过 30% 硬上限，已阻止向微信发起超限分账，请人工核对",
    "SPLIT_RESULT_MISMATCH": "微信返回的分账明细与本单接收人/金额/单号不匹配，已拦截入账，请人工核对微信商户后台",
    "PARAM_ERROR": "请求参数不符合微信支付规范，请检查分账接收方信息与订单参数",
    "NOT_ENOUGH": "该订单可分账余额不足（可能已退款、已完结解冻或超过 30 天冻结期）",
    "ORDER_NOT_READY": "订单刚支付或处于结算周期中（如未满 1 分钟或 T+1 未结算），系统会自动重试，无需手动干预",
    "PROCESSING": "微信分账系统正在处理中，系统将自动轮询结果",
    "FREQUENCY_LIMITED": "同一订单分账请求过于频繁，系统将自动退避重试",
    "PAYER_ACCOUNT_ABNORMAL": "你的收款商户号状态异常，请登录微信支付商户平台查看站内信",
    "NETWORK_ERROR": "与微信支付服务器通信超时，系统将自动重试",
}


def translate_wx_split_error(raw_reason: str) -> str:
    """将微信英文错误码自动翻译成老板一眼看懂的大白话说明（F33 修复：含未知错误中文兜底，且幂等不套娃）。"""
    if not raw_reason:
        return ""
    if "（原始原因：" in raw_reason:
        return raw_reason
    upper = raw_reason.upper()
    for code, explanation in WX_ERROR_EXPLANATIONS.items():
        if code in upper:
            return f"{explanation}（原始原因：{raw_reason}）"
    return f"分账未成功，请核对微信商户平台分账日志或人工处理（原始原因：{raw_reason}）"


class WeChatPayError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 502,
        raw_body: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.raw_body = raw_body
        self.retryable = retryable


def _local_gateway_invariant() -> WeChatPayError:
    # Before calling the SDK, no usable client is a local configuration fault.
    return WeChatPayError("支付客户端状态不完整", status_code=500, raw_body="", retryable=False)


def _classified_gateway_failure(exc: Exception) -> WeChatPayError:
    # A response was not established. None of these categories is authority to
    # repeat a money movement: reconcile the exact original operation first.
    if isinstance(exc,(TimeoutError,ConnectionError,RequestsTimeout,RequestsConnectionError)):
        return WeChatPayError("支付通道通信暂时中断，需核对原单",status_code=503,raw_body="",retryable=True)
    if isinstance(exc,(TypeError,AttributeError,AssertionError)):
        return WeChatPayError("支付接口内部状态待核查",status_code=500,raw_body="",retryable=False)
    return WeChatPayError("支付通道结果未确认，需核对原单",status_code=502,raw_body="",retryable=False)


@dataclass
class PayResult:
    http_status: int
    raw_body: str
    data: dict[str, Any]


class WeChatPayGateway:
    """
    微信支付 V3 + 直连分账统一封装：
    - F20 修复：强制校验商户私钥必须为 RSA 私钥（启动即阻断 EC 等非 RSA 私钥）
    - F04 & F11 修复：回调预检防重放 5 分钟窗口 + 公钥模式阻断未知序列号触发同步证书下载
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: WeChatPay | None = None
        self._mock_split_records: dict[str, dict[str, Any]] = {}
        self._mock_unsplit_amounts: dict[str, int] = {}
        self._mock_refund_records: dict[str, dict[str, Any]] = {}
        if not settings.mock_mode:
            self._client = self._build_real_client(settings)

    def _build_real_client(self, s: Settings) -> WeChatPay:
        if not s.wxpay_mchid or not s.wxpay_apiv3_key or not s.wxpay_cert_serial_no:
            raise WeChatPayError("缺少 WXPAY_MCHID / WXPAY_APIV3_KEY / WXPAY_CERT_SERIAL_NO 配置", status_code=500)
        if not s.wxpay_private_key_path.exists():
            raise WeChatPayError(f"商户私钥文件不存在: {s.wxpay_private_key_path}", status_code=500)

        private_key_pem = s.wxpay_private_key_path.read_text(encoding="utf-8")

        # F20 修复：启动期强制校验必须为 RSA 私钥
        try:
            loaded_key = load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        except Exception as exc:
            raise WeChatPayError(f"商户私钥 PEM 解析失败: {exc}", status_code=500) from exc
        if not isinstance(loaded_key, RSAPrivateKey):
            raise WeChatPayError("微信支付商户私钥必须为 RSA 私钥（不支持 EC/其他算法密钥）", status_code=500)

        init_kwargs: dict[str, Any] = {
            "wechatpay_type": WeChatPayType.JSAPI if s.wx_channel == "h5" else WeChatPayType.MINIPROG,
            "mchid": s.wxpay_mchid,
            "private_key": private_key_pem,
            "cert_serial_no": s.wxpay_cert_serial_no,
            "appid": s.wx_appid,
            "apiv3_key": s.wxpay_apiv3_key,
            "notify_url": s.notify_url,
            "logger": None,  # SDK debug output includes raw callback bodies and headers; never attach a logger.
            "partner_mode": False,
            "timeout": DEFAULT_HTTP_TIMEOUT,
        }

        if s.wxpay_public_key_id:
            if not s.wxpay_public_key_path.exists():
                raise WeChatPayError(
                    f"已配置 WXPAY_PUBLIC_KEY_ID，但微信支付公钥文件不存在: {s.wxpay_public_key_path}",
                    status_code=500,
                )
            init_kwargs["public_key_id"] = s.wxpay_public_key_id
            init_kwargs["public_key"] = s.wxpay_public_key_path.read_text(encoding="utf-8")
        else:
            s.wxpay_cert_dir.mkdir(parents=True, exist_ok=True)
            init_kwargs["cert_dir"] = str(s.wxpay_cert_dir)

        try:
            return WeChatPay(**init_kwargs)
        except Exception as exc:
            raise WeChatPayError(f"初始化微信支付客户端失败: {exc}", status_code=500) from exc

    def official_bill_reader(self):
        from .wechat_bill_download import OfficialBillError, WeChatOfficialBills

        if self.settings.mock_mode or self._client is None:
            raise OfficialBillError("LIVE_BILLS_DISABLED_IN_MOCK")
        return WeChatOfficialBills(self._client._core, self.settings.wxpay_public_key_id)

    @staticmethod
    def _parse_response(code: int, message: str | bytes | None) -> PayResult:
        if isinstance(message, bytes):
            raw_text = message.decode("utf-8", errors="replace")
        elif message is None:
            raw_text = ""
        else:
            raw_text = str(message)

        try:
            parsed = json.loads(raw_text) if raw_text else {}
            data = parsed if isinstance(parsed, dict) else {"raw": raw_text}
        except Exception:
            data = {"raw": raw_text}
        return PayResult(http_status=int(code), raw_body=raw_text, data=data)

    def create_miniprogram_payment(
        self,
        *,
        out_trade_no: str,
        description: str,
        amount_fen: int,
        payer_openid: str,
        profit_sharing: bool,
        time_expire: str | None = None,
    ) -> dict[str, Any]:
        if self.settings.mock_mode:
            timestamp = str(int(time.time()))
            nonce_str = secrets.token_hex(16)
            prepay_id = f"mock_prepay_{out_trade_no}"
            return {
                "mock": True,
                "out_trade_no": out_trade_no,
                "pay_params": {
                    "timeStamp": timestamp,
                    "nonceStr": nonce_str,
                    "package": f"prepay_id={prepay_id}",
                    "signType": "RSA",
                    "paySign": f"MOCK_SIGN_{nonce_str[:12]}",
                },
            }

        assert self._client is not None
        settle_info = {"profit_sharing": True} if profit_sharing else None
        try:
            code, message = self._client.pay(
                description=description,
                out_trade_no=out_trade_no,
                amount={"total": amount_fen, "currency": "CNY"},
                payer={"openid": payer_openid},
                time_expire=time_expire,
                settle_info=settle_info,
                notify_url=self.settings.notify_url,
                pay_type=WeChatPayType.JSAPI if self.settings.wx_channel == "h5" else WeChatPayType.MINIPROG,
            )
        except Exception as exc:
            raise WeChatPayError(
                f"调用微信统一下单网络异常: {exc}",
                status_code=503,
                raw_body=str(exc),
                retryable=True,
            ) from exc

        res = self._parse_response(code, message)
        if res.http_status not in (200, 201) or not res.data.get("prepay_id"):
            raise WeChatPayError(
                f"微信统一下单失败: {res.data.get('message') or res.raw_body}",
                status_code=res.http_status or 502,
                raw_body=res.raw_body,
                retryable=(res.http_status >= 500 or res.http_status == 429),
            )

        prepay_id = res.data["prepay_id"]
        timestamp = str(int(time.time()))
        nonce_str = secrets.token_hex(16)
        package = f"prepay_id={prepay_id}"
        pay_sign = self._client.sign([self.settings.wx_appid, timestamp, nonce_str, package])
        return {
            "mock": False,
            "out_trade_no": out_trade_no,
            "pay_params": {
                "timeStamp": timestamp,
                "nonceStr": nonce_str,
                "package": package,
                "signType": "RSA",
                "paySign": pay_sign,
            },
        }

    def query_order(self, *, out_trade_no: str) -> PayResult:
        if self.settings.mock_mode:
            data = {"out_trade_no":out_trade_no,"appid":self.settings.wx_appid,"mchid":self.settings.wxpay_mchid,
                    "trade_state":"NOTPAY","mock":True}
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        assert self._client is not None
        try:
            code, message = self._client.query(out_trade_no=out_trade_no)
        except Exception as exc:
            raise WeChatPayError(
                f"主动查询微信订单网络异常: {exc}",
                status_code=503,
                raw_body=str(exc),
                retryable=True,
            ) from exc
        return self._parse_response(code, message)

    def close_order(self, *, out_trade_no: str) -> PayResult:
        if self.settings.mock_mode:
            return PayResult(204, "", {"closed": True, "mock": True})

        assert self._client is not None
        try:
            code, message = self._client.close(out_trade_no=out_trade_no)
        except Exception as exc:
            raise WeChatPayError(
                f"关闭微信订单网络异常: {exc}",
                status_code=503,
                raw_body=str(exc),
                retryable=True,
            ) from exc
        return self._parse_response(code, message)

    def verify_and_decrypt_notify(self, headers: dict[str, str], raw_body: bytes) -> dict[str, Any]:
        """校验微信支付异步回调签名并解密 resource 密文（F04 & F11 加固）。"""
        if self.settings.mock_mode:
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                raise WeChatPayError("回调报文 JSON 格式错误", status_code=400) from exc
            if not isinstance(payload, dict):
                raise WeChatPayError("回调报文格式错误", status_code=400)
            if "resource" in payload and isinstance(payload["resource"], dict):
                return payload
            return {"event_type": "TRANSACTION.SUCCESS", "resource": payload}

        assert self._client is not None
        lower_headers = {k.lower(): v for k, v in headers.items()}
        sig = lower_headers.get("wechatpay-signature", "").strip()
        ts_raw = lower_headers.get("wechatpay-timestamp", "").strip()
        nonce = lower_headers.get("wechatpay-nonce", "").strip()
        serial = lower_headers.get("wechatpay-serial", "").strip()
        sig_type = lower_headers.get("wechatpay-signature-type", "").strip()

        if not (sig and ts_raw and nonce and serial and sig_type):
            raise WeChatPayError("回调缺少必要签名请求头", status_code=401)
        if sig_type != "WECHATPAY2-SHA256-RSA2048":
            raise WeChatPayError(f"不支持的回调签名算法: {sig_type}", status_code=401)

        # F11 修复：严格实施 5 分钟重放保护窗口
        try:
            ts_int = int(ts_raw)
        except ValueError as exc:
            raise WeChatPayError("回调时间戳格式非法", status_code=401) from exc
        if abs(int(time.time()) - ts_int) > NOTIFY_REPLAY_WINDOW_SECONDS:
            raise WeChatPayError("回调签名时间戳已超出 5 分钟有效期", status_code=401)

        # F04 修复：在微信支付公钥模式下，若回调序列号不等于已配置的公钥 ID，直接快速拒绝，
        # 绝不落入 wechatpayv3 SDK 的 _update_certificates() 触发匿名网络请求！
        if self.settings.wxpay_public_key_id and serial != self.settings.wxpay_public_key_id:
            raise WeChatPayError("回调公钥序列号不匹配，已快速拒绝", status_code=401)

        try:
            result = self._client.callback(headers=headers, body=raw_body)
        except Exception as exc:
            raise WeChatPayError(f"微信回调验签异常: {exc}", status_code=401) from exc
        if not result or not isinstance(result, dict):
            raise WeChatPayError("微信回调验签或解密失败", status_code=401)
        return result

    def add_profitsharing_receiver(
        self,
        *,
        openid: str,
        real_name: str | None = None,
    ) -> PayResult:
        if self.settings.mock_mode:
            data = {
                "type": "PERSONAL_OPENID",
                "account": openid,
                "relation_type": "DISTRIBUTOR",
                "mock": True,
            }
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        assert self._client is not None
        try:
            code, message = self._client.profitsharing_add_receiver(
                account_type="PERSONAL_OPENID",
                account=openid,
                relation_type="DISTRIBUTOR",
                name=real_name.strip() if real_name and real_name.strip() else None,
                appid=self.settings.wx_appid,
            )
        except Exception as exc:
            raise WeChatPayError(
                f"调用微信添加分账接收方网络异常: {exc}",
                status_code=503,
                raw_body=str(exc),
                retryable=True,
            ) from exc

        res = self._parse_response(code, message)
        if res.http_status not in (200, 201):
            raise WeChatPayError(
                f"添加分账接收方失败: {res.data.get('message') or res.raw_body}",
                status_code=res.http_status or 502,
                raw_body=res.raw_body,
            )
        return res

    def request_profitsharing(
        self,
        *,
        transaction_id: str,
        out_order_no: str,
        receiver_openid: str,
        amount_fen: int,
        description: str,
        real_name: str | None = None,
    ) -> PayResult:
        if self.settings.mock_mode:
            data = {
                "transaction_id": transaction_id,
                "out_order_no": out_order_no,
                "order_id": f"MOCK_WX_SPLIT_{out_order_no}",
                "state": "FINISHED",
                "receivers": [
                    {
                        "type": "PERSONAL_OPENID",
                        "account": receiver_openid,
                        "amount": amount_fen,
                        "description": description,
                        "result": "SUCCESS",
                        "detail_id": f"MOCK_DETAIL_{out_order_no}",
                    }
                ],
                "mock": True,
            }
            self._mock_split_records[out_order_no] = data
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        receiver: dict[str, Any] = {
            "type": "PERSONAL_OPENID",
            "account": receiver_openid,
            "amount": amount_fen,
            "description": description[:80],
        }
        if real_name and real_name.strip():
            receiver["name"] = real_name.strip()

        try:
            code, message = self._client.profitsharing_order(
                transaction_id=transaction_id,
                out_order_no=out_order_no,
                receivers=[receiver],
                unfreeze_unsplit=True,
                appid=self.settings.wx_appid,
            )
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)

    def register_mock_expected(
        self,
        *,
        out_order_no: str,
        transaction_id: str,
        receiver_type: str,
        account: str,
        amount: int,
    ) -> None:
        if not self.settings.mock_mode:
            return
        if out_order_no not in self._mock_split_records:
            self._mock_split_records[out_order_no] = {
                "transaction_id": transaction_id,
                "out_order_no": out_order_no,
                "order_id": f"MOCK_WX_SPLIT_{out_order_no}",
                "state": "FINISHED",
                "receivers": [
                    {
                        "type": receiver_type,
                        "account": account,
                        "amount": int(amount),
                        "result": "SUCCESS",
                        "detail_id": f"MOCK_DETAIL_{out_order_no}",
                    }
                ],
                "mock": True,
            }

    def query_profitsharing(self, *, transaction_id: str, out_order_no: str) -> PayResult:
        if self.settings.mock_mode:
            cached = self._mock_split_records.get(out_order_no)
            if cached:
                data = dict(cached)
                data["transaction_id"] = transaction_id
                data["out_order_no"] = out_order_no
            else:
                rec = (
                    {
                        "type": "MERCHANT_ID",
                        "account": self.settings.wxpay_mchid or "1600001234",
                        "amount": 0,
                        "result": "SUCCESS",
                        "detail_id": f"MOCK_UF_DETAIL_{out_order_no}",
                    }
                    if out_order_no.startswith("UF_")
                    else {
                        "type": "PERSONAL_OPENID",
                        "account": "",
                        "amount": 0,
                        "result": "SUCCESS",
                    }
                )
                data = {
                    "transaction_id": transaction_id,
                    "out_order_no": out_order_no,
                    "order_id": f"MOCK_WX_SPLIT_{out_order_no}",
                    "state": "FINISHED",
                    "receivers": [rec],
                    "mock": True,
                }
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        try:
            code, message = self._client.profitsharing_order_query(
                transaction_id=transaction_id,
                out_order_no=out_order_no,
            )
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)

    def unfreeze_order(
        self,
        *,
        transaction_id: str,
        out_order_no: str,
        description: str = "分账不可执行，自动解冻剩余资金",
    ) -> PayResult:
        if self.settings.mock_mode:
            data = {
                "transaction_id": transaction_id,
                "out_order_no": out_order_no,
                "order_id": f"MOCK_UNFREEZE_{out_order_no}",
                "state": "FINISHED",
                "receivers": [
                    {
                        "type": "MERCHANT_ID",
                        "account": self.settings.wxpay_mchid or "1600001234",
                        "amount": 0,
                        "description": description,
                        "result": "SUCCESS",
                        "detail_id": f"MOCK_UF_DETAIL_{out_order_no}",
                    }
                ],
                "mock": True,
            }
            self._mock_split_records[out_order_no] = data
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        try:
            code, message = self._client.profitsharing_unfreeze(
                transaction_id=transaction_id,
                out_order_no=out_order_no,
                description=description[:80],
            )
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)

    def query_profitsharing_amounts(self, *, transaction_id: str) -> PayResult:
        if self.settings.mock_mode:
            unsplit = self._mock_unsplit_amounts.get(transaction_id, 300)
            data = {"transaction_id": transaction_id, "unsplit_amount": unsplit, "mock": True}
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        try:
            code, message = self._client.profitsharing_amount_query(transaction_id=transaction_id)
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)

    def create_refund(
        self,
        *,
        out_refund_no: str,
        refund_fen: int,
        total_fen: int,
        transaction_id: str | None = None,
        out_trade_no: str | None = None,
        reason: str = "售后核准退款",
        notify_url: str | None = None,
    ) -> PayResult:
        if self.settings.mock_mode:
            existing = self._mock_refund_records.get(out_refund_no)
            if existing is not None:
                return PayResult(200, json.dumps(existing), dict(existing))
            data = {
                "refund_id": f"MOCK_RF_{out_refund_no}",
                "out_refund_no": out_refund_no,
                "transaction_id": transaction_id or "",
                "out_trade_no": out_trade_no or "",
                "status": "PROCESSING",
                "amount": {
                    "total": int(total_fen),
                    "refund": int(refund_fen),
                    "payer_total": int(total_fen),
                    "payer_refund": int(refund_fen),
                    "currency": "CNY",
                },
                "mock": True,
            }
            self._mock_refund_records[out_refund_no] = dict(data)
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        try:
            code, message = self._client.refund(
                out_refund_no=out_refund_no,
                amount={"refund": int(refund_fen), "total": int(total_fen), "currency": "CNY"},
                transaction_id=transaction_id,
                out_trade_no=out_trade_no,
                reason=reason[:80],
                notify_url=notify_url or f"{self.settings.public_base_url.rstrip('/')}/api/pay/refund-notify",
            )
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)

    def query_refund(self, *, out_refund_no: str) -> PayResult:
        if self.settings.mock_mode:
            rec = self._mock_refund_records.get(out_refund_no)
            if rec:
                data = dict(rec)
                if data.get("status") == "PROCESSING":
                    data["status"] = "SUCCESS"
                    data["success_time"] = time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime())
                    self._mock_refund_records[out_refund_no] = data
            else:
                data = {"code": "RESOURCE_NOT_EXISTS", "mock": True}
                return PayResult(404, json.dumps(data), data)
            return PayResult(200, json.dumps(data, ensure_ascii=False), data)

        if self._client is None:
            raise _local_gateway_invariant()
        try:
            code, message = self._client.query_refund(out_refund_no=out_refund_no)
        except Exception as exc:
            raise _classified_gateway_failure(exc) from exc
        return self._parse_response(code, message)
