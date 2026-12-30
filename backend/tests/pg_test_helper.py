from __future__ import annotations

import os
import secrets
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import psycopg

from app.config import Settings
from app.hope.config import ATTEMPTS_PER_PERSON, HopeSettings

DEFAULT_TEST_DB_URL = os.getenv("TEST_DATABASE_URL", "postgresql://localhost/hope_test")


def create_historical_order(pg, pay_gw, cfg, clock, **kwargs):
    """Seed pre-0055 full purchases for tests that need multiple historical orders."""
    from unittest.mock import patch
    from app.hope import orders

    assert pg.settings.mock_mode and cfg.mock_mode and pay_gw.settings.mock_mode
    assert not kwargs.get("gift_only")
    with patch.object(orders, "_check_new_purchase", return_value=None):
        return orders.create_order(pg, pay_gw, cfg, clock, **kwargs)


def _assert_safe_test_db_url(db_url: str) -> str:
    """
    Safety guard (fixes I08):
    1) Reject URI query param override (?dbname=...) unless it also ends with '_test'.
    2) Verify ACTUAL connected database via PostgreSQL `SELECT current_database()` ends with '_test'
       BEFORE running ANY DDL! Never drops 'public'.
    """
    parsed = urlparse(db_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    override_db = params.get("dbname", "").strip()
    path_db = (parsed.path or "").lstrip("/")
    effective_url_db = override_db or path_db
    if not effective_url_db.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run integration test against non-test database {effective_url_db!r}; "
            "TEST_DATABASE_URL must target a database ending with '_test'"
        )
    return db_url


