from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

from ..config import Settings, load_settings, validate_production_settings
from .crypto import FieldCipher

MAX_TONE_ATTEMPTS = 2
MAX_GUIDE_ATTEMPTS = 50  # Per-seat external attempts, including retries and topic changes.
ATTEMPTS_PER_PERSON = MAX_GUIDE_ATTEMPTS + MAX_TONE_ATTEMPTS
MAX_AI_DAY_BUDGET = 10_000 * ATTEMPTS_PER_PERSON
DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
FIXED_COMMISSION_FEN = 300
COMMISSION_RULE_VERSION = "FIXED_300_V1"
PRICING_VERSION = "HOPE_V1_2026"
AFTER_SALES_TERMS_VERSION = "HOPE_AFTERSALES_V7_2026"
CLAIM_WINDOW_TERMS_VERSIONS = frozenset({"HOPE_AFTERSALES_V4_2026", "HOPE_AFTERSALES_V5_2026", "HOPE_AFTERSALES_V6_2026", AFTER_SALES_TERMS_VERSION})
BUYER_WRITE_DAYS = 30
CLAIM_WRITE_DAYS = 7
PROMO_ENTITLEMENT_TTL_SECONDS = 1800
SESSION_TTL_SECONDS = 1800

ALLOWED_APP_ENVS = {"development", "test", "staging", "production"}
LIVE_APP_ENVS = {"staging", "production"}


MAX_GIFT_COUNT = 500


def price_fen_for_seats(seat_count: int, *, gift_only: bool = False) -> int:
    if type(gift_only) is not bool or type(seat_count) is not int:
        raise ValueError("expected a boolean gift_only and an integer seat_count")
    gifts = seat_count if gift_only else seat_count - 1
    if not 1 <= gifts <= MAX_GIFT_COUNT:
        raise ValueError(f"gift count must be between 1 and {MAX_GIFT_COUNT}")
    return 500 * seat_count


@dataclass(frozen=True)
class HopeSettings:
    base: Settings
    app_env: str
    database_url: str
    api_pool_min: int
    api_pool_max: int
    notify_pool_max: int
    worker_pool_max: int

    encryption_keys_raw: str
    fixed_commission_fen: int
    merchant_max_split_bps: int
    estimated_fee_bps: int
    split_delay_seconds: int
    order_expire_minutes: int

    deepseek_api_key: str = field(repr=False)
    deepseek_base_url: str
    deepseek_model: str
    deepseek_timeout_seconds: float
    ai_max_concurrency: int

    sms_provider: str
    sms_secret_id: str
    sms_secret_key: str
    sms_app_id: str
    sms_sign_name: str
    sms_template_id_verify: str
    sms_template_id_unlock: str

    # Live verification sending starts disabled until a daily budget is approved.
    sms_verify_day_budget: int = 0
    sms_verify_user_day_limit: int = 3
    sms_verify_phone_day_limit: int = 3
    ai_day_attempt_budget: int = 0
    wx_unlock_profile: str = ""
    buyer_open_order_limit: int = 5
    buyer_ten_minute_order_limit: int = 12

    @property
    def mock_mode(self) -> bool:
        return self.base.mock_mode

    @property
    def is_production(self) -> bool:
        return self.app_env in {"production", "staging"} or not self.base.mock_mode

    @property
    def wx_channel(self) -> str:
        return self.base.wx_channel

    @property
    def wx_appid(self) -> str:
        return self.base.wx_appid

    @property
    def wxpay_mchid(self) -> str:
        return self.base.wxpay_mchid

    @property
    def public_base_url(self) -> str:
        return self.base.public_base_url

    @property
    def app_secret(self) -> str:
        return self.base.app_secret

    @property
    def admin_password(self) -> str:
        return self.base.admin_password

    @property
    def realm_key(self) -> str:
        return "|".join((
            self.base.wx_channel,
            self.base.wx_appid or "mock_appid",
            self.base.wxpay_mchid or "mock_mchid",
            "mock" if self.base.mock_mode else "live",
        ))

    def build_cipher(self) -> FieldCipher:
        return FieldCipher.from_config_string(
            self.encryption_keys_raw,
            fallback_secret=self.base.app_secret if self.base.mock_mode else "",
        )


def validate_sms_mode(cfg: HopeSettings) -> None:
    """Prevent all development/test runs from selecting an external SMS provider."""
    if cfg.mock_mode:
        if cfg.sms_provider != "mock":
            raise ValueError("模拟环境只允许 SMS_PROVIDER=mock")
    elif cfg.app_env not in LIVE_APP_ENVS or cfg.sms_provider != "tencent":
        raise ValueError("真实短信仅允许 APP_ENV=staging/production 和 SMS_PROVIDER=tencent")


