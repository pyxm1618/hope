from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .clock import Clock
from .config import HopeSettings, validate_hope_settings

logger = logging.getLogger("hope.pg")

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"
INIT_LOCK_ID = 7845123091


def _configure_live_connection(conn: psycopg.Connection) -> None:
    """Renew the bounded session settings on each new runtime connection."""
    with conn.transaction():
        conn.execute("SET statement_timeout = '60s'")
        conn.execute("SET lock_timeout = '10s'")
        conn.execute("SET idle_in_transaction_session_timeout = '60s'")


class PgDatabase:
    """
    PostgreSQL connection pool manager with:
    - Mandatory HopeSettings validation on construction (no bypassing production checks)
    - Rejects injected fixed/test Clock in non-mock mode
    - Always verifies identity_realm even when run_migrations=False
    - Concurrency-safe advisory-locked initialization & guaranteed pool cleanup on error
    - Separate bounded pools for general API, payment notifications, and background workers
    """

    def __init__(
        self,
        settings: HopeSettings,
        clock: Clock | None = None,
        *,
        run_migrations: bool = True,
        migrations_dir: Path | None = None,
        role: str = "both",
    ) -> None:
        validate_hope_settings(settings)
        if not settings.mock_mode and clock is not None and clock.is_fixed:
            raise ValueError("生产模式禁止注入固定测试时钟")

        if role not in {"api","worker","alerts","migration","both"}:
            raise ValueError("unrecognized HOPE pool role")
        self._base_pool = "worker" if role in {"worker","alerts"} else "api"
        self.settings = settings
        self.clock = clock or Clock()
        self.api_pool: ConnectionPool | None = None
        self.notify_pool: ConnectionPool | None = None
        self.worker_pool: ConnectionPool | None = None

        pool_callbacks: dict[str, Any] = {}
        if not settings.mock_mode and not run_migrations:
            pool_callbacks = {"configure": _configure_live_connection,
                              "check": ConnectionPool.check_connection}
        try:
            if role in {"api","migration","both"}:
                self.api_pool = ConnectionPool(
                    conninfo=settings.database_url,
                    min_size=1 if role=="migration" else settings.api_pool_min,
                    max_size=1 if role=="migration" else settings.api_pool_max,
                    kwargs={"row_factory": dict_row, "autocommit": False},
                    open=True,
                    **pool_callbacks,
                )
            if role in {"api","both"}:
                self.notify_pool = ConnectionPool(
                    conninfo=settings.database_url,
                    min_size=1,
                    max_size=settings.notify_pool_max,
                    kwargs={"row_factory": dict_row, "autocommit": False},
                    open=True,
                    **pool_callbacks,
                )
            if role in {"worker","alerts","both"}:
                self.worker_pool = ConnectionPool(
                    conninfo=settings.database_url,
                    min_size=1,
                    max_size=1 if role=="alerts" else settings.worker_pool_max,
                    kwargs={"row_factory": dict_row, "autocommit": False},
                    open=True,
                    **pool_callbacks,
                )
            if run_migrations:
                self.migrate(migrations_dir=migrations_dir)
            # ALWAYS verify identity realm, even when run_migrations=False!
            self.verify_identity_realm(allow_initialize=run_migrations)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for pool in (self.api_pool, self.notify_pool, self.worker_pool):
            if pool is not None:
                try:
                    pool.close()
                except Exception:
                    pass
        self.api_pool = None
        self.notify_pool = None
        self.worker_pool = None

    @contextmanager
    def connection(self, pool_name: str = "api") -> Iterator[psycopg.Connection[dict[str, Any]]]:
        pool = {
            "api": self.api_pool,
            "notify": self.notify_pool,
            "worker": self.worker_pool,
        }[pool_name]
        assert pool is not None, "PgDatabase pool is closed"
        with pool.connection() as conn:
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @contextmanager
    def transaction(self, pool_name: str = "api") -> Iterator[psycopg.Connection[dict[str, Any]]]:
        with self.connection(pool_name=pool_name) as conn:
            yield conn

    def migrate(self, migrations_dir: Path | None = None) -> list[str]:
        mdir = migrations_dir or MIGRATIONS_DIR
        if not mdir.exists() or not mdir.is_dir():
            raise FileNotFoundError(f"PostgreSQL migrations directory missing: {mdir}")
        sql_files = sorted(mdir.glob("*.sql"))
        if not sql_files:
            raise RuntimeError(f"No SQL migration files found in {mdir}")

        applied_now: list[str] = []
        with self.transaction(self._base_pool) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (INIT_LOCK_ID,))
            # Check existing identity_realm BEFORE applying any new migration to a mismatched database!
            has_realm = conn.execute("SELECT to_regclass('identity_realm') AS t").fetchone()["t"] is not None
            if has_realm:
                existing_realm = conn.execute("SELECT realm_key FROM identity_realm WHERE id = 1").fetchone()
                if existing_realm and existing_realm["realm_key"] != self.settings.realm_key:
                    raise ValueError(
                        f"数据库所属的微信身份/商户或环境不符，已阻止迁移: existing={existing_realm['realm_key']} expected={self.settings.realm_key}"
                    )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL
                )
                """
            )
            existing = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for sql_file in sql_files:
                version = sql_file.name
                if version in existing:
                    continue
                sql_text = sql_file.read_text(encoding="utf-8")
                conn.execute(sql_text)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (%s, %s)",
                    (version, self.clock.now_utc()),
                )
                applied_now.append(version)
                logger.info("Applied PostgreSQL migration: %s", version)
        return applied_now

    def verify_identity_realm(self, *, allow_initialize: bool = True) -> None:
        expected = self.settings.realm_key
        now = self.clock.now_utc()
        with self.transaction(self._base_pool) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (INIT_LOCK_ID,))
            has_realm = conn.execute("SELECT to_regclass('identity_realm') AS t").fetchone()["t"] is not None
            if not has_realm:
                raise RuntimeError("数据库尚未初始化 identity_realm 表，请先执行 PostgreSQL 迁移")
            if allow_initialize:
                conn.execute(
                    """
                    INSERT INTO identity_realm (id, realm_key, created_at)
                    VALUES (1, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (expected, now),
                )
            row = conn.execute("SELECT realm_key FROM identity_realm WHERE id = 1").fetchone()
            if row is None:
                raise RuntimeError("数据库 identity_realm 未初始化，请先由主迁移进程初始化")
            if row["realm_key"] != expected:
                raise ValueError(
                    f"数据库所属的微信身份/商户或环境不符: existing={row['realm_key']} expected={expected}"
                )
