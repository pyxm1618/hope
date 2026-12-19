from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import Settings

logger = logging.getLogger("wx_dist.db")

UNGUESSABLE_CODE_RE = re.compile(r"^[A-Z0-9]{1,8}\d+_[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subtitle TEXT NOT NULL DEFAULT '',
    price_fen INTEGER NOT NULL,
    validity_type TEXT NOT NULL DEFAULT 'PERMANENT', -- PERMANENT | DAYS | FIXED_DATE
    validity_days INTEGER NOT NULL DEFAULT 0,
    validity_until TEXT NOT NULL DEFAULT '',         -- YYYY-MM-DD（北京时间当天 23:59:59 过期）
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS distributors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    openid TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    real_name TEXT NOT NULL DEFAULT '',
    receiver_added INTEGER NOT NULL DEFAULT 0,
    receiver_add_error TEXT NOT NULL DEFAULT '',
    notify_enabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS promo_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',                  -- 面向人眼的可读编号（如 A0001），与不可猜凭证 code 分离
    batch_name TEXT NOT NULL DEFAULT '',
    activation_code TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'UNBOUND',          -- UNBOUND | BOUND | DISABLED
    legacy_quarantined INTEGER NOT NULL DEFAULT 0,   -- 1=历史冲突/可猜旧码已永久隔离，禁止启用或改绑
    distributor_id INTEGER NULL,
    distributor_openid TEXT NOT NULL DEFAULT '',
    expires_at TEXT NULL,
    bound_at TEXT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (distributor_id) REFERENCES distributors(id)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    out_trade_no TEXT NOT NULL UNIQUE,
    transaction_id TEXT NOT NULL DEFAULT '',
    buyer_openid TEXT NOT NULL,
    promo_code TEXT NOT NULL DEFAULT '',
    distributor_openid TEXT NOT NULL DEFAULT '',
    product_id INTEGER NULL,
    product_title TEXT NOT NULL,
    amount_fen INTEGER NOT NULL,
    commission_bps INTEGER NOT NULL DEFAULT 0,
    commission_fen INTEGER NOT NULL DEFAULT 0,
    profit_sharing_enabled INTEGER NOT NULL DEFAULT 0,
    pay_status TEXT NOT NULL DEFAULT 'UNPAID',       -- UNPAID | PAID | CLOSED | REFUNDED
    split_status TEXT NOT NULL DEFAULT 'NONE',       -- NONE | PENDING | PROCESSING | UNFREEZING | SUCCESS | FAILED | FAILED_CLOSED | UNFREEZED
    out_order_no TEXT NOT NULL DEFAULT '',
    unfreeze_out_order_no TEXT NOT NULL DEFAULT '',
    unfreeze_is_zero_commission INTEGER NOT NULL DEFAULT 0,
    wx_split_order_id TEXT NOT NULL DEFAULT '',
    split_attempts INTEGER NOT NULL DEFAULT 0,
    next_split_at TEXT NULL,
    split_lock_until TEXT NULL,
    split_lock_owner TEXT NOT NULL DEFAULT '',
    split_fail_reason TEXT NOT NULL DEFAULT '',
    entitlement_validity_type TEXT NOT NULL DEFAULT 'PERMANENT',
    entitlement_validity_days INTEGER NOT NULL DEFAULT 0,
    entitlement_validity_until TEXT NOT NULL DEFAULT '',
    entitlement_expires_at TEXT NULL,
    order_expires_at TEXT NULL,
    sync_attempts INTEGER NOT NULL DEFAULT 0,
    next_sync_at TEXT NULL,
    shipping_uploaded INTEGER NOT NULL DEFAULT 0,
    shipping_attempts INTEGER NOT NULL DEFAULT 0,
    next_shipping_at TEXT NULL,
    paid_at TEXT NULL,
    split_finished_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_distributor_openid
    ON orders (distributor_openid);
CREATE INDEX IF NOT EXISTS idx_orders_buyer_openid
    ON orders (buyer_openid);
CREATE INDEX IF NOT EXISTS idx_orders_split_queue
    ON orders (pay_status, split_status, next_split_at);

CREATE TABLE IF NOT EXISTS profit_sharing_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    out_trade_no TEXT NOT NULL,
    out_order_no TEXT NOT NULL,
    action TEXT NOT NULL, -- REQUEST | QUERY | UNFREEZE | UNFREEZE_QUERY | ADD_RECEIVER
    http_status INTEGER NOT NULL DEFAULT 0,
    response_body TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);
