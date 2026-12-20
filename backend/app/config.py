from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if os.getenv("HOPE_SKIP_DOTENV") != "1":
    load_dotenv(BACKEND_ROOT / ".env")

WEAK_SECRETS = {
    "",
    "dev-secret-change-me",
    "change-me-to-a-long-random-secret",
}
WEAK_ADMIN_PASSWORDS = {
    "",
    "admin",
    "123456",
    "12345678",
    "admin123",
    "admin123456",
    "password",
    "qwertyui",
}
PLACEHOLDER_MCHIDS = {"", "1600000000", "1900000000", "0000000000"}
PLACEHOLDER_SERIALS = {"", "your_merchant_cert_serial_no"}
PLACEHOLDER_APIV3_KEYS = {"", "your_32_char_apiv3_key_here_1234"}


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _resolve_path(raw: str | None, default_rel: str) -> Path:
    target = (raw or default_rel).strip()
    p = Path(target)
    if p.is_absolute():
        return p
    return BACKEND_ROOT / p


def _is_disallowed_prod_host(hostname: str | None) -> bool:
    if not hostname:
        return True
    host = hostname.strip().lower()
    if host in ("localhost", "your-domain.com") or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified
    except ValueError:
        # 域名必须包含至少一个点且无空白
        return "." not in host or any(c.isspace() for c in host)


@dataclass(frozen=True)
class Settings:
    mock_mode: bool
    port: int
    public_base_url: str
    db_path: Path
    app_secret: str
    admin_password: str

    commission_bps: int
    allow_self_purchase_split: bool
    split_delay_seconds: int
    order_expire_minutes: int
    support_wechat: str
    support_phone: str

    wx_appid: str
    wx_appsecret: str
    wx_subscribe_template_id: str
    wx_subscribe_fields: str
    enable_wx_shipping_upload: bool

    wxpay_mchid: str
    wxpay_apiv3_key: str
    wxpay_cert_serial_no: str
    wxpay_private_key_path: Path
    wxpay_public_key_id: str
    wxpay_public_key_path: Path
    wxpay_cert_dir: Path

    # One deployment / database per identity realm; legacy configurations are mini.
    wx_channel: str = "mini"

    @property
    def notify_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/api/pay/notify"

    def qr_url_for_code(self, code: str) -> str:
        return f"{self.public_base_url.rstrip('/')}/q/{code}"


def validate_production_settings(settings: Settings) -> None:
    """生产模式（MOCK_MODE=false）启动强校验（F20 修复：全面阻断弱密码、重复密钥、非法/内网域名、占位商户参数、短 APIv3 密钥等）。"""
    if settings.wx_channel not in {"mini", "h5"}:
        raise ValueError("WX_CHANNEL must be mini or h5")
    if settings.mock_mode:
        return

    errors: list[str] = []

    if (
        settings.app_secret in WEAK_SECRETS
        or len(settings.app_secret) < 16
        or len(set(settings.app_secret)) < 6
    ):
        errors.append("生产模式禁止使用默认、过短或低熵重复的 APP_SECRET（至少 16 位且包含 >=6 种字符）")

    if (
        settings.admin_password.lower() in WEAK_ADMIN_PASSWORDS
        or len(settings.admin_password) < 8
        or len(set(settings.admin_password)) < 4
    ):
        errors.append("生产模式禁止使用默认、过弱或单一重复的 ADMIN_PASSWORD（至少 8 位且 >=4 种字符）")

    parsed = urlparse(settings.public_base_url)
    if parsed.scheme != "https" or _is_disallowed_prod_host(parsed.hostname):
        errors.append("生产模式 PUBLIC_BASE_URL 必须是合法的公网 https:// 域名（禁止内网/本地/占位地址）")

    if (
        not settings.wx_appid
        or not __import__("re").fullmatch(r"wx[0-9a-fA-F]{16}", settings.wx_appid)
        or not settings.wx_appsecret
        or settings.wx_appsecret == "your_miniprogram_appsecret"
    ):
        errors.append("生产模式必须配置有效的 WX_APPID（格式 wx + 16位十六进制）和 WX_APPSECRET")

    if settings.wxpay_mchid in PLACEHOLDER_MCHIDS or not settings.wxpay_mchid.isdigit():
        errors.append("生产模式必须配置真实的 WXPAY_MCHID（不可使用占位商户号）")

    if settings.wxpay_cert_serial_no in PLACEHOLDER_SERIALS or len(settings.wxpay_cert_serial_no) < 8:
        errors.append("生产模式必须配置有效的 WXPAY_CERT_SERIAL_NO")

    if settings.wxpay_apiv3_key in PLACEHOLDER_APIV3_KEYS or len(settings.wxpay_apiv3_key.encode("utf-8")) != 32:
        errors.append("生产模式 WXPAY_APIV3_KEY 必须为真实的 32 字节密钥")

    if not settings.wxpay_private_key_path.exists():
        errors.append(f"生产模式商户私钥文件不存在: {settings.wxpay_private_key_path}")

    if settings.wxpay_public_key_id and not settings.wxpay_public_key_path.exists():
        errors.append(
            f"已配置 WXPAY_PUBLIC_KEY_ID，但微信支付公钥文件不存在: {settings.wxpay_public_key_path}"
        )

    if errors:
        raise ValueError("生产配置校验失败：\n- " + "\n- ".join(errors))