def validate_hope_settings(cfg: HopeSettings) -> None:
    if cfg.app_env not in ALLOWED_APP_ENVS:
        raise ValueError(f"APP_ENV 必须为 {sorted(ALLOWED_APP_ENVS)} 之一")
    if cfg.app_env in LIVE_APP_ENVS and cfg.mock_mode:
        raise ValueError("生产/预发环境 (APP_ENV=production/staging) 严禁开启 MOCK_MODE=true")
    if cfg.fixed_commission_fen != FIXED_COMMISSION_FEN:
        raise ValueError(f"HOPE 固定分账佣金必须为 {FIXED_COMMISSION_FEN} 分 (¥3.00)")
    if cfg.merchant_max_split_bps < 3000 or cfg.merchant_max_split_bps > 10000:
        raise ValueError("商户最大分账比例必须在 3000-10000 bps 之间，否则 10 元订单无法足额分出 3 元")
    if cfg.estimated_fee_bps < 0 or cfg.estimated_fee_bps >= 10000:
        raise ValueError("ESTIMATED_FEE_BPS 必须在 [0, 10000) 之间")
    if cfg.split_delay_seconds < 0 or cfg.split_delay_seconds > 86400:
        raise ValueError("SPLIT_DELAY_SECONDS 必须在 [0, 86400] 秒之间")
    if not isinstance(cfg.deepseek_timeout_seconds, (int, float)) or not math.isfinite(cfg.deepseek_timeout_seconds) or not (1.0 <= cfg.deepseek_timeout_seconds <= 120.0):
        raise ValueError("DEEPSEEK_TIMEOUT_SECONDS 必须为 1.0 至 120.0 之间的有限数值")
    if not (1 <= cfg.buyer_open_order_limit <= 100 and 1 <= cfg.buyer_ten_minute_order_limit <= 200):
        raise ValueError('新订单限额超出允许范围')
    if cfg.ai_max_concurrency < 1 or cfg.ai_max_concurrency > 100:
        raise ValueError("AI_MAX_CONCURRENCY 必须在 1-100 之间")
    if not 0 <= cfg.ai_day_attempt_budget <= MAX_AI_DAY_BUDGET:
        raise ValueError("AI_DAY_ATTEMPT_BUDGET 必须在 0-520000 之间")
    if not cfg.database_url.startswith(("postgresql://", "postgres://")):
        raise ValueError("HOPE 必须配置 PostgreSQL DATABASE_URL")
    if cfg.order_expire_minutes != 15 and not cfg.mock_mode:
        raise ValueError("HOPE 生产模式微信支付窗口固定为 15 分钟 (ORDER_EXPIRE_MINUTES=15)")
    if cfg.order_expire_minutes < 5 or cfg.order_expire_minutes > 30:
        raise ValueError("ORDER_EXPIRE_MINUTES 必须在 5-30 分钟之间")
    if (not 0 <= cfg.sms_verify_day_budget <= 10000 or not 1 <= cfg.sms_verify_user_day_limit <= 10
            or not 1 <= cfg.sms_verify_phone_day_limit <= 10):
        raise ValueError("短信验证码预算配置无效：总量须 0–10000，每账号/号码须 1–10")
    validate_sms_mode(cfg)

    if not cfg.mock_mode:
        validate_production_settings(cfg.base)
        password = cfg.admin_password
        if not 16 <= len(password) <= 256 or len(set(password)) < 8 or password != password.strip() or password in {
            cfg.base.app_secret, cfg.base.wx_appsecret, cfg.base.wxpay_apiv3_key, cfg.deepseek_api_key, cfg.sms_secret_key,
        }:
            raise ValueError("HOPE 管理端必须独立配置随机 ADMIN_PASSWORD（16 至 256 位且至少 8 种字符）")
        if cfg.base.wx_channel != "h5":
            raise ValueError("HOPE 生产模式要求 WX_CHANNEL=h5")
        if cfg.split_delay_seconds < 60:
            raise ValueError("生产模式 SPLIT_DELAY_SECONDS 不得低于 60 秒（默认 65 秒）")
        if not cfg.encryption_keys_raw.strip():
            raise ValueError("生产模式必须配置 HOPE_ENCRYPTION_KEYS（32字节 AES-256-GCM 密钥）")
        cfg.build_cipher()
        if not cfg.deepseek_api_key:
            raise ValueError("生产模式必须配置 DEEPSEEK_API_KEY（禁止静默降级为模拟 AI）")
        if cfg.deepseek_model != DEEPSEEK_MODEL:
            raise ValueError("DEEPSEEK_MODEL 必须为 deepseek-flash")
        if cfg.deepseek_base_url != DEEPSEEK_BASE:
            raise ValueError("正式联调只允许 DEEPSEEK_BASE_URL 使用已批准的国内官方接口")
        missing = [
            k for k, v in [
                ("SMS_SECRET_ID", cfg.sms_secret_id),
                ("SMS_SECRET_KEY", cfg.sms_secret_key),
                ("SMS_APP_ID", cfg.sms_app_id),
                ("SMS_SIGN_NAME", cfg.sms_sign_name),
                ("SMS_TEMPLATE_ID_VERIFY", cfg.sms_template_id_verify),
                ("SMS_TEMPLATE_ID_UNLOCK", cfg.sms_template_id_unlock),
            ]
            if not v
        ]
        if missing:
            raise ValueError(f"生产模式缺少腾讯云短信配置: {', '.join(missing)}")


