"""Use only invented strings and non-PEM markers; exercise the operator's CLI in a clean process."""
import base64
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
MODULE = "app.hope.live_preflight"


@pytest.fixture
def shape():
    with tempfile.TemporaryDirectory(prefix="hope-shape-") as directory:
        root = Path(directory)
        private = root / "merchant-material"
        public = root / "verification-material"
        for p in (private, public):
            p.write_text("not a key; metadata-only fixture")
            p.chmod(0o400)
        def token():
            return secrets.token_hex(16)
        def digits(size):
            return "7" + "".join(secrets.choice("0123456789") for _ in range(size - 1))
        env = {
            "PYTHONDONTWRITEBYTECODE": "1", "HOPE_SKIP_DOTENV": "1",
            "APP_ENV": "staging", "MOCK_MODE": "false", "WX_CHANNEL": "h5",
            # Reserved domain and private, unreachable DB are never resolved or contacted.
            "PUBLIC_BASE_URL": "https://payments.iana.org",
            "WX_APPID": "wx" + secrets.token_hex(8), "WX_APPSECRET": token(),
            "WXPAY_MCHID": digits(10), "WXPAY_APIV3_KEY": token(),
            "WXPAY_CERT_SERIAL_NO": secrets.token_hex(20), "WXPAY_PRIVATE_KEY_PATH": str(private),
            "WXPAY_PUBLIC_KEY_ID": "PUB_KEY_ID_" + digits(30), "WXPAY_PUBLIC_KEY_PATH": str(public),
            "DATABASE_URL": f"postgresql://isolated:{token()}@10.0.0.15/isolated?sslmode=verify-full",
            "APP_SECRET": token(), "ADMIN_PASSWORD": token(),
            "HOPE_ENCRYPTION_KEYS": "first=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            "DEEPSEEK_API_KEY": token(), "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
            "DEEPSEEK_MODEL": "deepseek-flash", "SMS_PROVIDER": "tencent", "SMS_SECRET_ID": token(),
            "SMS_SECRET_KEY": token(), "SMS_APP_ID": digits(10), "SMS_SIGN_NAME": "内部专用",
            "SMS_TEMPLATE_ID_VERIFY": digits(9), "SMS_TEMPLATE_ID_UNLOCK": digits(10),
        }
        yield env, root


def run(env, *args):
    p = subprocess.run([sys.executable, "-B", "-m", MODULE, *args], cwd=BACKEND,
                       env=env, capture_output=True, text=True, timeout=10)
    assert not p.stderr
    assert all(re.fullmatch(r"[A-Z][A-Z0-9_]*: (OK|MISSING|BLOCKED|NOT_CHECKED)", line)
               for line in p.stdout.splitlines())
    return p


def test_empty_and_arguments_are_redacted():
    p = run({})
    assert p.returncode == 2 and "HOPE_SKIP_DOTENV: BLOCKED" in p.stdout
    p = run({}, "SENTINEL-NOT-AN-OPTION")
    assert p.returncode == 2 and p.stdout == "ARGUMENTS: BLOCKED\n"


def test_public_key_shape_is_not_proof_of_validity(shape):
    env, _ = shape
    p = run(env)
    assert p.returncode == 0 and "LOCAL_STRUCTURE: OK" in p.stdout


def test_certificate_directory_shape(shape):
    env, root = shape
    del env["WXPAY_PUBLIC_KEY_ID"], env["WXPAY_PUBLIC_KEY_PATH"]
    folder = root / "platform"
    folder.mkdir(mode=0o700)
    env["WXPAY_CERT_DIR"] = str(folder)
    p = run(env)
    assert p.returncode == 2 and "WXPAY_CERT_DIR: BLOCKED" in p.stdout
    (folder / "single.pem").write_text("not a certificate; metadata only")
    assert run(env).returncode == 0


