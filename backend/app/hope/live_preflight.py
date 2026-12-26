"""Read-only, local config-shape check. No service, database, SDK client or credential-file reads."""
from __future__ import annotations

import ipaddress
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

APP_ROOT = Path(__file__).resolve().parents[2]
# A packaged /app is not the filesystem root. Also refuse all sibling files
# in a source checkout, including git worktrees with a .git indirection file.
_CHECKOUT = APP_ROOT.parent
MATERIAL_EXCLUSIONS = (APP_ROOT,) + ((_CHECKOUT,) if (_CHECKOUT / ".git").exists() else ())
REQUIRED = """
APP_ENV MOCK_MODE WX_CHANNEL PUBLIC_BASE_URL WX_APPID WX_APPSECRET WXPAY_MCHID
WXPAY_APIV3_KEY WXPAY_CERT_SERIAL_NO WXPAY_PRIVATE_KEY_PATH
DATABASE_URL APP_SECRET ADMIN_PASSWORD HOPE_ENCRYPTION_KEYS
DEEPSEEK_API_KEY DEEPSEEK_BASE_URL DEEPSEEK_MODEL SMS_PROVIDER SMS_SECRET_ID SMS_SECRET_KEY
SMS_APP_ID SMS_SIGN_NAME SMS_TEMPLATE_ID_VERIFY SMS_TEMPLATE_ID_UNLOCK
""".split()
SECRET_NAMES = ("APP_SECRET", "ADMIN_PASSWORD", "WXPAY_APIV3_KEY", "WX_APPSECRET",
                "DEEPSEEK_API_KEY", "SMS_SECRET_KEY")
MARKER = re.compile(r"placeholder|change[-_ ]?me|your[-_]|mock|synthetic|example|dummy|replace[-_ ]?me|<|>", re.I)


def _outside_tree(raw: str) -> Path | None:
    path = Path(raw)
    if not path.is_absolute():
        return None
    resolved = path.resolve(strict=True)
    if any(p.is_relative_to(root) for p in (path, resolved)
           for root in (*MATERIAL_EXCLUSIONS, Path('/proc'), Path('/dev'), Path('/sys'))):
        return None
    return resolved


def _file(raw: str, *, secret: bool = False) -> bool:
    p = _outside_tree(raw)
    if not p:
        return False
    meta = p.stat()
    return (stat.S_ISREG(meta.st_mode) and meta.st_size > 0 and os.access(p, os.R_OK)
            and not meta.st_mode & (0o037 if secret else 0o022))


def _cert_dir(raw: str) -> bool:
    p = _outside_tree(raw)
    if not p or not p.is_dir() or not os.access(p, os.R_OK | os.W_OK | os.X_OK) or p.stat().st_mode & 0o022:
        return False
    files = [f for f in p.iterdir() if f.suffix.lower() == ".pem"]
    return bool(files) and all(_file(str(f)) for f in files)


def _origin(raw: str) -> bool:
    u = urlsplit(raw)
    host = u.hostname or ""
    try:
        ipaddress.ip_address(host)
        return False  # Require the public DNS name configured by the merchant.
    except ValueError:
        pass
    return (raw in {"https://" + host, "https://" + host + "/"} and u.port is None
            and bool(re.fullmatch(r"([a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}", host))
            and not host.endswith((".test", ".example", ".invalid", ".localhost", ".local", ".internal"))
            and not any(h in host.split(".") for h in ("example", "your-domain")))


