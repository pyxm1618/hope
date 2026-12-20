"""Bounded WeChat bill transport. API authentication is delegated to wechatpayv3."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import http.client
import io
import json
import re
import ssl
import time
import zlib
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from wechatpayv3.utils import build_authorization

HOST = "api.mch.weixin.qq.com"
DOWNLOAD_PATHS = {"/v3/billdownload/file", "/v3/bill/downloadurl"}
MAX_METADATA = 16 * 1024
MAX_WIRE = 2 * 1024 * 1024
MAX_CSV = 2 * 1024 * 1024
TIME_BUDGET = 18.0


class OfficialBillError(Exception):
    """Only bounded machine statuses cross the logging/CLI/DB boundary."""

    def __init__(self, state: str) -> None:
        super().__init__(state)
        self.state = state


def _download_target(value: Any) -> str:
    # Validate before signing; preserve exactly the verified path/query sent on the wire.
    if (type(value) is not str or len(value) > 2048 or not value.isascii()
            or any(ord(c) <= 32 or ord(c) >= 127 for c in value)):
        raise OfficialBillError("BAD_METADATA")
    try:
        u = urlsplit(value)
    except ValueError:
        raise OfficialBillError("BAD_METADATA") from None
    if (u.scheme != "https" or u.netloc != HOST or u.path not in DOWNLOAD_PATHS or u.fragment
            or "#" in value or not re.fullmatch(r"token=(?:[A-Za-z0-9_.~+/=-]|%[0-9A-Fa-f]{2})+", u.query, re.ASCII)):
        raise OfficialBillError("BAD_METADATA")
    return u.path + "?" + u.query


def _verified_csv(blob: bytes, digest: str, bill_kind: str) -> bytes:
    # The authenticated WeChat metadata specifies SHA1 for file consistency.
    # Its split endpoint explicitly defines the digest over the uncompressed bytes.
    # We request no compression for either endpoint; recognize bounded GZIP if supplied.
    if not blob or len(blob) > MAX_WIRE:
        raise OfficialBillError("FILE_LIMIT")
    result = blob
    if blob.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(blob)) as archive:
                result = archive.read(MAX_CSV + 1)
        except (OSError, EOFError, zlib.error):
            raise OfficialBillError("FORMAT_REVIEW") from None
    if not result or len(result) > MAX_CSV:
        raise OfficialBillError("FILE_LIMIT")
    expected_content = result if bill_kind == "SPLIT" else blob
    if not hmac.compare_digest(hashlib.sha1(expected_content).hexdigest(), digest.lower()):
        raise OfficialBillError("INTEGRITY_FAILED")
    return result


class WeChatOfficialBills:
    """Uses the existing SDK's selected merchant signer and pinned platform public key."""

    def __init__(self, core: Any, public_key_id: str) -> None:
        if not public_key_id or core._public_key_id != public_key_id:
            raise OfficialBillError("PINNED_PLATFORM_KEY_REQUIRED")
        self._core = core
        self._platform_key_id = public_key_id

    def _read(self, path: str, *, limit: int, metadata: bool) -> tuple[int, Any, bytes]:
        # Standard library HTTPS has no redirect handler, automatic HTTP decompression,
        # environment proxy, or request URL logging. Only the official host is contacted.
        start = time.monotonic()
        conn = http.client.HTTPSConnection(HOST, context=ssl.create_default_context(), timeout=TIME_BUDGET)
        try:
            conn.set_debuglevel(0)
            auth = build_authorization(path, "GET", self._core._mchid,
                                       self._core._cert_serial_no, self._core._private_key)
            conn.request("GET", path, headers={"Authorization": auth, "Wechatpay-Serial": self._platform_key_id,
                                                 "Accept": "application/json" if metadata else "*/*",
                                                 "Accept-Encoding": "identity", "User-Agent": "HOPE-Bill/1"})
            with conn.getresponse() as resp:
                if 300 <= resp.status < 400:
                    raise OfficialBillError("REDIRECT_DENIED")
                if not metadata and resp.status != 200:
                    raise OfficialBillError("TEMP_UNAVAILABLE" if resp.status in {400, 408, 429} or resp.status >= 500
                                            else "FETCH_ERROR")
                if resp.headers.get("Content-Encoding", "identity").lower() not in {"identity", ""}:
                    raise OfficialBillError("UNSUPPORTED_HTTP_ENCODING")
                lengths = resp.headers.get_all("Content-Length", [])
                if len(lengths) > 1 or (lengths and (not lengths[0].isascii() or not lengths[0].isdigit()
                                                      or len(lengths[0]) > 12 or int(lengths[0]) > limit)):
                    raise OfficialBillError("FILE_LIMIT")
                body = bytearray()
                while True:
                    if time.monotonic() - start >= TIME_BUDGET:
                        raise OfficialBillError("TEMP_UNAVAILABLE")
                    part = resp.read1(min(65536, limit + 1 - len(body)))
                    if not part:
                        break
                    body.extend(part)
                    if len(body) > limit:
                        raise OfficialBillError("FILE_LIMIT")
                if lengths and len(body) != int(lengths[0]):
                    raise OfficialBillError("TEMP_UNAVAILABLE")
                return resp.status, resp.headers, bytes(body)
        except OfficialBillError:
            raise
        except (OSError, http.client.HTTPException):
            raise OfficialBillError("TEMP_UNAVAILABLE") from None
        except Exception:
            # Never attach provider body, token, signed URL, headers or raw exception.
            raise OfficialBillError("FETCH_ERROR") from None
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def fetch(self, bill_kind: str, day: date) -> bytes:
        if type(day) is not date or bill_kind not in {"TRANSACTION", "SPLIT"}:
            raise OfficialBillError("BAD_REQUEST")
        prefix = "/v3/bill/tradebill" if bill_kind == "TRANSACTION" else "/v3/profitsharing/bills"
        target = f"{prefix}?bill_date={day.isoformat()}"
        if bill_kind == "TRANSACTION":
            target += "&bill_type=ALL"
        status, response_headers, raw = self._read(target, limit=MAX_METADATA, metadata=True)
        if status != 200:
            if status in {408, 429} or status >= 500:
                raise OfficialBillError("TEMP_UNAVAILABLE")
            if status == 400:
                try:
                    data = json.loads(raw)
                    code = data.get("code") if isinstance(data, dict) else None
                except (ValueError, UnicodeError):
                    code = None
                if code in {"NO_STATEMENT_EXIST", "STATEMENT_CREATING", "BILL_NOT_EXIST", "BILL_CREATING"}:
                    raise OfficialBillError("WAITING_BILL")
            raise OfficialBillError("FETCH_ERROR")
        try:
            headers = {}
            for k in ("wechatpay-serial", "wechatpay-signature", "wechatpay-timestamp",
                      "wechatpay-nonce", "wechatpay-signature-type"):
                values = response_headers.get_all(k, [])
                if len(values) != 1:
                    raise OfficialBillError("BAD_METADATA_SIGNATURE")
                headers[k] = values[0]
            # The SDK would otherwise try to fetch unknown platform certificates.
            timestamp = headers["wechatpay-timestamp"]
            if (not re.fullmatch(r"[0-9]{1,15}", timestamp, re.ASCII) or
                abs(time.time() - int(timestamp)) > 300 or headers["wechatpay-serial"] != self._platform_key_id):
                raise OfficialBillError("BAD_METADATA_SIGNATURE")
            message = raw.decode("utf-8")
            if not self._core._verify_signature(headers, message):
                raise OfficialBillError("BAD_METADATA_SIGNATURE")
        except OfficialBillError:
            raise
        except Exception:
            raise OfficialBillError("BAD_METADATA_SIGNATURE") from None
        try:
            metadata = json.loads(message)
        except (ValueError, UnicodeError):
            raise OfficialBillError("BAD_METADATA") from None
        if not isinstance(metadata, dict) or metadata.get("hash_type") != "SHA1":
            raise OfficialBillError("BAD_METADATA")
        digest = metadata.get("hash_value")
        if type(digest) is not str or not re.fullmatch(r"[A-Fa-f0-9]{40}", digest, re.ASCII):
            raise OfficialBillError("BAD_METADATA")
        path = _download_target(metadata.get("download_url"))
        _, _, blob = self._read(path, limit=MAX_WIRE, metadata=False)
        return _verified_csv(blob, digest, bill_kind)
