from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import Settings
from .log_sanitize import install_httpx_redaction, redact_secrets

install_httpx_redaction()

logger = logging.getLogger("wx_dist.mini_api")

DEFAULT_SUBSCRIBE_FIELDS = ["thing1", "amount2", "amount3", "character_string4"]
TOKEN_EXPIRED_ERRCODES = {40001, 40014, 42001}


class WeChatMiniClient:
    """
    微信小程序服务端开放能力封装（F19 修复）：
    1. 缓存 access_token，遇到 40001/42001/40014 自动失效并强制刷新重试 1 次
    2. 严格校验 HTTP 200 且 errcode == 0（空 JSON 或 502 绝不误判成功）
    3. 订阅消息字段名支持后台自定义映射
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._token: str = ""
        self._token_expires_at: float = 0.0

    def invalidate_access_token(self) -> None:
        self._token = ""
        self._token_expires_at = 0.0

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        if self.settings.mock_mode:
            return "MOCK_ACCESS_TOKEN"
        now = time.time()
        if not force_refresh and self._token and now < self._token_expires_at - 120:
            return self._token
        if not self.settings.wx_appid or not self.settings.wx_appsecret:
            raise RuntimeError("未配置 WX_APPID 或 WX_APPSECRET")

        url = "https://api.weixin.qq.com/cgi-bin/token"
        params = {
            "grant_type": "client_credential",
            "appid": self.settings.wx_appid,
            "secret": self.settings.wx_appsecret,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"请求微信 access_token 异常: {redact_secrets(str(exc))}") from None

        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise RuntimeError(f"获取小程序 access_token 失败: {data}")
        self._token = str(token)
        self._token_expires_at = now + int(data.get("expires_in", 7200))
        return self._token

    @staticmethod
    def _parse_field_keys(fields_csv: str | None) -> list[str]:
        parts = [p.strip() for p in (fields_csv or "").split(",") if p.strip()]
        if len(parts) == 4:
            return parts
        return list(DEFAULT_SUBSCRIBE_FIELDS)

    async def _post_with_token_retry(self, base_url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        for attempt in range(2):
            access_token = await self.get_access_token(force_refresh=(attempt > 0))
            url = f"{base_url}?access_token={access_token}"
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, json=payload)
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            errcode = data.get("errcode")
            if resp.status_code == 200 and errcode in TOKEN_EXPIRED_ERRCODES and attempt == 0:
                logger.warning("小程序 access_token 失效(errcode=%s)，刷新后自动重试", errcode)
                self.invalidate_access_token()
                continue
            return resp.status_code, data
        return 500, {"errmsg": "retry_exhausted"}

    async def send_commission_subscribe_msg(
        self,
        *,
        touser_openid: str,
        template_id: str,
        product_title: str,
        amount_fen: int,
        commission_fen: int,
        out_trade_no: str,
        fields_csv: str | None = None,
    ) -> dict[str, Any]:
        if not template_id or not touser_openid:
            return {"skipped": True, "reason": "未配置模板ID或无接收人"}
        k_title, k_amount, k_comm, k_order = self._parse_field_keys(fields_csv)
        data_map = {
            k_title: {"value": product_title[:20]},
            k_amount: {"value": f"{amount_fen / 100:.2f}元"},
            k_comm: {"value": f"{commission_fen / 100:.2f}元"},
            k_order: {"value": out_trade_no[-20:]},
        }
        if self.settings.mock_mode:
            logger.info("[MOCK 订阅消息] 推送摊主 %s | 订单=%s", touser_openid, out_trade_no)
            return {"ok": True, "mock": True, "data": data_map}

        try:
            status, data = await self._post_with_token_retry(
                "https://api.weixin.qq.com/cgi-bin/message/subscribe/send",
                {
                    "touser": touser_openid,
                    "template_id": template_id,
                    "page": "pages/dashboard/index",
                    "data": data_map,
                },
            )
            ok = status == 200 and data.get("errcode") == 0
            if not ok:
                logger.warning("推送摊主订阅消息未送达(http=%s): %s", status, data)
            return {"ok": ok, "http_status": status, "data": data}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            logger.warning("推送摊主订阅消息异常: %s", safe_err)
            return {"ok": False, "error": safe_err}

    async def upload_virtual_shipping_info(
        self,
        *,
        transaction_id: str,
        buyer_openid: str,
        item_desc: str,
    ) -> dict[str, Any]:
        """调用微信「小程序发货信息管理」接口上报虚拟/无需物流发货（严格校验 HTTP 200 且 errcode == 0）。"""
        if not transaction_id or not buyer_openid:
            return {"ok": False, "reason": "缺少微信订单号或买家 OpenID"}
        if self.settings.mock_mode:
            logger.info("[MOCK 发货报备] transaction_id=%s item=%s", transaction_id, item_desc)
            return {"ok": True, "mock": True}

        try:
            upload_time = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
            payload = {
                "order_key": {
                    "order_number_type": 2,
                    "transaction_id": transaction_id,
                },
                "logistics_type": 3,
                "delivery_mode": 1,
                "shipping_list": [{"item_desc": item_desc[:120]}],
                "upload_time": upload_time,
                "payer": {"openid": buyer_openid},
            }
            status, data = await self._post_with_token_retry(
                "https://api.weixin.qq.com/wxa/sec/order/upload_shipping_info",
                payload,
            )
            # F19 修复：必须明确 HTTP 200 且 errcode === 0（空 JSON {} 或非 200 均判失败）
            ok = status == 200 and "errcode" in data and data.get("errcode") == 0
            if not ok:
                logger.warning("小程序发货信息上报失败(http=%s): %s", status, data)
            return {"ok": ok, "http_status": status, "data": data}
        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            logger.warning("小程序发货信息上报异常: %s", safe_err)
            return {"ok": False, "error": safe_err}