@pytest.mark.parametrize("field,value,blocked", [
    ("WX_APPSECRET", "", "WX_APPSECRET: MISSING"),
    ("DEEPSEEK_MODEL", "some-other-model", "DEEPSEEK_MODEL: BLOCKED"),
    ("DEEPSEEK_API_KEY", "your-api-key-from-dashboard", "DEEPSEEK_API_KEY: BLOCKED"),
    ("DEEPSEEK_BASE_URL", "https://thirdparty.invalid/v1", "DEEPSEEK_BASE_URL: BLOCKED"),
    ("PUBLIC_BASE_URL", "https://example.com", "PUBLIC_BASE_URL: BLOCKED"),
    ("PUBLIC_BASE_URL", "https://payments.iana.org/extra", "PUBLIC_BASE_URL: BLOCKED"),
    ("APP_ENV", "test", "APP_ENV: BLOCKED"), ("MOCK_MODE", "true", "MOCK_MODE: BLOCKED"),
    ("MOCK_MODE", "misspelled", "MOCK_MODE: BLOCKED"), ("WX_CHANNEL", "mini", "WX_CHANNEL: BLOCKED"),
    ("SMS_PROVIDER", "mock", "SMS_PROVIDER: BLOCKED"),
    ("HOPE_STAGING_OFFLINE", "1", "ISOLATED_PROCESS: BLOCKED"), ("CI", "true", "ISOLATED_PROCESS: BLOCKED"),
    ("TEST_DATABASE_URL", "unrelated", "ISOLATED_PROCESS: BLOCKED"),
    ("WXPAY_PUBLIC_KEY_ID", "", "WXPAY_PUBLIC_KEY_ID: MISSING"),
    ("WXPAY_PUBLIC_KEY_PATH", "", "WXPAY_PUBLIC_KEY_PATH: MISSING"),
    ("WXPAY_CERT_DIR", "/nonexistent", "WECHAT_VERIFIER_MODE: BLOCKED"),
    ("WXPAY_CERT_SERIAL_NO", "not-a-serial", "WXPAY_CERT_SERIAL_NO: BLOCKED"),
    ("WXPAY_PRIVATE_KEY_PATH", str(BACKEND / "requirements.txt"), "WXPAY_PRIVATE_KEY_PATH: BLOCKED"),
    ("DATABASE_URL", "postgresql://localhost/hope_dev", "DATABASE_URL: BLOCKED"),
    ("DATABASE_URL", "postgresql://a:b@db.internal/hope_dev?sslmode=verify-full", "DATABASE_URL: BLOCKED"),
    ("DATABASE_URL", "postgresql://a:b@db.internal/isolated?sslmode=disable", "DATABASE_URL: BLOCKED"),
    ("DATABASE_URL", "postgresql://a:b@db.internal/isolated?sslmode=verify-full&host=else", "DATABASE_URL: BLOCKED"),
    ("ALLOW_SELF_PURCHASE_SPLIT", "true", "ALLOW_SELF_PURCHASE_SPLIT: BLOCKED"),
    ("FIXED_COMMISSION_FEN", "299", "FIXED_COMMISSION_FEN: BLOCKED"),
    ("HOPE_ENCRYPTION_KEYS", "NEVER_PRINT_THIS_ERROR_FIELD=bad", "APPLICATION_SETTINGS: BLOCKED"),
    ("SPLIT_DELAY_SECONDS", "wrong", "APPLICATION_SETTINGS: BLOCKED"),
])
def test_denies(shape, field, value, blocked):
    env, _ = shape
    env[field] = value
    p = run(env)
    assert p.returncode == 2 and blocked in p.stdout and "LOCAL_STRUCTURE: BLOCKED" in p.stdout


def test_duplicate_files_secrets_and_unrestricted_private_permissions(shape):
    env, _ = shape
    env["WXPAY_PUBLIC_KEY_PATH"] = env["WXPAY_PRIVATE_KEY_PATH"]
    env["DEEPSEEK_API_KEY"] = env["APP_SECRET"]
    p = run(env)
    assert p.returncode == 2 and "DISTINCT_KEY_FILES: BLOCKED" in p.stdout and "DISTINCT_SECRETS: BLOCKED" in p.stdout
    Path(env["WXPAY_PRIVATE_KEY_PATH"]).chmod(0o644)
    p = run(env)
    assert p.returncode == 2 and "WXPAY_PRIVATE_KEY_PATH: BLOCKED" in p.stdout


