from __future__ import annotations

import gzip
import hashlib
import io
import json
import time
from datetime import date, datetime
from email.message import Message

import pytest
from fastapi.testclient import TestClient

from app import wechat_bill_download as wire
from app.hope.bill_live_jobs import fetch_official_statement
from app.hope.bill_reconcile import apply_bill, bill_status
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_operator_bills import DAY, _csv, _txfile

PUB = "PUB_KEY_ID_TEST"
FILE = "https://api.mch.weixin.qq.com/v3/billdownload/file?token=synthetic-only%2Babc"


class Core:
    _public_key_id = PUB
    _mchid = "test-mch"
    _cert_serial_no = "test-serial"
    _private_key = object()

    def _verify_signature(self, headers, body):
        assert headers["wechatpay-serial"] == PUB
        return headers["wechatpay-signature"] == "fixture-ok"


class Response(io.BytesIO):
    def __init__(self, status, body, headers=()):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        for name, value in headers:
            self.headers[name] = value


def _metadata(blob, *, url=FILE, pub=PUB, signature="fixture-ok", digest=None, **extra):
    return Response(200, json.dumps({"hash_type": "SHA1", "hash_value": digest or hashlib.sha1(blob).hexdigest(),
                                    "download_url": url, **extra}).encode(), [
        ("Wechatpay-Serial", pub), ("Wechatpay-Signature", signature),
        ("Wechatpay-Timestamp", str(int(time.time()))), ("Wechatpay-Nonce", "fixture-nonce"),
        ("Wechatpay-Signature-Type", "WECHATPAY2-SHA256-RSA2048")],
    )


def _transport(monkeypatch, responses):
    requests = []
    signed = []

    class Connection:
        def __init__(self, host, *, context, timeout):
            assert host == wire.HOST and context.check_hostname
            self.response = responses.pop(0)

        def set_debuglevel(self, n):
            assert n == 0

        def request(self, method, path, headers):
            assert method == "GET" and headers["Authorization"] == "test-auth"
            requests.append(path)

        def getresponse(self):
            return self.response

        def close(self):
            pass

    def signer(path, method, mchid, serial, key):
        assert method == "GET" and mchid == "test-mch" and serial == "test-serial"
        signed.append(path)
        return "test-auth"

    monkeypatch.setattr(wire.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(wire, "build_authorization", signer)
    return requests, signed


@pytest.mark.parametrize("kind", ["TRANSACTION", "SPLIT"])
def test_download_metadata_signature_fixed_target_and_exact_signed_path(monkeypatch, kind):
    raw = b"verified fixture text"
    compressed = gzip.compress(raw)
    statement_digest = hashlib.sha1(raw).hexdigest()
    requests, signed = _transport(monkeypatch, [
        _metadata(compressed, digest=statement_digest), Response(200, compressed)
    ])
    assert wire.WeChatOfficialBills(Core(), PUB).fetch(kind, date(2026, 12, 24)) == raw
    expected = "/v3/bill/tradebill?bill_date=2026-12-24&bill_type=ALL" if kind == "TRANSACTION" else (
        "/v3/profitsharing/bills?bill_date=2026-12-24")
    assert requests == signed == [expected, "/v3/billdownload/file?token=synthetic-only%2Babc"]


def test_gzip_transaction_digest_must_match_decoded_statement():
    raw = b"synthetic billing row"
    compressed = gzip.compress(raw)
    with pytest.raises(wire.OfficialBillError, match="INTEGRITY_FAILED"):
        wire._verified_csv(compressed, hashlib.sha1(compressed).hexdigest(), "TRANSACTION")


@pytest.mark.parametrize("url", [
    "https://wrong.invalid/v3/billdownload/file?token=synthetic",
    "https://api.mch.weixin.qq.com@wrong.invalid/v3/billdownload/file?token=synthetic",
    "http://api.mch.weixin.qq.com/v3/billdownload/file?token=synthetic",
    "https://api.mch.weixin.qq.com/v3/certificates?token=synthetic",
    "https://api.mch.weixin.qq.com:443/v3/billdownload/file?token=synthetic",
    FILE + "&redirect=other.invalid",
])
def test_bad_targets_are_neither_signed_nor_requested(monkeypatch, url):
    requests, signed = _transport(monkeypatch, [_metadata(b"text", url=url)])
    with pytest.raises(wire.OfficialBillError, match="BAD_METADATA") as exc:
        wire.WeChatOfficialBills(Core(), PUB).fetch("TRANSACTION", DAY)
    assert "synthetic" not in str(exc.value)
    assert len(requests) == len(signed) == 1


@pytest.mark.parametrize("metadata", [
    lambda: _metadata(b"some text", signature="invalid"),
    lambda: _metadata(b"some text", pub="unknown-public-key"),
])
def test_bad_metadata_signature_never_fetches_content(monkeypatch, metadata):
    requests, _ = _transport(monkeypatch, [metadata()])
    with pytest.raises(wire.OfficialBillError, match="BAD_METADATA_SIGNATURE"):
        wire.WeChatOfficialBills(Core(), PUB).fetch("TRANSACTION", DAY)
    assert len(requests) == 1


@pytest.mark.parametrize("response,state", [
    (lambda: Response(302, b"", [("Location", "https://wrong.invalid/?token=fixture")]), "REDIRECT_DENIED"),
    (lambda: Response(200, b"changed fixture"), "INTEGRITY_FAILED"),
    (lambda: Response(200, b"fixture", [("Content-Encoding", "gzip")]), "UNSUPPORTED_HTTP_ENCODING"),
    (lambda: Response(200, b"", [("Content-Length", str(wire.MAX_WIRE + 1))]), "FILE_LIMIT"),
    (lambda: Response(200, b"a" * (wire.MAX_WIRE + 1)), "FILE_LIMIT"),
])
def test_download_rejects_redirect_integrity_and_wire_overflow(monkeypatch, response, state):
    requests, _ = _transport(monkeypatch, [_metadata(b"fixture"), response()])
    with pytest.raises(wire.OfficialBillError, match=state):
        wire.WeChatOfficialBills(Core(), PUB).fetch("TRANSACTION", DAY)
    assert len(requests) == 2


def test_decoding_obeys_its_own_cap(monkeypatch):
    data = gzip.compress(b"x" * 128)
    monkeypatch.setattr(wire, "MAX_CSV", 16)
    _transport(monkeypatch, [_metadata(data), Response(200, data)])
    with pytest.raises(wire.OfficialBillError, match="FILE_LIMIT"):
        wire.WeChatOfficialBills(Core(), PUB).fetch("TRANSACTION", DAY)


def test_official_no_statement_is_not_a_verified_empty_bill(monkeypatch):
    requests, _ = _transport(monkeypatch, [Response(400, b'{"code":"NO_STATEMENT_EXIST"}')])
    with pytest.raises(wire.OfficialBillError, match="WAITING_BILL"):
        wire.WeChatOfficialBills(Core(), PUB).fetch("SPLIT", DAY)
    assert len(requests) == 1


def test_examined_daily_state_persists_waiting_retries_and_never_overwrites(monkeypatch):
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 25, 10, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url):
            raw = _txfile(cfg.wxpay_mchid, cfg.wx_appid, fee="0.06000")
            requests, _ = _transport(monkeypatch, [
                Response(400, b'{"code":"STATEMENT_CREATING"}'), _metadata(raw), Response(200, raw)
            ])
            provider = wire.WeChatOfficialBills(Core(), PUB)
            fetch = lambda: fetch_official_statement(pg, cfg, clock, provider, DAY, "TRANSACTION")
            assert fetch()["status"] == "WAITING_BILL"
            pending = bill_status(pg, cfg, clock, "TRANSACTION", DAY)
            assert pending["label"] == "待取账" and pending["official_fetch"]["attempts"] == 1
            assert fetch()["skipped"]
            assert len(requests) == 1
            clock.advance(minutes=30)
            assert fetch()["status"] == "IMPORTED"
            bill = bill_status(pg, cfg, clock, "TRANSACTION", DAY)
            assert bill["bill"]["import_source"] == "WECHAT_OFFICIAL"
            assert bill["status"] == "NEEDS_REVIEW"
            assert fetch()["status"] == "ALREADY_IMPORTED"
            assert len(requests) == 3
            preview = apply_bill(pg, cfg, clock, "TRANSACTION", DAY, raw, None, operator="fixture-admin")
            assert apply_bill(pg, cfg, clock, "TRANSACTION", DAY, raw, preview["file_digest"],
                              operator="fixture-admin")["status"] == "ALREADY_IMPORTED"
            with pg.transaction() as conn:
                assert conn.execute("select count(*) as n from orders").fetchone()["n"] == 0
                assert conn.execute("select count(*) as n from hope_bill_imports").fetchone()["n"] == 1
                assert conn.execute("select actor_type from audit_events where event_type='BILL_IMPORTED'").fetchone() == {
                    "actor_type": "WORKER"}