"""

DEFAULT_PRODUCTS = [
    ("体验档 · 1元测试套餐", "基础体验权益，一经交付不支持无理由退款", 100, "DAYS", 7, "", 10),
    ("标准档 · 2元测试套餐", "人气标准权益，有效期 30 天，一经交付不支持无理由退款", 200, "DAYS", 30, "", 20),
    ("尊享档 · 3元测试套餐", "完整尊享权益，永久有效，一经交付不支持无理由退款", 300, "PERMANENT", 0, "", 30),
]


class Database:
    def __init__(self, db_path: Path, settings: Settings | None = None) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema(settings)

    def _connect(self, *, isolation_level: str | None = "") -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30,
            isolation_level=isolation_level,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        return conn

    def init_schema(self, settings: Settings | None = None) -> None:
        now = utc_now_iso()
        with self.session() as conn:
            # Check the realm before mutating an existing ledger. Legacy unmarked
            # ledgers belong to the mini deployment and must never be adopted by H5.
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS identity_realm (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
            if settings is not None:
                expected = "|".join((settings.wx_channel, settings.wx_appid, settings.wxpay_mchid, "mock" if settings.mock_mode else "live"))
                marker = conn.execute("SELECT value FROM identity_realm WHERE id=1").fetchone()
                historical = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'").fetchone()
                if marker and marker[0] != expected or (not marker and historical and settings.wx_channel == "h5"):
                    raise ValueError("数据库所属的微信身份/商户或环境不符；请使用独立数据库，并保留原实例对账")
                conn.execute("INSERT OR IGNORE INTO identity_realm VALUES (1,?)", (expected,))
            conn.commit()
            conn.executescript(SCHEMA_SQL)

            # 1) distributors 增量迁移
            dist_cols = {r["name"] for r in conn.execute("PRAGMA table_info(distributors)").fetchall()}
            if "notify_enabled" not in dist_cols:
                conn.execute("ALTER TABLE distributors ADD COLUMN notify_enabled INTEGER NOT NULL DEFAULT 0;")

            # 2) promo_codes 增量迁移
            promo_cols = {r["name"] for r in conn.execute("PRAGMA table_info(promo_codes)").fetchall()}
            if "expires_at" not in promo_cols:
                conn.execute("ALTER TABLE promo_codes ADD COLUMN expires_at TEXT NULL;")
            if "label" not in promo_cols:
                conn.execute("ALTER TABLE promo_codes ADD COLUMN label TEXT NOT NULL DEFAULT '';")
            if "legacy_quarantined" not in promo_cols:
                conn.execute("ALTER TABLE promo_codes ADD COLUMN legacy_quarantined INTEGER NOT NULL DEFAULT 0;")
            conn.execute("UPDATE promo_codes SET label = code WHERE label = '';")

            # N01 修复：如果旧库已存在不含 legacy_quarantined=0 的旧唯一索引，先卸载重建，避免回填阶段碰撞
            idx_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_promo_codes_distributor_openid'"
            ).fetchone()
            if idx_row and "legacy_quarantined" not in (idx_row["sql"] or ""):
                conn.execute("DROP INDEX IF EXISTS uq_promo_codes_distributor_openid;")

            # N01 / F12 修复：安全回填缺失的 distributor_openid（保留原有永久归属）
            conn.execute(
                """
                UPDATE promo_codes
                SET distributor_openid = (
                    SELECT d.openid FROM distributors d WHERE d.id = promo_codes.distributor_id
                )
                WHERE distributor_id IS NOT NULL
                  AND (distributor_openid IS NULL OR distributor_openid = '')
                  AND EXISTS (SELECT 1 FROM distributors d WHERE d.id = promo_codes.distributor_id)
                """
            )

            # N01 / N02 修复：隔离历史同一摊主多码冲突——保留原 distributor_openid/distributor_id 永不抹除，
            # 仅标记 status='DISABLED' 且 legacy_quarantined=1（永久不可启用、不可改绑、重启 100% 幂等！）
            dup_owners = conn.execute(
                """
                SELECT distributor_openid
                FROM promo_codes
                WHERE distributor_openid != '' AND legacy_quarantined = 0
                GROUP BY distributor_openid
                HAVING COUNT(*) > 1
                """
            ).fetchall()
            for owner in dup_owners:
                openid = owner["distributor_openid"]
                rows = conn.execute(
                    """
                    SELECT id, code, status FROM promo_codes
                    WHERE distributor_openid = ? AND legacy_quarantined = 0
                    ORDER BY CASE WHEN status = 'BOUND' THEN 0 ELSE 1 END ASC, id DESC
                    """,
                    (openid,),
                ).fetchall()
                keep_id = rows[0]["id"]
                for extra in rows[1:]:
                    logger.warning(
                        "老库迁移检测到同一摊主多码冲突，已永久隔离旧码（保留原归属不可改绑）: openid=%s kept_id=%s quarantined_code=%s",
                        openid,
                        keep_id,
                        extra["code"],
                    )
                    conn.execute(
                        "UPDATE promo_codes SET status = 'DISABLED', legacy_quarantined = 1 WHERE id = ?",
                        (extra["id"],),
                    )

            # N03 修复：历史旧库中未绑定且无高熵随机后缀的连续空码（如 OLD0001），全部自动停用隔离，杜绝远程猜码抢占！
            legacy_unbound = conn.execute(
                "SELECT id, code FROM promo_codes WHERE status = 'UNBOUND' AND legacy_quarantined = 0"
            ).fetchall()
            for row in legacy_unbound:
                if not UNGUESSABLE_CODE_RE.match(row["code"] or ""):
                    logger.warning(
                        "老库迁移检测到历史可枚举未绑定空码，已自动隔离停用（请重新生成带高熵凭证的新空码）: code=%s",
                        row["code"],
                    )
                    conn.execute(
                        "UPDATE promo_codes SET status = 'DISABLED', legacy_quarantined = 1 WHERE id = ?",
                        (row["id"],),
                    )

            # 创建幂等数据库级唯一索引（仅约束非隔离记录，严守 1 摊主 = 1 活动码）
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_promo_codes_distributor_openid
                ON promo_codes (distributor_openid)
                WHERE distributor_openid != '' AND legacy_quarantined = 0
                """
            )

            # 3) orders 增量迁移
            order_cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()}
            migrations = [
                ("source_type", "TEXT NOT NULL DEFAULT 'LEGACY'"),
                ("payment_channel", "TEXT NOT NULL DEFAULT 'mini'"),
                ("payment_appid", "TEXT NOT NULL DEFAULT ''"),
                ("package_quantity", "INTEGER"),
                ("checkout_intent", "TEXT"),
                ("checkout_input", "TEXT"),
                ("checkout_payment", "TEXT"),
                ("split_replay_eligible", "INTEGER NOT NULL DEFAULT 0"),
                ("split_missing_count", "INTEGER NOT NULL DEFAULT 0"),
                ("split_missing_since", "TEXT"),
                ("unit_price_fen", "INTEGER"),
                ("split_lock_until", "TEXT NULL"),
                ("split_lock_owner", "TEXT NOT NULL DEFAULT ''"),
                ("unfreeze_out_order_no", "TEXT NOT NULL DEFAULT ''"),
                ("unfreeze_is_zero_commission", "INTEGER NOT NULL DEFAULT 0"),
                ("product_id", "INTEGER NULL"),
                ("entitlement_validity_type", "TEXT NOT NULL DEFAULT 'PERMANENT'"),
                ("entitlement_validity_days", "INTEGER NOT NULL DEFAULT 0"),
                ("entitlement_validity_until", "TEXT NOT NULL DEFAULT ''"),
                ("entitlement_expires_at", "TEXT NULL"),
                ("order_expires_at", "TEXT NULL"),
                ("sync_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("next_sync_at", "TEXT NULL"),
                ("shipping_uploaded", "INTEGER NOT NULL DEFAULT 0"),
                ("shipping_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("next_shipping_at", "TEXT NULL"),
            ]
            for col_name, col_def in migrations:
                if col_name not in order_cols:
                    conn.execute(f"ALTER TABLE orders ADD COLUMN {col_name} {col_def};")

            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_checkout_intent ON orders(buyer_openid, checkout_intent) WHERE checkout_intent IS NOT NULL")
            if settings is not None:
                conn.execute("UPDATE orders SET payment_appid=? WHERE payment_appid='' AND payment_channel='mini'", (settings.wx_appid,))
            # F03 修复：回填旧库未付订单缺失的 order_expires_at
            conn.execute(
                """
                UPDATE orders
                SET order_expires_at = COALESCE(created_at, ?)
                WHERE pay_status = 'UNPAID' AND order_expires_at IS NULL
                """,
                (now,),
            )

            # N08 修复：自动隔离旧库中重复共用同一 transaction_id 的脏订单（仅保留最早 1 笔计入营收），再强制建立唯一索引（绝不吞错！）
            dup_txs = conn.execute(
                """
                SELECT transaction_id
                FROM orders
                WHERE transaction_id != ''
                GROUP BY transaction_id
                HAVING COUNT(*) > 1
                """
            ).fetchall()
            for tx_row in dup_txs:
                tx_id = tx_row["transaction_id"]
                rows = conn.execute(
                    """
                    SELECT id, out_trade_no, pay_status FROM orders
                    WHERE transaction_id = ?
                    ORDER BY CASE WHEN pay_status = 'PAID' THEN 0 ELSE 1 END ASC, id ASC
                    """,
                    (tx_id,),
                ).fetchall()
                keep = rows[0]
                for extra in rows[1:]:
                    logger.error(
                        "老库迁移检测到重复 transaction_id，已自动隔离多余脏订单防止重复计入营收: tx=%s kept=%s quarantined=%s",
                        tx_id,
                        keep["out_trade_no"],
                        extra["out_trade_no"],
                    )
                    conn.execute(
                        """
                        UPDATE orders
                        SET pay_status = 'CLOSED',
                            split_status = 'NONE',
                            transaction_id = '',
                            next_split_at = NULL,
                            split_fail_reason = 'LEGACY_DUPLICATE_TX_QUARANTINED',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, extra["id"]),
                    )

            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_transaction_id
                ON orders (transaction_id)
                WHERE transaction_id != ''
                """
            )

            # 4) 默认商品与运行时配置初始化
            cnt = int(conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"])
            if cnt == 0:
                for title, subtitle, price_fen, vtype, vdays, vuntil, sort_order in DEFAULT_PRODUCTS:
                    conn.execute(
                        """
                        INSERT INTO products (title, subtitle, price_fen, validity_type, validity_days, validity_until, sort_order, is_active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (title, subtitle, price_fen, vtype, vdays, vuntil, sort_order, now, now),
                    )

            if settings is not None:
                defaults = {
                    "commission_bps": str(settings.commission_bps),
                    "split_delay_seconds": str(settings.split_delay_seconds),
                    "order_expire_minutes": str(settings.order_expire_minutes),
                    "allow_self_purchase_split": "true" if settings.allow_self_purchase_split else "false",
                    "support_wechat": settings.support_wechat,
                    "support_phone": settings.support_phone,
                    "wx_subscribe_template_id": settings.wx_subscribe_template_id,
                    "wx_subscribe_fields": settings.wx_subscribe_fields,
                    "enable_wx_shipping_upload": "true" if settings.enable_wx_shipping_upload else "false",
                }
                for k, v in defaults.items():
                    conn.execute(
                        "INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (k, v, now),
                    )

    @contextmanager
    def session(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        if immediate:
            conn = self._connect(isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()
        else:
            conn = self._connect(isolation_level="")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def get_runtime_config(self, fallback: Settings) -> dict[str, Any]:
        with self.session() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        kv = {r["key"]: r["value"] for r in rows}

        def _b(key: str, default: bool) -> bool:
            raw = kv.get(key)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            try:
                val = int(kv.get(key, str(default)))
            except ValueError:
                val = default
            return max(lo, min(hi, val))

        return {
            "commission_bps": 3000,
            "split_delay_seconds": _i("split_delay_seconds", fallback.split_delay_seconds, 1, 86400 * 25),
            "order_expire_minutes": _i("order_expire_minutes", fallback.order_expire_minutes, 5, 1440),
            "allow_self_purchase_split": _b("allow_self_purchase_split", fallback.allow_self_purchase_split),
            "support_wechat": kv.get("support_wechat", fallback.support_wechat),
            "support_phone": kv.get("support_phone", fallback.support_phone),
            "wx_subscribe_template_id": kv.get("wx_subscribe_template_id", fallback.wx_subscribe_template_id),
            "wx_subscribe_fields": kv.get("wx_subscribe_fields", fallback.wx_subscribe_fields),
            "enable_wx_shipping_upload": _b("enable_wx_shipping_upload", fallback.enable_wx_shipping_upload),
        }

    def update_runtime_config(self, updates: dict[str, str]) -> None:
        now = utc_now_iso()
        with self.session() as conn:
            for k, v in updates.items():
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (k, str(v), now),
                )
