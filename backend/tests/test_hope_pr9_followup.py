"""Defensive acceptance for current checkout, private cards and date display."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.hope import experiences
from app.hope.ai_guide import strip_pii
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, invite_test_friend
from tests.test_hope_m4_ai_sms_ops import _buy_paid
from tests.test_hope_m5_http_e2e import _csrf, _enter


def test_share_configuration_and_author_owned_downloads():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url) as client:
            owner_session = _enter(client, "/h5", "fixture-author")
            with pg.transaction() as conn:
                owner = resolve_or_create_user(conn, cfg, openid="fixture-author", now=clock.now_utc())
            result = _buy_paid(pg, app.state.hope_pay_gw, cfg, clock, owner)
            invite = invite_test_friend(pg, cfg, clock, owner["id"], result["experience_id"])
            url = f"/api/hope/cards/invite/{invite['invite_id']}/qr.png"
            assert invite["token"] not in url
            share = "/api/hope/jssdk-config"
            permitted = client.post(share, json={"page_url": cfg.public_base_url + "/h5/app?view=home"},
                                    headers=_csrf(owner_session))
            assert permitted.status_code == 200
            for disallowed in ("https://unrelated.example/h5/app?view=home", cfg.public_base_url + "/h5/app?view=unknown"):
                blocked = client.post(share, json={"page_url": disallowed}, headers=_csrf(owner_session))
                assert blocked.status_code == 400 and blocked.json().get("signature") is None
            r = client.get(url)
            assert r.status_code == 200 and r.headers["content-type"] == "image/png"
            assert r.content.startswith(b"\x89PNG") and "no-store" in r.headers["cache-control"]
            _enter(client, "/h5", "fixture-viewer")
            assert client.get(url).status_code == 404
            _enter(client, "/h5", "fixture-author")
            clock.advance(days=30)
            _enter(client, "/h5", "fixture-author")
            assert client.get(url).status_code == 404


def test_invite_image_exports_are_bound_to_the_sender_and_active_original():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as c:
            author = _enter(c, "/h5", "qr-fixture-author")
            with app.state.hope_pg.transaction() as conn:
                owner = resolve_or_create_user(conn, cfg, openid="qr-fixture-author", now=clock.now_utc())
            exp = _buy_paid(app.state.hope_pg, app.state.hope_pay_gw, cfg, clock, owner)["experience_id"]
            def seat():
                return experiences.list_sent_seats(app.state.hope_pg, clock, buyer_user_id=owner["id"], experience_id=exp)["seats"][0]
            row = seat()
            created = c.post(f"/api/hope/seats/{row['seat_id']}/invite", headers=_csrf(author),
                json={"sender_display_name":"合成赠礼人", "recipient_label":"合成收礼人",
                      "attached_note_body":"本地合成祝愿", "expected_seat_version":row["seat_version"],
                      "confirmed_explicitly":True})
            assert created.status_code == 200
            card = created.json()
            image = card["qr_png_url"]
            assert image == f"/api/hope/cards/invite/{card['invite_id']}/qr.png" and card["token"] not in image
            for suffix in ("", "?compact=1", "?card=1"):
                result = c.get(image+suffix)
                assert result.status_code == 200 and result.content.startswith(b"\x89PNG") and "no-store" in result.headers["cache-control"]
                assert "本地合成祝愿".encode() not in result.content
                if suffix == "?card=1":
                    import io
                    from PIL import Image
                    with Image.open(io.BytesIO(result.content)) as png:
                        assert png.size == (1050, 1380) and png.format == "PNG"
                        assert not png.text
            old = c.get("/api/hope/cards/qr.png", params={"kind":"invite", "token":card["token"]})
            assert old.status_code == 404 and "no-store" in old.headers["cache-control"]
            _enter(c, "/h5", "qr-fixture-not-owner")
            for suffix in ("", "?compact=1", "?card=1"):
                result = c.get(image+suffix)
                assert result.status_code == 404 and "no-store" in result.headers["cache-control"]
            public = c.get("/api/hope/cards/qr.png", params={"kind":"product_intro"})
            assert public.status_code == 200 and public.content.startswith(b"\x89PNG")
            author = _enter(c, "/h5", "qr-fixture-author")
            assert c.post(f"/api/hope/seats/{row['seat_id']}/invite", headers=_csrf(author),
                json={"sender_display_name":"原署名", "recipient_label":"别的朋友",
                      "attached_note_body":"第二张卡", "expected_seat_version":seat()["seat_version"],
                      "confirmed_explicitly":True}).status_code == 409
            assert c.get(image).status_code == 200 and c.get(image+"?compact=1").status_code == 200
            clock.advance(days=31)
            assert c.get(image+"?card=1").status_code == 404


def test_local_booking_year_and_model_redaction():
    local_new_year = datetime(2027, 1, 1, 0, 1, tzinfo=BJ_TZ)
    assert experiences._gen_ticket_no(local_new_year.astimezone(timezone.utc)).startswith("HOPE-2027-")
    sample = "保持愿望原文 +86 139 0000 0000，110000 20000101 000X，writer@example.invalid"
    assert strip_pii(sample) == "保持愿望原文 [手机号已脱敏]，[身份号码已脱敏]，[邮箱已脱敏]"
    ordinary = "愿望用全角字：２０２７，旅行依旧。"
    assert strip_pii(ordinary) == ordinary
    assert strip_pii("仅试验：（＋８６） １３９  ００００ ００００") == "仅试验：[手机号已脱敏]"


def test_runtime_pool_connection_settings_in_disposable_postgres():
    import psycopg
    from psycopg_pool import ConnectionPool
    from app.hope.pg import _configure_live_connection

    with isolated_test_schema() as dsn, ConnectionPool(dsn, min_size=1, max_size=2,
                configure=_configure_live_connection, check=ConnectionPool.check_connection, open=True) as pool:
        with pool.connection() as conn:
            assert conn.execute("SHOW statement_timeout").fetchone() == ("1min",)
            assert conn.execute("SHOW lock_timeout").fetchone() == ("10s",)
            assert conn.execute("SHOW idle_in_transaction_session_timeout").fetchone() == ("1min",)
            assert isinstance(conn, psycopg.Connection)

def test_aad_verifier_neither_applies_missing_sql_nor_repairs_the_ledger():
    import pytest
    from app.hope.crypto_migrate import migrate_legacy_ciphertexts_to_field_aad
    from app.hope.pg import PgDatabase

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        pg = PgDatabase(cfg, clock=clock)
        try:
            assert not any(migrate_legacy_ciphertexts_to_field_aad(pg, cfg.build_cipher(), clock, verify_only=True).values())
            # The fixture temporarily marks an already-installed migration pending.
            # A verifier must refuse it, not apply anything or reset the ledger.
            with pg.transaction() as con:
                con.execute("DELETE FROM schema_migrations WHERE version=%s", ("0029_checkout_qualification_context.sql",))
            with pytest.raises(RuntimeError, match="仅校验不会执行"):
                migrate_legacy_ciphertexts_to_field_aad(pg, cfg.build_cipher(), clock, verify_only=True)
            with pg.transaction() as con:
                assert con.execute("SELECT version FROM schema_migrations WHERE version=%s",
                    ("0029_checkout_qualification_context.sql",)).fetchone() is None
        finally:
            pg.close()