def test_official_split_fixture_uses_only_raw_schema_and_durable_retry(monkeypatch):
    from app.hope.bill_official_split import HEADER, SUMMARY

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 25, 11, 0, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url):
            fields = ["2026-12-24 20:00:00", cfg.wxpay_mchid, cfg.wxpay_mchid, "sample-tx",
                      "sample-wx-order", "sample-detail", "sample-merchant-id", "10.00",
                      "synthetic-account", "3.00", "分出", "成功", "切勿保存此备注", ""]
            raw = _csv(HEADER, [fields], SUMMARY, [1, "3.00", "0.00", "0.00", "0.00"])
            different = raw.replace(b"sample-detail", b"other-detail")
            requests, _ = _transport(monkeypatch, [
                _metadata(raw), Response(200, different), _metadata(raw), Response(200, raw)
            ])
            provider = wire.WeChatOfficialBills(Core(), PUB)
            def fetch(retry_failed=False):
                return fetch_official_statement(pg, cfg, clock, provider, DAY, "SPLIT", retry_failed=retry_failed)
            assert fetch()["status"] == "INTEGRITY_FAILED"
            assert bill_status(pg, cfg, clock, "SPLIT", DAY)["label"] == "待取账"
            clock.advance(minutes=30)
            assert fetch()["skipped"]
            assert fetch(True)["status"] == "IMPORTED"
            assert len(requests) == 4
            report = bill_status(pg, cfg, clock, "SPLIT", DAY)
            assert report["bill"]["format"] == "wechat_official_split_v1"
            assert report["bill"]["import_source"] == "WECHAT_OFFICIAL"
            assert "synthetic-account" not in str(report)
            assert report["status"] == "NEEDS_REVIEW"
            with pg.transaction() as conn:
                assert conn.execute("select count(*) as n from profit_sharing_intents").fetchone()["n"] == 0
