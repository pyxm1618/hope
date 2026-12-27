"""Defensive acceptance for current checkout, private cards and date display."""
from datetime import datetime, timezone
import hashlib

from fastapi.testclient import TestClient

from app.hope import experiences
from app.hope.ai_guide import strip_pii
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings, observed_draft_version
from tests.test_hope_m3_experiences import _buy_legacy_experience
from tests.test_hope_m5_http_e2e import _csrf, _enter


def test_share_configuration_and_author_owned_downloads():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        cipher = cfg.build_cipher()
        with TestClient(app, base_url=cfg.public_base_url) as client:
            owner_session = _enter(client, "/h5", "fixture-author")
            with pg.transaction() as conn:
                owner = resolve_or_create_user(conn, cfg, openid="fixture-author", now=clock.now_utc())
            result = _buy_legacy_experience(pg, app.state.hope_pay_gw, cfg, clock, owner)
            exp = result["experience_id"]
            guest_seat = experiences.list_sent_seats(pg, clock, buyer_user_id=owner["id"], experience_id=exp)["seats"][0]["seat_id"]
            gift = experiences.seal_gifted_wish(pg, cipher, clock, buyer_user_id=owner["id"], seat_id=guest_seat,
                author_display_name="模拟赠送者", recipient_label="模拟收件人", buyer_private_memo="",
                body="本地无隐私合成礼物")
            own_seat = experiences.list_my_wishes(pg, clock, user_id=owner["id"])["items"][0]["my_seat_id"]
            experiences.save_wish_draft(pg, cipher, clock, user_id=owner["id"], seat_id=own_seat, wish_text="本地合成愿望")
            seal = experiences.confirm_seal_wish(pg, cipher, clock, user_id=owner["id"], seat_id=own_seat,
                expected_draft_version=observed_draft_version(pg, own_seat), confirmed_explicitly=True)
            tokens = {"gift": gift["card_token"], "blessing": seal["blessing_card_token"]}
            urls = {
                "gift": f"/api/hope/cards/gift/{gift['gift_id']}/qr.png?revision="+hashlib.sha256(tokens["gift"].encode("ascii")).hexdigest()[:24],
                "blessing": f"/api/hope/cards/blessing/{seal['sealed_wish_id']}/qr.png",
            }
            assert all(tokens[k] not in u for k, u in urls.items())
            share = "/api/hope/jssdk-config"
            permitted = client.post(share, json={"page_url": cfg.public_base_url + "/h5/app?view=home"},
                                    headers=_csrf(owner_session))
            assert permitted.status_code == 200
            for disallowed in ("https://unrelated.example/h5/app?view=home", cfg.public_base_url + "/h5/app?view=gift"):
                blocked = client.post(share, json={"page_url": disallowed}, headers=_csrf(owner_session))
                assert blocked.status_code == 400 and blocked.json().get("signature") is None
            for kind, token in tokens.items():
                r = client.get(urls[kind])
                assert r.status_code == 200 and r.headers["content-type"] == "image/png"
                assert r.content.startswith(b"\x89PNG") and "no-store" in r.headers["cache-control"]
                assert client.get("/api/hope/cards/qr.png", params={"kind": kind, "token": token}).status_code == 404

            _enter(client, "/h5", "fixture-viewer")
            assert client.get("/api/hope/blessings/" + tokens["blessing"]).json()["status"] == "OPEN"
            assert client.get("/api/hope/gifts/card/" + tokens["gift"]).json()["status"] == "APPLICABLE"
            for kind, token in tokens.items():
                blocked = client.get(urls[kind])
                assert blocked.status_code == 404

            # Reissue cannot silently make an older shared image URL point at a
            # different gift token, even for the original author.
            owner_session = _enter(client, "/h5", "fixture-author")
            reissued = client.post(f"/api/hope/gifts/{gift['gift_id']}/reissue",
                                   headers=_csrf(owner_session)).json()
            assert reissued["card_token"] not in reissued["qr_png_url"]
            assert client.get(urls["gift"]).status_code == 404
            urls["gift"] = reissued["qr_png_url"]
            assert client.get(urls["gift"]).status_code == 200
            assert client.get(urls["gift"].split("?")[0]).status_code == 404

            # Issued QR links also stop being re-exportable when the card is no longer in use.
            clock.set(datetime(2027, 12, 24, 1, 0, tzinfo=BJ_TZ))
            _enter(client, "/h5", "fixture-author")
            for kind, token in tokens.items():
                assert client.get(urls[kind]).status_code == 404


def test_invite_image_exports_are_bound_to_the_sender_and_active_original():
    from tests.test_hope_frontend_receipts import user, buy

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        with TestClient(app, base_url=cfg.public_base_url) as c:
            author = _enter(c, "/h5", "qr-fixture-author")
            owner = user(app.state, clock, "qr-fixture-author")
            exp = buy(app.state, clock, owner)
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
            for suffix in ("", "?compact=1"):
                result = c.get(image+suffix)
                assert result.status_code == 200 and result.content.startswith(b"\x89PNG") and "no-store" in result.headers["cache-control"]
            old = c.get("/api/hope/cards/qr.png", params={"kind":"invite", "token":card["token"]})
            assert old.status_code == 404 and "no-store" in old.headers["cache-control"]
            _enter(c, "/h5", "qr-fixture-not-owner")
            for suffix in ("", "?compact=1"):
                result = c.get(image+suffix)
                assert result.status_code == 404 and "no-store" in result.headers["cache-control"]
            public = c.get("/api/hope/cards/qr.png", params={"kind":"product_intro"})
            assert public.status_code == 200 and public.content.startswith(b"\x89PNG")
            author = _enter(c, "/h5", "qr-fixture-author")
            assert c.post(f"/api/hope/seats/{row['seat_id']}/invite/revoke", headers=_csrf(author),
                          params={"expected_seat_version":seat()["seat_version"]}, json={}).status_code == 200
            assert c.get(image).status_code == 404 and c.get(image+"?compact=1").status_code == 404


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