def load_hope_settings(base: Settings | None = None, *, validate: bool = True) -> HopeSettings:
    s = base or load_settings()
    app_env = os.getenv("APP_ENV", "development" if s.mock_mode else "production").strip().lower()
    fixed_fen = int(os.getenv("FIXED_COMMISSION_FEN", str(FIXED_COMMISSION_FEN)))
    cfg = HopeSettings(
        base=s,
        app_env=app_env,
        database_url=os.getenv("DATABASE_URL", "postgresql://localhost/hope_dev").strip(),
        api_pool_min=max(1, int(os.getenv("PG_API_POOL_MIN", "2"))),
        api_pool_max=max(4, int(os.getenv("PG_API_POOL_MAX", "12"))),
        notify_pool_max=max(2, int(os.getenv("PG_NOTIFY_POOL_MAX", "4"))),
        worker_pool_max=max(2, int(os.getenv("PG_WORKER_POOL_MAX", "6"))),
        encryption_keys_raw=os.getenv("HOPE_ENCRYPTION_KEYS", "").strip(),
        fixed_commission_fen=fixed_fen,
        merchant_max_split_bps=int(os.getenv("MERCHANT_MAX_SPLIT_BPS", "3000")),
        estimated_fee_bps=int(os.getenv("ESTIMATED_FEE_BPS", "90")),
        split_delay_seconds=int(os.getenv("SPLIT_DELAY_SECONDS", str(s.split_delay_seconds))),
        order_expire_minutes=int(os.getenv("ORDER_EXPIRE_MINUTES", str(s.order_expire_minutes))),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_BASE).rstrip("/"),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", DEEPSEEK_MODEL).strip(),
        deepseek_timeout_seconds=float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "75.0")),
        ai_max_concurrency=max(1, int(os.getenv("AI_MAX_CONCURRENCY", "48"))),
        buyer_open_order_limit=int(os.getenv("BUYER_OPEN_ORDER_LIMIT", "5")),
        buyer_ten_minute_order_limit=int(os.getenv("BUYER_TEN_MINUTE_ORDER_LIMIT", "12")),
        ai_day_attempt_budget=int(os.getenv("AI_DAY_ATTEMPT_BUDGET", str(8 * ATTEMPTS_PER_PERSON) if s.mock_mode else "0")),
        sms_verify_day_budget=int(os.getenv("SMS_VERIFY_DAY_BUDGET", "100" if s.mock_mode else "0")),
        sms_verify_user_day_limit=int(os.getenv("SMS_VERIFY_USER_DAY_LIMIT", "3")),
        sms_verify_phone_day_limit=int(os.getenv("SMS_VERIFY_PHONE_DAY_LIMIT", "3")),
        wx_unlock_profile=os.getenv("HOPE_WX_UNLOCK_PROFILE", "").strip(),
        sms_provider=os.getenv("SMS_PROVIDER", "mock" if s.mock_mode else "tencent").strip().lower(),
        sms_secret_id=os.getenv("SMS_SECRET_ID", "").strip(),
        sms_secret_key=os.getenv("SMS_SECRET_KEY", "").strip(),
        sms_app_id=os.getenv("SMS_APP_ID", "").strip(),
        sms_sign_name=os.getenv("SMS_SIGN_NAME", "").strip(),
        sms_template_id_verify=os.getenv("SMS_TEMPLATE_ID_VERIFY", "").strip(),
        sms_template_id_unlock=os.getenv("SMS_TEMPLATE_ID_UNLOCK", "").strip(),
    )
    if validate:
        validate_hope_settings(cfg)
    return cfg