def test_no_network_db_sdk_or_material_file_reads_in_success_path(shape):
    env, root = shape
    # Audit in child process, without changing CLI code. Fail immediately on forbidden I/O.
    (root / "sitecustomize.py").write_text("""
import os, sys
paths = {os.environ[n] for n in ("WXPAY_PRIVATE_KEY_PATH", "WXPAY_PUBLIC_KEY_PATH")}
def guard(event, args):
    if (event.startswith("socket.") or (event == "open" and (args[0] in paths or str(args[0]).endswith("/.env")))
        or (event == "import" and args[0].split(".")[0] in {"wechatpayv3", "psycopg", "httpx"})):
        os._exit(91)
sys.addaudithook(guard)
""")
    env["PYTHONPATH"] = str(root)
    assert run(env).returncode == 0

def test_headers_via_live_shaped_asgi_without_real_clients(shape, monkeypatch):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from app.hope import router
    from app.hope.config import load_hope_settings
    from app.hope.http_privacy import WECHAT_SDK

    env, _ = shape
    monkeypatch.setattr(os, "environ", env.copy())
    monkeypatch.setattr(router, "PgDatabase", lambda *a, **k: SimpleNamespace(close=lambda: None))
    cfg = load_hope_settings()
    # All providers injected; static pages do not access the DB or call providers.
    app = router.create_hope_app(cfg, pay_gateway=object(), ai_provider=object(), sms_provider=object())

    with TestClient(app, base_url=cfg.public_base_url) as client:
        for url, code in [("/h5/app?view=checkout", 200), ("/h5/activate", 200), ("/h5/cases", 200),
                          ("/h5/admin", 200), ("/h5/admin/bills", 200), ("/h5/admin/bills.js", 200),
                          ("/h5/cases.js", 200), ("/h5/static/reports.js", 200), ("/docs", 404),
                          ("/redoc", 404), ("/openapi.json", 404)]:
            response = client.get(url)
            policy = response.headers["Content-Security-Policy"]
            assert response.status_code == code
            assert response.headers["Strict-Transport-Security"] == "max-age=31536000"
            assert "connect-src 'self'" in policy and "frame-ancestors 'none'" in policy
            assert "unsafe-" not in policy and "*" not in policy
            assert response.headers["Referrer-Policy"] == "no-referrer"
            assert (WECHAT_SDK in policy) == url.startswith("/h5/app?")
            assert ("img-src 'self' blob:;" in policy) == url.startswith("/h5/app?")
            assert "blob:" not in policy.replace("img-src 'self' blob:;", "")
            if url.startswith("/h5/app?"):
                assert f'<meta name="hope-wechat-sdk" content="{WECHAT_SDK}">' in response.text
                assert f'src="{WECHAT_SDK}"' not in response.text
            else:
                assert "https://" not in policy

    with TestClient(app, base_url="http://localhost") as client:
        assert "Strict-Transport-Security" not in client.get("/h5/app").headers


