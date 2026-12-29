"""Explicit, credential-free-by-default runtime entry point for live deployments."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

from .live_preflight import emit_checks, inspect

APP_ROOT = Path(__file__).resolve().parents[2]
COMMANDS = {"check", "database", "migrate", "api", "worker", "alerts"}


def check_database(cfg, *, migration: bool, expected_role: str, post_migration: bool = False,
                   runtime_profile: str | None = None) -> None:
    """Inspect release scope and actual runtime table privileges without modifying the target."""
    import psycopg
    from .pg import MIGRATIONS_DIR

    packaged = {p.name for p in MIGRATIONS_DIR.glob("*.sql")}
    if not packaged:
        raise RuntimeError("migration bundle required")
    with psycopg.connect(cfg.database_url, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        search_path, username, login_role, can_create, powerful = conn.execute("""
            SELECT current_schema(), current_user, session_user, has_schema_privilege(current_user, 'public', 'CREATE'),
                   (SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_catalog.pg_roles WHERE rolname=current_user)
        """).fetchone()
        if search_path != "public" or username != expected_role or login_role != expected_role or powerful is not False or can_create != migration:
            raise RuntimeError("database role or default schema not valid for this release operation")
        conn.execute("SET LOCAL search_path = public")
        row = conn.execute("""SELECT current_setting('server_version_num')::int, pg_is_in_recovery(),
            to_regclass('public.identity_realm') IS NOT NULL, to_regclass('public.schema_migrations') IS NOT NULL""").fetchone()
        version, recovery, realm, ledger = row
        if not 180000 <= version < 190000 or recovery:
            raise RuntimeError("expected writable PostgreSQL 18 primary")
        if not realm and not ledger and migration and not post_migration:
            # Refuse to stamp a historical, unrelated or partially restored database.
            if conn.execute("""SELECT EXISTS(SELECT 1 FROM pg_namespace
                WHERE nspname NOT IN ('public','information_schema') AND nspname !~ '^pg_'
                UNION ALL SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace
                UNION ALL SELECT 1 FROM pg_proc WHERE pronamespace='public'::regnamespace
                UNION ALL SELECT 1 FROM pg_type WHERE typnamespace='public'::regnamespace)""").fetchone()[0]:
                raise RuntimeError("refuse nonempty, unidentified database")
            return
        if not (realm and ledger):
            raise RuntimeError("both realm and migration ledger required")
        if conn.execute("SELECT realm_key FROM public.identity_realm WHERE id=1").fetchone() != (cfg.realm_key,):
            raise RuntimeError("identity realm mismatch")
        existing = {r[0] for r in conn.execute("SELECT version FROM public.schema_migrations")}
        # On upgrade require a known prefix, not scattered holes. All processes use the same image.
        if not existing or sorted(existing) != sorted(packaged)[:len(existing)]:
            raise RuntimeError("unknown or discontinuous migration history")
        if (not migration or post_migration) and existing != packaged:
            raise RuntimeError("run matching migrator before bringing up the application")
        if not migration:
            login_profile = "worker" if expected_role.endswith("_worker") else "api"
            if runtime_profile is not None and (runtime_profile != "alerts" or login_profile != "worker"):
                raise RuntimeError("invalid runtime privilege profile")
            role=runtime_profile or login_profile
            verify_runtime_table_privileges(conn,role=role)
            if cfg.wx_unlock_profile:
                # This configuration expressly enables provider integration;
                # absent configuration never blocks financial workers.
                from .wechat_reminder import approved_profile
                profile=approved_profile(cfg)
                if not profile:raise RuntimeError("invalid WeChat unlock template or HTTPS return URL")
                from .wechat_permissions import ready
                if not ready(conn,role,once=profile.get("mode")=="one_time"):
                    raise RuntimeError("WeChat unlock permissions missing for "+role)


def verify_runtime_table_privileges(conn, *, role: str) -> None:
    if role == "alerts":
        from .alerts_permissions import ALERT_SCAN_COLUMNS, ALERT_SEQUENCE

        for table, permissions in ALERT_SCAN_COLUMNS.items():
            for permission, columns in permissions.items():
                if not conn.execute("""SELECT bool_and(has_column_privilege(current_user,to_regclass(%s),col,%s))
                        FROM unnest(%s::text[]) AS fields(col)""",
                        ("public."+table,permission,list(columns))).fetchone()[0]:
                    raise RuntimeError("runtime alert scan column privilege missing")
        if not conn.execute("SELECT has_sequence_privilege(current_user,to_regclass(%s),'USAGE')",
                            ("public."+ALERT_SEQUENCE,)).fetchone()[0]:
            raise RuntimeError("runtime alert scan sequence privilege missing")
        return

    from .worker_cleanup import CLEANUP_TARGETS

    expected = {
        "api": {
            "hope_h5_sessions": ("SELECT","INSERT","UPDATE","DELETE"),
            "hope_high_cost_windows": ("SELECT","INSERT","UPDATE"),
        },
        "worker": {table: ("SELECT","DELETE") for table, _, _ in CLEANUP_TARGETS},
    }[role]
    for table, privileges in expected.items():
        for privilege in privileges:
            has=conn.execute("SELECT has_table_privilege(current_user,to_regclass(%s),%s)",
                             ("public."+table,privilege)).fetchone()[0]
            if has is not True:
                raise RuntimeError("runtime table privilege missing")
    deadline_grants = {
        "api": (("seats", "write_deadline_at", "SELECT"), ("seats", "write_deadline_at", "UPDATE"),
                ("experiences", "claim_write_days", "SELECT"), ("experiences", "claim_write_days", "INSERT")),
        "worker": (("seats", "id", "SELECT"), ("seats", "experience_id", "SELECT"),
                   ("seats", "write_deadline_at", "SELECT"), ("seats", "updated_at", "UPDATE")),
    }
    for table, column, privilege in deadline_grants[role]:
        if not conn.execute("SELECT has_column_privilege(current_user,to_regclass(%s),%s,%s)",
                            ("public."+table,column,privilege)).fetchone()[0]:
            raise RuntimeError(f"runtime deadline privilege missing: {role} {table}.{column} {privilege}")
    if role=="worker":
        for column in ("id","product_version"):
            if not conn.execute("SELECT has_column_privilege(current_user,'public.orders',%s,'SELECT')",
                                (column,)).fetchone()[0]:
                raise RuntimeError("runtime order scope privilege missing")
        # PostgreSQL requires UPDATE on at least one column for SELECT FOR
        # UPDATE. Require the documented, narrowly scoped expiry-column grant.
        for table, _, column in CLEANUP_TARGETS:
            has=conn.execute("SELECT has_column_privilege(current_user,to_regclass(%s),%s,'UPDATE')",
                ("public."+table,column)).fetchone()[0]
            if has is not True:
                raise RuntimeError("runtime cleanup column privilege missing")


def planned_role(role: str) -> str:
    prefix = os.getenv("HOPE_LIVE_DB_ROLE_PREFIX", "")
    if not re.fullmatch("[a-z][a-z0-9_]{1,43}", prefix) or role not in {"migrate", "api", "worker"}:
        raise ValueError("invalid database role plan")
    return prefix + "_" + role


def run(command: str) -> int:
    if not emit_checks():
        return 2
    if command == "check":
        return 0
    gate = {"database": "HOPE_LIVE_ALLOW_DB_CHECK", "migrate": "HOPE_LIVE_ALLOW_MIGRATE",
            "api": "HOPE_LIVE_ALLOW_API", "worker": "HOPE_LIVE_ALLOW_WORKER", "alerts":"HOPE_LIVE_ALLOW_ALERTS"}[command]
    if os.getenv(gate) != "1":
        print(f"{gate}: BLOCKED", flush=True)
        return 2

    profile = os.getenv("HOPE_LIVE_DB_CHECK_ROLE", "api") if command == "database" else command
    role = "worker" if profile == "alerts" else profile
    try:
        if command == "database" and role == "migrate":
            raise ValueError("database check expects a runtime role")
        expected_role = planned_role(role)
    except ValueError:
        print("DATABASE_ROLE_PLAN: BLOCKED", flush=True)
        return 2
    # Config/approval failures and DATABASE are resolved before any vendor client is imported.
    phase = "DATABASE"
    try:
        from .config import load_hope_settings
        cfg = load_hope_settings()
        check_database(cfg, migration=command == "migrate", expected_role=expected_role,
                       runtime_profile="alerts" if profile == "alerts" else None)
        if command == "database":
            print("DATABASE: OK", flush=True)
            return 0
        if command == "migrate":
            from .pg import PgDatabase
            pg = PgDatabase(cfg,role="migration")
            try:
                check_database(cfg, migration=True, expected_role=expected_role, post_migration=True)
            finally:
                pg.close()
            print("DATABASE: OK", flush=True)
            return 0
        if command == "api":
            phase = "API"
            import uvicorn
            logging_config = str(APP_ROOT / "app/hope/http-logging.json")
            # Only one explicitly designated same-host TLS proxy can supply HTTPS scheme; no public port.
            config = uvicorn.Config("app.hope.release:application", factory=True, host="127.0.0.1", port=cfg.base.port,
                                    access_log=False, log_config=logging_config, forwarded_allow_ips="127.0.0.1",
                                    proxy_headers=True)
            server = uvicorn.Server(config)
            server.run()
            return 0 if server.started else 2
        if command=="alerts":
            phase="ALERTS"
            from .alerts_worker import main
            main(cfg=cfg)
            return 0
        phase = "WORKER"
        from .worker import main
        main(cfg=cfg, run_migrations=False)
        return 0
    except Exception:
        # Do not serialize paths, connection params, provider secrets or exceptions.
        print(f"{phase}: BLOCKED", flush=True)
        return 2


def application():
    if os.getenv("HOPE_LIVE_ALLOW_API") != "1" or any(s != "OK" for s in inspect().values()):
        raise RuntimeError("API startup not authorized or preflight blocked")
    from .config import load_hope_settings
    cfg = load_hope_settings()
    check_database(cfg, migration=False, expected_role=planned_role("api"))
    from .router import create_hope_app
    return create_hope_app(cfg, run_migrations=False)


def main() -> int:
    cmd = sys.argv[1:] or ["check"]
    if len(cmd) != 1 or cmd[0] not in COMMANDS:
        print("COMMAND: BLOCKED")
        return 2
    return run(cmd[0])


if __name__ == "__main__":
    raise SystemExit(main())
