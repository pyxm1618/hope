from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .clock import Clock
from .config import HopeSettings

logger = logging.getLogger("hope.pg")

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"
MIGRATION_LOCK_ID = 7845123091


class PgDatabase:
    """
    PostgreSQL connection pool manager with:
    - Versioned SQL migrations under backend/migrations/
    - Separate bounded pools for general API, payment notifications, and background workers
    - Identity realm guard to prevent mixing environments/AppIDs/mchids
    """

    def __init__(
        self,
        settings: HopeSettings,
        clock: Clock | None = None,
        *,
        run_migrations: bool = True,
    ) -> None:
        self.settings = settings
        self.clock = clock or Clock()
        self.api_pool = ConnectionPool(
            conninfo=settings.database_url,
            min_size=settings.api_pool_min,
            max_size=settings.api_pool_max,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        self.notify_pool = ConnectionPool(
            conninfo=settings.database_url,
            min_size=1,
            max_size=settings.notify_pool_max,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        self.worker_pool = ConnectionPool(
            conninfo=settings.database_url,
            min_size=1,
            max_size=settings.worker_pool_max,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        if run_migrations:
            self.migrate()
            self.verify_identity_realm()

    def close(self) -> None:
        for pool in (self.api_pool, self.notify_pool, self.worker_pool):
            try:
                pool.close()
            except Exception:
                pass

    @contextmanager
    def connection(self, pool_name: str = "api") -> Iterator[psycopg.Connection[dict[str, Any]]]:
        pool = {
            "api": self.api_pool,
            "notify": self.notify_pool,
            "worker": self.worker_pool,
        }[pool_name]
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
        sql_files = sorted(mdir.glob("*.sql"))
        applied_now: list[str] = []
        with self.transaction("api") as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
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

    def verify_identity_realm(self) -> None:
        expected = self.settings.realm_key
        now = self.clock.now_utc()
        with self.transaction("api") as conn:
            row = conn.execute("SELECT realm_key FROM identity_realm WHERE id = 1 FOR UPDATE").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO identity_realm (id, realm_key, created_at) VALUES (1, %s, %s)",
                    (expected, now),
                )
            elif row["realm_key"] != expected:
                raise ValueError(
                    f"数据库所属的微信身份/商户或环境不符: existing={row['realm_key']} expected={expected}"
                )
