"""Entrypoints for the isolated synthetic integration profile. Never enable providers here."""
from __future__ import annotations

import argparse
from dataclasses import replace
import logging
import os
from pathlib import Path
import signal
from tempfile import gettempdir
import threading
from time import time
from urllib.parse import quote

# This command is a synthetic entry point, never a caller of the production dotenv loader.
os.environ["HOPE_SKIP_DOTENV"] = "1"

import httpx
import psycopg
from fastapi.responses import JSONResponse
import uvicorn

from ..config import load_settings
from ..wechat_pay import WeChatPayGateway
from .ai_guide import MockAIGuideProvider
from .bill_jobs import run_local_daily_check, run_operational_alert_scan
from .config import AFTER_SALES_TERMS_VERSION
from .clock import BJ_TZ, Clock, checkout_unlock_date_window
from .config import ATTEMPTS_PER_PERSON, HopeSettings, load_hope_settings, validate_hope_settings
from .crypto import CryptoError
from .pg import MIGRATIONS_DIR, PgDatabase
from .router import create_hope_app
from .sms import MockSmsProvider, SmsReminderService
from .worker import run_worker_cycle

DB_NAME = "hope_stage_test"
DB_ROLE = "hope_stage"
STAGE_APPID = "wx_hope_synthetic"
STAGE_MCHID = "hope_synthetic"
STAGE_REALM = f"h5|{STAGE_APPID}|{STAGE_MCHID}|mock"
MODES = {"worker": 2, "bills-local": 60, "alerts-local": 10}
BLOCKED_ENV = {
    "DATABASE_URL", "PGHOST", "PGHOSTADDR", "PGPORT", "PGUSER", "PGDATABASE",
    "PGPASSWORD", "PGPASSFILE", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS",
    "WX_APPID", "WX_APPSECRET", "WXPAY_MCHID", "WXPAY_APIV3_KEY", "WXPAY_CERT_SERIAL_NO",
    "WXPAY_PRIVATE_KEY_PATH", "WXPAY_PUBLIC_KEY_ID", "WXPAY_PUBLIC_KEY_PATH",
    "KIMI_API_KEY", "DEEPSEEK_API_KEY", "SMS_SECRET_ID", "SMS_SECRET_KEY", "SMS_APP_ID",
    "ADMIN_PASSWORD", "APP_SECRET", "HOPE_ENCRYPTION_KEYS",
}
LOG = logging.getLogger("hope.staging")


class StagingError(RuntimeError):
    pass


def _port(name: str, default: int, min_value: int = 1024) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise StagingError(f"{name} must be a port number") from None
    if not min_value <= value <= 65535:
        raise StagingError(f"{name} must be between {min_value} and 65535")
    return value


def _secret(directory: Path, filename: str, minimum: int) -> str:
    try:
        value = (directory / filename).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeError):
        raise StagingError(f"Unreadable synthetic secret file: {filename}") from None
    if not minimum <= len(value) <= 256 or len(set(value)) < 8 or any(ord(c) < 33 for c in value):
        raise StagingError(f"Synthetic secret file is empty, weak or invalid: {filename}")
    return value