def _local_db_host(host: str) -> bool:
    if host.lower() in {"localhost", "db"} or host.lower().endswith((".localhost", ".invalid", ".example", ".test")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        return False


def _database(raw: str) -> bool:
    u = urlsplit(raw)
    query = parse_qsl(u.query, strict_parsing=True, keep_blank_values=True)
    name = unquote(u.path[1:]).lower()
    return (u.scheme in {"postgresql", "postgres"} and bool(u.username and u.password and u.hostname)
            and not _local_db_host(u.hostname)
            and (u.port is None or 1 <= u.port <= 65535) and not u.fragment
            and bool(re.fullmatch(r"[a-z0-9_-]+", name)) and name not in {"hope_dev", "hope_test", "hope_stage_test", "postgres", "template0", "template1"}
            and len(query) == len(dict(query))
            and all(k in {"sslmode", "sslrootcert", "connect_timeout", "application_name"} for k, _ in query)
            and dict(query).get("sslmode") == "verify-full" and not MARKER.search(raw))


def inspect() -> dict[str, str]:
    env = os.environ
    checks: dict[str, str] = {}

    def check(name, ok):
        checks[name] = "OK" if ok else "BLOCKED"

    def field(name, predicate):
        raw = env.get(name, "")
        if not raw:
            checks[name] = "MISSING"
            return
        try:
            check(name, raw == raw.strip() and not MARKER.search(raw) and bool(predicate(raw)))
        except (ValueError, OSError, RuntimeError, UnicodeError):
            check(name, False)

    check("HOPE_SKIP_DOTENV", env.get("HOPE_SKIP_DOTENV") == "1")
    check("ISOLATED_PROCESS", not any(k in env for k in ("CI", "GITHUB_ACTIONS", "TEST_DATABASE_URL", "PGSERVICE",
         "PGSERVICEFILE", "PGHOST", "PGHOSTADDR", "PGDATABASE", "PGUSER", "PGPORT", "PGOPTIONS", "PGPASSWORD", "PGPASSFILE"))
          and not any(k.startswith("HOPE_STAGING_") for k in env))
    check("NO_UNEXPECTED_PROXY", not any(k.upper() in {"HTTP_PROXY","HTTPS_PROXY","ALL_PROXY"} and v.strip() for k,v in env.items()))
    for k in REQUIRED:
        field(k, bool)
    for k, allowed in {
        "APP_ENV": {"staging", "production"}, "MOCK_MODE": {"false", "0"}, "WX_CHANNEL": {"h5"},
        "SMS_PROVIDER": {"tencent"}, "DEEPSEEK_BASE_URL": {"https://api.deepseek.com"},
        "DEEPSEEK_MODEL": {"deepseek-flash"},
    }.items():
        field(k, lambda s: s in allowed)
    check("PORT", env.get("PORT", "8000").isdigit() and 1024 <= int(env.get("PORT", "8000")) <= 65535)
    field("PUBLIC_BASE_URL", _origin)
    field("DATABASE_URL", _database)
    field("WX_APPID", lambda s: re.fullmatch(r"wx[0-9a-fA-F]{16}", s) and len(set(s[2:])) > 1)
    field("WX_APPSECRET", lambda s: len(s) >= 16 and len(set(s)) >= 6)
    field("WXPAY_MCHID", lambda s: re.fullmatch(r"[1-9][0-9]{9}", s) and s not in {"1600000000", "1900000000"})
    field("WXPAY_CERT_SERIAL_NO", lambda s: re.fullmatch(r"[a-fA-F0-9]{8,64}", s))
    field("WXPAY_PRIVATE_KEY_PATH", lambda s: _file(s, secret=True))
    field("WXPAY_APIV3_KEY", lambda s: s.isascii() and s.isalnum() and len(s) == 32 and len(set(s)) >= 6)
    for k in ("SMS_APP_ID", "SMS_TEMPLATE_ID_VERIFY", "SMS_TEMPLATE_ID_UNLOCK"):
        field(k, lambda s: re.fullmatch(r"[1-9][0-9]*", s))
    for k in ("APP_SECRET", "ADMIN_PASSWORD", "DEEPSEEK_API_KEY", "SMS_SECRET_ID", "SMS_SECRET_KEY"):
        field(k, lambda s: len(s) >= 16 and len(set(s)) >= 8 and all(ord(c) >= 33 for c in s))
    check("DISTINCT_TEMPLATES", env.get("SMS_TEMPLATE_ID_VERIFY") != env.get("SMS_TEMPLATE_ID_UNLOCK"))
    # Only consider the DSN password after the DSN is syntactically accepted.
    secrets = [env.get(k, "") for k in SECRET_NAMES]
    if checks["DATABASE_URL"] == "OK":
        secrets.append(unquote(urlsplit(env["DATABASE_URL"]).password or ""))
    check("DISTINCT_SECRETS", all(secrets) and len(set(secrets)) == len(secrets))
    check("FIXED_COMMISSION_FEN", env.get("FIXED_COMMISSION_FEN", "300") == "300")
    check("ALLOW_SELF_PURCHASE_SPLIT", env.get("ALLOW_SELF_PURCHASE_SPLIT", "false") in {"0", "false"})
    check("ENABLE_WX_SHIPPING_UPLOAD", env.get("ENABLE_WX_SHIPPING_UPLOAD", "false") in {"0", "false"})
    has_pair = bool(env.get("WXPAY_PUBLIC_KEY_ID") or env.get("WXPAY_PUBLIC_KEY_PATH"))
    has_dir = bool(env.get("WXPAY_CERT_DIR"))
    check("WECHAT_VERIFIER_MODE", has_pair != has_dir)
    if has_pair:
        field("WXPAY_PUBLIC_KEY_ID", lambda s: re.fullmatch(r"PUB_KEY_ID_[0-9]+", s))
        field("WXPAY_PUBLIC_KEY_PATH", _file)
        if all(checks[k] == "OK" for k in ("WXPAY_PRIVATE_KEY_PATH", "WXPAY_PUBLIC_KEY_PATH")):
            check("DISTINCT_KEY_FILES", not os.path.samefile(env["WXPAY_PUBLIC_KEY_PATH"], env["WXPAY_PRIVATE_KEY_PATH"]))
    if has_dir:
        field("WXPAY_CERT_DIR", _cert_dir)

    # Import ONLY the shared settings validator, and only after the opt-out of dotenv.
    # Never initialize WeChatPayGateway (certificate mode can fetch) or the ASGI app.
    if all(status == "OK" for status in checks.values()):
        try:
            from .config import load_hope_settings
            load_hope_settings()
        except Exception:
            # Shared exceptions may embed bad input, raw key IDs, or filesystem paths.
            check("APPLICATION_SETTINGS", False)
        else:
            check("APPLICATION_SETTINGS", True)
    else:
        checks["APPLICATION_SETTINGS"] = "NOT_CHECKED"
    return checks


def emit_checks() -> bool:
    try:
        checks = inspect()
    except Exception:
        print("PREFLIGHT: BLOCKED")
        return False
    for name, status in checks.items():
        print(f"{name}: {status}")
    ok = all(s == "OK" for s in checks.values())
    print("LOCAL_STRUCTURE: " + ("OK" if ok else "BLOCKED"))
    return ok


def main() -> int:
    if len(sys.argv) != 1:  # Don't echo credential-bearing flags.
        print("ARGUMENTS: BLOCKED")
        return 2
    return 0 if emit_checks() else 2


if __name__ == "__main__":
    raise SystemExit(main())