def test_image_command_and_default_logging_contract():
    import json
    cmd = next(line[4:] for line in (BACKEND / "Dockerfile").read_text().splitlines() if line.startswith("CMD "))
    args = json.loads(cmd)
    assert args == ["python", "-m", "app.hope.release", "check"]
    cfg = "app/hope/http-logging.json"
    # Uvicorn applies the same configuration path as in the image, with no listener or ASGI startup.
    program = """
import logging, sys, time, uvicorn
from app.hope.http_privacy import request_finished
uvicorn.Config('unused:app', log_config=sys.argv[1], access_log=False)
logging.getLogger('uvicorn.error').info('Application startup complete.')
logging.getLogger('uvicorn.error').error('synthetic diagnostic %s', 'private-sentinel')
logging.getLogger('third.party').warning('synthetic diagnostic %s', 'private-sentinel')
logging.getLogger('uvicorn.access').info('synthetic private-sentinel')
request_finished('/h5/c/private-sentinel', 200, time.monotonic())
request_finished('/healthz', 200, time.monotonic())
"""
    p = subprocess.run([sys.executable, "-B", "-c", program, cfg], cwd=BACKEND, capture_output=True,
                       text=True, check=True, timeout=10, env={"PYTHONDONTWRITEBYTECODE":"1"})
    assert "private-sentinel" not in p.stderr and p.stdout == ""
    assert "server.startup.ready" in p.stderr and "ERROR server.event" in p.stderr
    assert "WARNING dependency.event" in p.stderr and "surface=customer status=200" in p.stderr
    assert "surface=health status=200" in p.stderr

def test_previous_key_does_not_authorize_new_provider(shape):
    env, _ = shape
    env["KIMI_API_KEY"] = env.pop("DEEPSEEK_API_KEY")
    result = run(env)
    assert result.returncode == 2 and 'DEEPSEEK_API_KEY: MISSING' in result.stdout
    assert env["KIMI_API_KEY"] not in result.stdout


def test_runtime_deepseek_destination_and_redirect_are_confined(shape, monkeypatch):
    from dataclasses import replace
    import httpx
    from app.hope.ai_guide import DeepSeekAIGuideProvider, AIProviderError
    from app.hope.config import DEEPSEEK_BASE, load_hope_settings, validate_hope_settings
    env, _ = shape
    monkeypatch.setattr(os, "environ", env.copy())
    cfg = load_hope_settings()
    client_type = httpx.Client
    seen = []
    def local_only(request):
        seen.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://alternate.invalid/v1"})
    def isolated_client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client_type(**kwargs, transport=httpx.MockTransport(local_only))
    monkeypatch.setattr(httpx, "Client", isolated_client)
    for url in ("https://alternate.invalid/v1", DEEPSEEK_BASE + "/other"):
        alt = replace(cfg, deepseek_base_url=url)
        with pytest.raises(ValueError):
            validate_hope_settings(alt)
        with pytest.raises(AIProviderError):
            DeepSeekAIGuideProvider(alt)._call_chat([])
    assert not seen
    with pytest.raises(AIProviderError):
        DeepSeekAIGuideProvider(replace(cfg, base=replace(cfg.base, mock_mode=True)))._call_chat([])
    assert not seen
    with pytest.raises(AIProviderError):
        DeepSeekAIGuideProvider(cfg)._call_chat([])
    assert seen == [DEEPSEEK_BASE + "/chat/completions"]


def test_release_and_staging_import_without_legacy_sqlite_image_modules(tmp_path):
    """Model the explicit COPY app exclusions without requiring Docker or credentials."""
    from shutil import copytree

    legacy = {"main.py", "db.py", "split_worker.py", "h5.py", "h5.html", "h5.js", "admin_ui.html"}
    ignored = {line.strip() for line in (BACKEND / ".dockerignore").read_text().splitlines()}
    assert {f"app/{name}" for name in legacy} <= ignored

    def omit(directory, names):
        cache = {"__pycache__"}
        return cache | (legacy if Path(directory) == BACKEND / "app" else set())

    copytree(BACKEND / "app", tmp_path / "app", ignore=omit)
    program = """
from importlib.util import find_spec
from app import config, qr_gen, wechat_auth, wechat_bill_download, wechat_pay
from app.hope import release, router, staging, worker
assert all(find_spec('app.' + name) is None for name in ('main', 'db', 'h5', 'split_worker'))
assert 'api' in release.COMMANDS and callable(router.create_hope_app)
"""
    subprocess.run([sys.executable, "-B", "-c", program], cwd=tmp_path,
                   env={"HOPE_SKIP_DOTENV": "1"}, capture_output=True, text=True, check=True, timeout=10)