def stage_settings() -> HopeSettings:
    required = {"HOPE_STAGING_OFFLINE": "1", "APP_ENV": "test", "MOCK_MODE": "1", "WX_CHANNEL": "h5", "SMS_PROVIDER": "mock"}
    for name, value in required.items():
        if os.getenv(name) != value:
            raise StagingError(f"Offline profile requires {name}={value}")
    blocked = sorted(name for name in BLOCKED_ENV if os.getenv(name))
    if blocked:
        raise StagingError("Offline profile refuses ambient configuration: " + ", ".join(blocked))
    host = os.getenv("HOPE_STAGING_DB_HOST", "db")
    db_port = _port("HOPE_STAGING_DB_PORT", 5432)
    if host not in {"db", "127.0.0.1"} or (host == "db" and db_port != 5432):
        raise StagingError("Offline profile accepts only Compose db:5432 or a local 127.0.0.1 test instance")
    secrets_dir = Path(os.getenv("HOPE_STAGING_SECRET_DIR", "/run/secrets"))
    if not secrets_dir.is_absolute():
        raise StagingError("Synthetic secret directory must be an absolute path")
    db_pwd = _secret(secrets_dir, "db_password", 24)
    admin_pwd = _secret(secrets_dir, "admin_password", 24)
    app_secret = _secret(secrets_dir, "app_secret", 32)
    field_keys = _secret(secrets_dir, "field_encryption_keys", 48)
    if len({db_pwd, admin_pwd, app_secret}) != 3:
        raise StagingError("Synthetic DB, admin and session secret files must be independent")
    url = f"postgresql://{DB_ROLE}:{quote(db_pwd, safe='')}@{host}:{db_port}/{DB_NAME}?sslmode=disable&gssencmode=disable&connect_timeout=4&options=-csearch_path%3Dpublic"
    public_port = _port("HOPE_STAGING_HTTP_PORT", 8765)
    base = replace(load_settings(), mock_mode=True, wx_channel="h5", wx_appid=STAGE_APPID, wx_appsecret="",
                   wxpay_mchid=STAGE_MCHID, wxpay_apiv3_key="", enable_wx_shipping_upload=False,
                   admin_password=admin_pwd, app_secret=app_secret, public_base_url=f"http://127.0.0.1:{public_port}",
                   support_phone="", support_wechat="", allow_self_purchase_split=False, split_delay_seconds=65)
    cfg = replace(load_hope_settings(base, validate=False), app_env="test", database_url=url,
                  encryption_keys_raw=field_keys, split_delay_seconds=65,
                  ai_day_attempt_budget=(2 + 6) * ATTEMPTS_PER_PERSON,  # API and browser orders in staging-smoke
                  api_pool_min=1, api_pool_max=6, notify_pool_max=2, worker_pool_max=3,
                  deepseek_api_key="", deepseek_base_url="https://unused.invalid",
                  sms_provider="mock", sms_secret_id="", sms_secret_key="", sms_app_id="")
    validate_hope_settings(cfg)
    try:
        cfg.build_cipher()
    except CryptoError:
        raise StagingError("Invalid synthetic field_encryption_keys file") from None
    return cfg