def _with_search_path(db_url: str, schema: str) -> str:
    parsed = urlparse(db_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing_opts = params.get("options", "").strip()
    sp_opt = f"-c search_path={schema}"
    params["options"] = f"{existing_opts} {sp_opt}".strip() if existing_opts else sp_opt
    return urlunparse(parsed._replace(query=urlencode(params, quote_via=quote)))


@contextmanager
def isolated_test_schema(base_url: str = DEFAULT_TEST_DB_URL) -> Iterator[str]:
    """
    Create an isolated random schema 'hope_test_<hex>' inside the verified *_test database,
    yield a PostgreSQL DSN with search_path pinned to that schema, and drop ONLY that
    ephemeral schema on exit. Never touches 'public'.
    """
    safe_base = _assert_safe_test_db_url(base_url)
    schema = f"hope_test_{secrets.token_hex(6)}"
    with psycopg.connect(safe_base, autocommit=True) as conn:
        actual_db = conn.execute("SELECT current_database()").fetchone()[0]
        if not str(actual_db).endswith("_test"):
            raise RuntimeError(f"Connected database {actual_db!r} does not end with '_test'; aborting DDL")
        conn.execute(f"CREATE SCHEMA {schema}")
    try:
        yield _with_search_path(safe_base, schema)
    finally:
        with psycopg.connect(safe_base, autocommit=True) as conn:
            actual_db = conn.execute("SELECT current_database()").fetchone()[0]
            if str(actual_db).endswith("_test"):
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def make_test_hope_settings(database_url: str, **overrides) -> HopeSettings:
    base_overrides = overrides.pop("base_overrides", {})
    base_kwargs = dict(
        mock_mode=True,
        port=8000,
        public_base_url="http://127.0.0.1:8000",
        db_path=os.devnull,
        app_secret="test-secret-key-for-hope-123456",
        admin_password="admin-test-password-123",
        commission_bps=3000,
        allow_self_purchase_split=False,
        split_delay_seconds=65,
        order_expire_minutes=15,
        support_wechat="hope_cs",
        support_phone="13800138000",
        wx_appid="wx1234567890abcdef",
        wx_appsecret="mock_secret",
        wx_subscribe_template_id="",
        wx_subscribe_fields="",
        enable_wx_shipping_upload=False,
        wxpay_mchid="1600001234",
        wxpay_apiv3_key="1" * 32,
        wxpay_cert_serial_no="SERIAL123456",
        wxpay_private_key_path=os.devnull,
        wxpay_public_key_id="",
        wxpay_public_key_path=os.devnull,
        wxpay_cert_dir=os.devnull,
        wx_channel="h5",
    )
    base_kwargs.update(base_overrides)
    base = Settings(**base_kwargs)
    # Explicit test defaults: do not inherit locally configured providers, keys, or timing.
    data = dict(
        base=base, app_env="test", database_url=database_url, api_pool_min=2,
        api_pool_max=12, notify_pool_max=4, worker_pool_max=6, encryption_keys_raw="",
        fixed_commission_fen=300, merchant_max_split_bps=3000, estimated_fee_bps=90,
        split_delay_seconds=base.split_delay_seconds, order_expire_minutes=base.order_expire_minutes,
        deepseek_api_key="", deepseek_base_url="https://example.invalid", deepseek_model="test-model",
        deepseek_timeout_seconds=15.0, ai_max_concurrency=8, ai_day_attempt_budget=8 * ATTEMPTS_PER_PERSON, sms_provider="mock",
        sms_secret_id="", sms_secret_key="", sms_app_id="", sms_sign_name="",
        sms_template_id_verify="", sms_template_id_unlock="", sms_verify_day_budget=100,
    )
    data.update(overrides)
    return HopeSettings(**data)


def observed_draft_version(pg, seat_id: int) -> int:
    """Test-side equivalent of reading the version shown to a user before confirming."""
    with pg.transaction("api") as conn:
        row = conn.execute("SELECT draft_version FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
        assert row is not None
        return int(row["draft_version"])


def invite_test_friend(pg, cfg, clock, owner_id, eid, *, index=0, label="朋友", body="给朋友的祝愿", sender="买家"):
    from app.hope.experiences import create_self_write_invite, list_sent_seats

    seat = list_sent_seats(pg, clock, buyer_user_id=owner_id, experience_id=eid)["seats"][index]
    return create_self_write_invite(
        pg, cfg.build_cipher(), clock, buyer_user_id=owner_id, seat_id=seat["seat_id"],
        expected_seat_version=seat["seat_version"], confirmed_explicitly=True,
        sender_display_name=sender, recipient_label=label, attached_note_body=body,
    )


def seal_test_friend(pg, cfg, clock, user_id, invite, *, body="给买家的祝愿", signature="朋友"):
    from app.hope.experiences import confirm_seal_wish, save_reply

    cipher = cfg.build_cipher()
    seat_id = invite["seat_id"]
    version = guide_test_wish(pg, cfg, clock, user_id, seat_id)
    reply = save_reply(
        pg, cipher, clock, user_id=user_id, seat_id=seat_id, invite_id=invite["invite_id"],
        expected_draft_version=version, expected_reply_version=0, body=body, signature=signature,
    )
    return confirm_seal_wish(
        pg, cipher, clock, user_id=user_id, seat_id=seat_id, confirmed_explicitly=True,
        expected_draft_version=version, expected_invite_id=invite["invite_id"],
        expected_reply_version=reply["reply_version"],
    )


def complete_test_erasure(pg, clock, user_id, experience_id):
    from app.hope.experiences import delete_own_private_content
    from app.hope.privacy_cases import scoped_delete

    request = delete_own_private_content(
        pg, clock, user_id=user_id, experience_id=experience_id, impact_acknowledged=True,
    )
    assert request["status"] == "PENDING"
    with pg.transaction() as conn:
        result = scoped_delete(conn, uid=user_id, eid=experience_id, request_no=request["request_no"],
                               now=clock.now_utc(), actor="fixture")
    assert result["status"] == "COMPLETED"
    return result


def guide_test_wish(pg, cfg, clock, user_id, seat_id):
    from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
    service = AIGuideService(pg, cfg.build_cipher(), cfg, clock, provider=MockAIGuideProvider())
    result = service.submit_turn(user_id=user_id, seat_id=seat_id, request_id="test-initial",
                                 user_input="我想坚持记日记", finish_now=True)
    assert result["type"] == "draft"
    return result["draft_version"]


def seal_test_buyer(pg, cfg, clock, user_id, experience_id):
    from app.hope.experiences import confirm_seal_wish
    with pg.transaction("api") as conn:
        seat = conn.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'", (experience_id,)).fetchone()
    version = guide_test_wish(pg, cfg, clock, user_id, seat["id"])
    return confirm_seal_wish(pg, cfg.build_cipher(), clock, user_id=user_id, seat_id=seat["id"],
                             expected_draft_version=version, confirmed_explicitly=True)