def load_settings() -> Settings:
    commission_bps = int(os.getenv("COMMISSION_BPS", "3000"))
    if commission_bps != 3000:
        raise ValueError("Hope requires COMMISSION_BPS=3000 (30%)")

    channel = os.getenv("WX_CHANNEL", "mini").strip().lower()
    return Settings(
        wx_channel=channel,
        mock_mode=_as_bool(os.getenv("MOCK_MODE"), default=True),
        port=int(os.getenv("PORT", "8000")),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
        db_path=_resolve_path(os.getenv("DB_PATH"), "data/hope-h5.db" if channel == "h5" else "data/app.db"),
        app_secret=os.getenv("APP_SECRET", "dev-secret-change-me"),
        admin_password=os.getenv("ADMIN_PASSWORD", "admin123456"),
        commission_bps=commission_bps,
        allow_self_purchase_split=_as_bool(os.getenv("ALLOW_SELF_PURCHASE_SPLIT"), default=False),
        split_delay_seconds=int(os.getenv("SPLIT_DELAY_SECONDS", "65")),
        order_expire_minutes=max(5, int(os.getenv("ORDER_EXPIRE_MINUTES", "15"))),
        support_wechat=os.getenv("SUPPORT_WECHAT", "boss_wx_001").strip(),
        support_phone=os.getenv("SUPPORT_PHONE", "13800138000").strip(),
        wx_appid=os.getenv("WX_APPID", "").strip(),
        wx_appsecret=os.getenv("WX_APPSECRET", "").strip(),
        wx_subscribe_template_id=os.getenv("WX_SUBSCRIBE_TEMPLATE_ID", "").strip(),
        wx_subscribe_fields=os.getenv(
            "WX_SUBSCRIBE_FIELDS", "thing1,amount2,amount3,character_string4"
        ).strip(),
        enable_wx_shipping_upload=_as_bool(os.getenv("ENABLE_WX_SHIPPING_UPLOAD"), default=False),
        wxpay_mchid=os.getenv("WXPAY_MCHID", "").strip(),
        wxpay_apiv3_key=os.getenv("WXPAY_APIV3_KEY", "").strip(),
        wxpay_cert_serial_no=os.getenv("WXPAY_CERT_SERIAL_NO", "").strip(),
        wxpay_private_key_path=_resolve_path(
            os.getenv("WXPAY_PRIVATE_KEY_PATH"), "certs/apiclient_key.pem"
        ),
        wxpay_public_key_id=os.getenv("WXPAY_PUBLIC_KEY_ID", "").strip(),
        wxpay_public_key_path=_resolve_path(
            os.getenv("WXPAY_PUBLIC_KEY_PATH"), "certs/pub_key.pem"
        ),
        wxpay_cert_dir=_resolve_path(
            os.getenv("WXPAY_CERT_DIR"), "certs/platform_certs"
        ),
    )