def _check_db_target(cfg: HopeSettings, *, migrate: bool) -> None:
    # Verify the fixed synthetic realm before creating PgDatabase or allowing migration DDL.
    if cfg.realm_key != STAGE_REALM:
        raise StagingError("Offline staging requires the dedicated mock identity realm")
    try:
        with psycopg.connect(cfg.database_url) as conn:
            row = conn.execute("SELECT current_database(), current_user, current_setting('server_version_num')::int").fetchone()
            if row is None or row[:2] != (DB_NAME, DB_ROLE) or not 180000 <= row[2] < 190000:
                raise StagingError("Stage database must be the dedicated test database on PostgreSQL 18")
            has_realm, has_migrations = conn.execute(
                "SELECT to_regclass('public.identity_realm') IS NOT NULL, "
                "to_regclass('public.schema_migrations') IS NOT NULL"
            ).fetchone()
            if not has_realm:
                if not migrate:
                    raise StagingError("Stage schema is not initialized; run the matching migrator first")
                # A new PG database has an empty public schema. Any legacy data/object invalidates
                # automatic initialization, including a migration ledger with a missing realm.
                has_user_objects = conn.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_namespace
                        WHERE nspname NOT IN ('public', 'information_schema') AND nspname !~ '^pg_'
                        UNION ALL
                        SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace
                        UNION ALL
                        SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace
                        UNION ALL
                        SELECT 1 FROM pg_type WHERE typnamespace = 'public'::regnamespace
                    )
                """).fetchone()[0]
                if has_migrations or has_user_objects:
                    raise StagingError("Stage database is nonempty but has no identity realm; restore a matching isolated backup")
                return

            realm = conn.execute("SELECT realm_key FROM public.identity_realm WHERE id=1").fetchone()
            if realm != (STAGE_REALM,):
                raise StagingError("Stage database identity realm is missing or does not match the offline mock realm")
            if not has_migrations:
                raise StagingError("Stage database has an identity realm but no migration history")
            applied = {entry[0] for entry in conn.execute("SELECT version FROM public.schema_migrations")}
            if applied - {file.name for file in MIGRATIONS_DIR.glob("*.sql")}:
                raise StagingError("Stage database has migrations newer than this image; restore its matching backup")
    except psycopg.Error:
        raise StagingError("Cannot inspect the isolated staging PostgreSQL") from None


def _check_schema(pg: PgDatabase) -> None:
    expected = {file.name for file in MIGRATIONS_DIR.glob("*.sql")}
    with pg.transaction("api") as conn:
        actual = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    if not expected or actual != expected:
        raise StagingError("Stage migration history differs from this image; run the matching migrator or restore its backup")


def _heartbeat(role: str) -> Path:
    return Path(gettempdir()) / f"hope-stage-{role}.heartbeat"


def _supervise(role: str, pg: PgDatabase, cfg: HopeSettings, clock: Clock, *, once: bool = False) -> None:
    if role == "worker":
        pay = WeChatPayGateway(cfg.base)
        sms = SmsReminderService(pg, cfg.build_cipher(), cfg, clock, provider=MockSmsProvider())
        task = lambda: run_worker_cycle(pg, pay, sms, cfg, clock)
    elif role == "bills-local":
        task = lambda: run_local_daily_check(pg, cfg, clock)
    else:
        task = lambda: run_operational_alert_scan(pg, cfg, clock)

    stopping = threading.Event()
    if not once:
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_args: stopping.set())
    LOG.info("Offline staging %s started", role)
    while not stopping.is_set():
        try:
            task()
        except Exception:
            # Don't log financial identifiers or input payloads; the heartbeat remains stale on failure.
            LOG.error("Offline staging %s cycle failed; see staging health and database logs", role)
            if once:
                raise StagingError(f"{role} cycle failed") from None
        else:
            if once:
                LOG.info("Offline staging %s cycle verified", role)
                return
            _heartbeat(role).touch()
        stopping.wait(MODES[role])


def _api(cfg: HopeSettings, container: bool) -> None:
    app = create_hope_app(cfg, ai_provider=MockAIGuideProvider(), sms_provider=MockSmsProvider(), run_migrations=False)

    @app.get("/readyz")
    def readyz():
        try:
            _check_schema(app.state.hope_pg)
        except (StagingError, psycopg.Error):
            return JSONResponse({"ready": False}, status_code=503, headers={"Cache-Control": "no-store"})
        return JSONResponse({"ready": True, "mode": "synthetic"}, headers={"Cache-Control": "no-store"})

    try:
        _check_schema(app.state.hope_pg)
        uvicorn.run(app, host="0.0.0.0" if container else "127.0.0.1", port=8000, proxy_headers=False,
                    access_log=False)
    finally:
        app.state.hope_pg.close()


def _local_api():
    return httpx.Client(base_url="http://127.0.0.1:8000", timeout=3, trust_env=False, follow_redirects=True)


def _check(role: str) -> None:
    if role == "api":
        with _local_api() as client:
            response = client.get("/readyz")
            if response.status_code != 200 or response.json() != {"ready": True, "mode": "synthetic"}:
                raise StagingError("Synthetic API is not ready")
    else:
        try:
            age = time() - _heartbeat(role).stat().st_mtime
        except FileNotFoundError:
            raise StagingError("Synthetic worker has not finished a cycle") from None
        if not 0 <= age <= {"worker": 90, "bills-local": 150, "alerts-local": 35}[role]:
            raise StagingError("Synthetic worker heartbeat is stale")


def _smoke(cfg: HopeSettings) -> None:
    # Run from the API container (or beside the equivalent local process). Credentials/payloads never printed.
    from uuid import uuid4

    with _local_api() as client:
        def response(r, label, status=200):
            if r.status_code != status:
                raise StagingError(f"Synthetic smoke failed: {label} returned HTTP {r.status_code}")
            return r

        response(client.get("/readyz"), "readiness")
        admin = "/api/hope/admin"
        response(client.get(admin + "/session"), "anonymous admin", 401)
        origin = {"Origin": cfg.public_base_url}
        adm = response(client.post(admin + "/login", headers=origin, json={"password": cfg.admin_password}), "admin sign-in").json()
        mutation = {**origin, "X-CSRF-Token": adm["csrf_token"]}
        response(client.post(admin + "/logout", headers=origin), "missing anti-CSRF", 403)
        response(client.post(admin + "/logout", headers=mutation), "signed logout")
        response(client.get(admin + "/session"), "revoked session", 401)

        ref = uuid4().hex
        response(client.get("/h5", params={"mock_openid": "wx_stage_smoke_" + ref}), "synthetic WeChat identity")
        session = response(client.get("/api/hope/session"), "customer session").json()
        headers = {"X-Hope-CSRF": session["csrf"]}
        now = Clock().now_utc()
        quote_day = now.astimezone(BJ_TZ).date()
        _, _, unlock, _ = checkout_unlock_date_window(now, cfg.order_expire_minutes)
        order = response(client.post("/api/hope/orders", headers=headers, json={
            "quote_day": quote_day.isoformat(), "seat_count": 2, "unlock_date": unlock.isoformat(),
            "checkout_intent": ref, "terms_version":AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True,
        }), "synthetic checkout").json()
        pay_path = "/api/hope/mock/pay-success/" + order["out_trade_no"]
        a = response(client.post(pay_path, headers=headers, json={}), "first mock confirmation").json()
        b = response(client.post(pay_path, headers=headers, json={}), "duplicate mock confirmation").json()
        if a.get("pay_status") != "PAID" or not a.get("experience_id") or a["experience_id"] != b.get("experience_id"):
            raise StagingError("Synthetic confirmations did not converge on one paid experience")
        wishes = response(client.get("/api/hope/wishes/mine"), "synthetic writable seat").json()["items"]
        if len(wishes) != 1:
            raise StagingError("Synthetic checkout did not produce exactly one buyer wish")
    print("PASS: readiness, admin session revocation, mock H5 identity, synthetic checkout, single entitlement")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate")
    commands.add_parser("api").add_argument("--container", action="store_true")
    commands.add_parser("smoke")
    commands.add_parser("check").add_argument("role", choices=["api", *MODES])
    for role in MODES:
        commands.add_parser(role).add_argument("--once", action="store_true")
    args = cli.parse_args()
    try:
        if args.command == "check":
            _check(args.role)
            return
        cfg = stage_settings()
        if args.command == "api" and args.container and os.getenv("HOPE_STAGING_DB_HOST", "db") != "db":
            raise StagingError("Container API bind is restricted to the private Compose service graph")
        _check_db_target(cfg, migrate=args.command == "migrate")
        if args.command == "smoke":
            _smoke(cfg)
        elif args.command == "api":
            _api(cfg, args.container)
        else:
            clock = Clock()
            pg = PgDatabase(cfg, clock=clock, run_migrations=args.command == "migrate")
            try:
                _check_schema(pg)
                if args.command != "migrate":
                    _supervise(args.command, pg, cfg, clock, once=args.once)
                else:
                    LOG.info("Offline staging schema is ready")
            finally:
                pg.close()
    except (StagingError, ValueError, httpx.HTTPError, psycopg.Error) as exc:
        cli.exit(1, f"Offline staging refused: {exc if isinstance(exc, StagingError) else 'check the local database and synthetic profile configuration'}\n")


if __name__ == "__main__":
    main()
