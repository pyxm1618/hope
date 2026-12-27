from __future__ import annotations

import secrets
from urllib.parse import urlsplit

import pytest

from app.hope import staging
from app.hope.staging import BLOCKED_ENV, STAGE_APPID, STAGE_MCHID, StagingError, stage_settings


@pytest.fixture
def offline_stage(monkeypatch, tmp_path):
    for name in BLOCKED_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "HOPE_STAGING_OFFLINE": "1", "APP_ENV": "test", "MOCK_MODE": "1", "WX_CHANNEL": "h5",
        "SMS_PROVIDER": "mock", "HOPE_STAGING_DB_HOST": "127.0.0.1", "HOPE_STAGING_HTTP_PORT": "8765",
        "HOPE_STAGING_DB_PORT": "55432", "HOPE_STAGING_SECRET_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    db, admin, app = (secrets.token_urlsafe(32) for _ in range(3))
    for name, value in dict(db_password=db, admin_password=admin, app_secret=app,
                            field_encryption_keys="stage=" + secrets.token_urlsafe(32)).items():
        path = tmp_path / name
        path.write_text(value)
        path.chmod(0o600)
    return tmp_path


def test_offline_settings_mint_only_the_dedicated_mock_realm(offline_stage):
    cfg = stage_settings()
    url = urlsplit(cfg.database_url)
    assert cfg.mock_mode and cfg.app_env == "test"
    assert cfg.ai_day_attempt_budget == (2 + 6) * 52
    assert cfg.wx_appid == STAGE_APPID and cfg.wxpay_mchid == STAGE_MCHID
    assert (url.hostname, url.port, url.path, url.username) == ("127.0.0.1", 55432, "/hope_stage_test", "hope_stage")
    assert cfg.public_base_url == "http://127.0.0.1:8765"
    assert cfg.sms_provider == "mock" and not cfg.deepseek_api_key and not cfg.base.wxpay_apiv3_key
    assert cfg.build_cipher().primary_key_id == "stage"


@pytest.mark.parametrize(("name", "value"), [
    ("APP_ENV", "production"), ("MOCK_MODE", "0"), ("SMS_PROVIDER", "tencent"),
    ("HOPE_STAGING_DB_HOST", "db.example.invalid"), ("DATABASE_URL", "postgresql://example.invalid"),
    ("PGHOSTADDR", "192.0.2.1"), ("WXPAY_APIV3_KEY", "ambient-configuration"),
])
def test_offline_profile_refuses_nonisolated_configuration(offline_stage, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(StagingError) as error:
        stage_settings()
    assert value not in str(error.value)


def test_missing_or_reused_synthetic_secret_fails_closed(offline_stage):
    (offline_stage / "admin_password").unlink()
    with pytest.raises(StagingError, match="admin_password"):
        stage_settings()
    (offline_stage / "admin_password").write_text((offline_stage / "db_password").read_text())
    with pytest.raises(StagingError, match="independent"):
        stage_settings()


@pytest.mark.parametrize(("tables", "objects", "realm", "migrate", "error"), [
    ((False, False), False, None, True, None),
    ((False, False), False, None, False, "not initialized"),
    ((False, False), True, None, True, "nonempty"),
    ((False, True), True, None, True, "nonempty"),
    ((True, True), True, ("other|live",), True, "does not match"),
    ((True, True), True, None, True, "identity realm is missing"),
    ((True, False), True, (staging.STAGE_REALM,), True, "no migration history"),
    ((True, True), True, (staging.STAGE_REALM,), True, None),
])
def test_stage_realm_preflight_before_any_ddl(offline_stage, monkeypatch, tables, objects, realm, migrate, error):
    class Reply(list):
        def fetchone(self):
            return self[0] if self else None

    class ReadOnlyConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query):
            assert query.lstrip().startswith("SELECT")
            for marker, rows in (
                ("current_database()", [(staging.DB_NAME, staging.DB_ROLE, 180001)]),
                ("to_regclass", [tables]),
                ("SELECT EXISTS", [(objects,)]),
                ("FROM public.identity_realm", [realm] if realm else []),
                ("FROM public.schema_migrations", []),
            ):
                if marker in query:
                    return Reply(rows)
            raise AssertionError(query)

    monkeypatch.setattr(staging.psycopg, "connect", lambda _dsn: ReadOnlyConnection())
    if error:
        with pytest.raises(StagingError, match=error):
            staging._check_db_target(stage_settings(), migrate=migrate)
    else:
        staging._check_db_target(stage_settings(), migrate=migrate)
