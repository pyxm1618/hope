from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class CryptoError(Exception):
    pass


class FieldCipher:
    """
    Versioned AES-256-GCM field encryption for private wish texts, Q&A, notes,
    blessings, and phone numbers. Supports key rotation via key_id prefix.
    Format: "v1:<key_id>:<b64url(nonce12 + ciphertext_and_tag)>"
    """

    def __init__(self, keys: dict[str, bytes], primary_key_id: str) -> None:
        if not keys or primary_key_id not in keys:
            raise CryptoError("Primary encryption key missing")
        for kid, raw in keys.items():
            if len(raw) != 32:
                raise CryptoError(f"Encryption key {kid} must be 32 bytes")
        self._keys = dict(keys)
        self._primary_key_id = primary_key_id
        self._hmac_key = hashlib.sha256(b"hope-phone-hash:" + keys[primary_key_id]).digest()

    @classmethod
    def from_config_string(cls, raw: str, *, fallback_secret: str = "") -> FieldCipher:
        """
        Parse HOPE_ENCRYPTION_KEYS format: "k2=<base64_32b>,k1=<base64_32b>"
        First key is primary. In mock/dev mode, derives a deterministic dev key from fallback_secret if empty.
        """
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
                try:
                    decoded = base64.urlsafe_b64decode(val + "=" * (-len(val) % 4))
                except Exception as exc:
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

    def encrypt_text(self, plaintext: str, *, aad: str = "") -> str:
        if plaintext == "":
            return ""
        nonce = os.urandom(12)
        aes = AESGCM(self._keys[self._primary_key_id])
        ct = aes.encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8") if aad else None)
        token = base64.urlsafe_b64encode(nonce + ct).decode("ascii").rstrip("=")
        return f"v1:{self._primary_key_id}:{token}"

    def decrypt_text(self, ciphertext: str, *, aad: str = "") -> str:
        if not ciphertext:
            return ""
        parts = ciphertext.split(":", 2)
        if len(parts) != 3 or parts[0] != "v1":
            raise CryptoError("Unsupported ciphertext format")
        _, kid, b64_payload = parts
        key = self._keys.get(kid)
        if key is None:
            raise CryptoError(f"Unknown encryption key id: {kid}")
        raw = base64.urlsafe_b64decode(b64_payload + "=" * (-len(b64_payload) % 4))
        if len(raw) < 28:
            raise CryptoError("Corrupted ciphertext")
        nonce, ct = raw[:12], raw[12:]
        try:
            pt = AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8") if aad else None)
        except Exception as exc:
            raise CryptoError("Ciphertext authentication failed") from exc
        return pt.decode("utf-8")

    def encrypt_json(self, obj: Any, *, aad: str = "") -> str:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        return self.encrypt_text(raw, aad=aad)

    def decrypt_json(self, ciphertext: str, *, default: Any = None, aad: str = "") -> Any:
        if not ciphertext:
            return default
        raw = self.decrypt_text(ciphertext, aad=aad)
        return json.loads(raw)

    def hash_phone(self, phone: str) -> str:
        normalized = phone.strip()
        return hmac.new(self._hmac_key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()

    def hash_code(self, code: str, salt: str) -> str:
        return hmac.new(
            self._hmac_key,
            f"{salt}:{code.strip()}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
