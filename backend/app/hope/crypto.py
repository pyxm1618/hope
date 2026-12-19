from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CN_PHONE_STRICT_RE = re.compile(r"^1[3-9][0-9]{9}$", re.ASCII)


class CryptoError(Exception):
    pass


def normalize_cn_phone(raw: str) -> str:
    """Strictly validate a mainland China 11-digit mobile number (rejects +86, spaces, non-digits)."""
    if not isinstance(raw, str):
        raise CryptoError("Invalid phone number")
    cleaned = raw.strip()
    if not CN_PHONE_STRICT_RE.fullmatch(cleaned):
        raise CryptoError("手机号必须为 11 位中国大陆手机号（不含 +86 或空格）")
    return cleaned


class FieldCipher:
    """
    Versioned AES-256-GCM field encryption for private wish texts, Q&A, options,
    notes, blessings, memos, and phone numbers.
    - Mandatory non-empty AAD bound to resource/field prevents ciphertext swapping.
    - Key rotation supported via key_id prefix (v1:<kid>:<b64url>).
    - Versioned HMAC keys derived per-key-id (v1:<kid>:<hex>) so rotation never breaks verification.
    """

    def __init__(self, keys: dict[str, bytes], primary_key_id: str) -> None:
        if not keys or primary_key_id not in keys:
            raise CryptoError("Primary encryption key missing")
        for kid, raw in keys.items():
            if len(raw) != 32:
                raise CryptoError(f"Encryption key {kid} must be 32 bytes")
        self._keys = dict(keys)
        self._primary_key_id = primary_key_id
        self._hmac_keys = {
            kid: hashlib.sha256(b"hope-hmac-v1:" + kid.encode("utf-8") + b":" + raw).digest()
            for kid, raw in keys.items()
        }

    @classmethod
    def from_config_string(cls, raw: str, *, fallback_secret: str = "") -> FieldCipher:
        raw = (raw or "").strip()
        keys: dict[str, bytes] = {}
        primary = ""
        if raw:
            for item in raw.split(","):
                item = item.strip()
                if not item:
                    continue
                if "=" not in item:
                    raise CryptoError("HOPE_ENCRYPTION_KEYS entry must be <kid>=<key>")
                kid, val = item.split("=", 1)
                kid = kid.strip()
                val = val.strip()
                if not kid or ":" in kid:
                    raise CryptoError(f"Invalid key id: {kid}")
                if kid in keys:
                    raise CryptoError(f"Duplicate encryption key id: {kid}")
                try:
                    decoded = base64.urlsafe_b64decode(val + "=" * (-len(val) % 4))
                except (ValueError, binascii.Error) as exc:
                    raise CryptoError(f"Invalid base64 key for {kid}") from exc
                if len(decoded) != 32:
                    raise CryptoError(f"Encryption key {kid} must decode to 32 bytes (got {len(decoded)})")
                keys[kid] = decoded
                if not primary:
                    primary = kid
        elif fallback_secret:
            keys["dev"] = hashlib.sha256(f"hope-dev-enc:{fallback_secret}".encode("utf-8")).digest()
            primary = "dev"
        else:
            raise CryptoError("HOPE_ENCRYPTION_KEYS is required")
        return cls(keys, primary)

    @property
    def primary_key_id(self) -> str:
        return self._primary_key_id

    @staticmethod
    def _require_aad(aad: str) -> bytes:
        if not aad or not aad.strip():
            raise CryptoError("Non-empty AAD is required for field encryption/decryption")
        return aad.encode("utf-8")

    def encrypt_text(self, plaintext: str, *, aad: str) -> str:
        aad_bytes = self._require_aad(aad)
        if plaintext == "":
            return ""
        nonce = os.urandom(12)
        aes = AESGCM(self._keys[self._primary_key_id])
        ct = aes.encrypt(nonce, plaintext.encode("utf-8"), aad_bytes)
        token = base64.urlsafe_b64encode(nonce + ct).decode("ascii").rstrip("=")
        return f"v1:{self._primary_key_id}:{token}"

    def decrypt_text(self, ciphertext: str, *, aad: str) -> str:
        aad_bytes = self._require_aad(aad)
        if not ciphertext:
            return ""
        parts = ciphertext.split(":", 2)
        if len(parts) != 3 or parts[0] != "v1":
            raise CryptoError("Unsupported ciphertext format")
        _, kid, b64_payload = parts
        key = self._keys.get(kid)
        if key is None:
            raise CryptoError(f"Unknown encryption key id: {kid}")
        try:
            raw = base64.urlsafe_b64decode(b64_payload + "=" * (-len(b64_payload) % 4))
        except (ValueError, binascii.Error) as exc:
            raise CryptoError("Malformed base64 ciphertext") from exc
        if len(raw) < 28:
            raise CryptoError("Corrupted ciphertext")
        nonce, ct = raw[:12], raw[12:]
        try:
            pt = AESGCM(key).decrypt(nonce, ct, aad_bytes)
        except Exception as exc:
            raise CryptoError("Ciphertext authentication failed") from exc
        return pt.decode("utf-8")

    def encrypt_json(self, obj: Any, *, aad: str) -> str:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        return self.encrypt_text(raw, aad=aad)

    def decrypt_json(self, ciphertext: str, *, default: Any = None, aad: str) -> Any:
        if not ciphertext:
            return default
        raw = self.decrypt_text(ciphertext, aad=aad)
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise CryptoError("Corrupted JSON payload") from exc

    def hash_phone(self, phone: str, *, key_id: str | None = None) -> str:
        normalized = normalize_cn_phone(phone)
        kid = key_id or self._primary_key_id
        hkey = self._hmac_keys.get(kid)
        if hkey is None:
            raise CryptoError(f"Unknown HMAC key id: {kid}")
        digest = hmac.new(hkey, f"phone:{normalized}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"v1:{kid}:{digest}"

    def phone_hash_candidates(self, phone: str) -> list[str]:
        """Return versioned hashes across all configured keys so key rotation stays lookup-compatible."""
        normalized = normalize_cn_phone(phone)
        return [self.hash_phone(normalized, key_id=kid) for kid in self._hmac_keys]

    def hash_code(self, code: str, salt: str, *, key_id: str | None = None) -> str:
        kid = key_id or self._primary_key_id
        hkey = self._hmac_keys.get(kid)
        if hkey is None:
            raise CryptoError(f"Unknown HMAC key id: {kid}")
        digest = hmac.new(hkey, f"code:{salt}:{code.strip()}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"v1:{kid}:{digest}"

    def verify_code_hash(self, code: str, salt: str, stored_hash: str) -> bool:
        """Verify a versioned HMAC code hash using the key_id embedded in stored_hash."""
        parts = (stored_hash or "").split(":", 2)
        if len(parts) != 3 or parts[0] != "v1":
            return False
        _, kid, _ = parts
        if kid not in self._hmac_keys:
            return False
        expected = self.hash_code(code, salt, key_id=kid)
        return hmac.compare_digest(expected, stored_hash)
