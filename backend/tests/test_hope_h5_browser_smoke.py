"""Opt-in real Chromium test. Requires Node + Playwright and an isolated PostgreSQL DSN."""
from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import shutil
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from app.hope.sms import MockSmsProvider
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings


pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to run Chromium")


@contextmanager
def local_browser_server(provider=None, **settings):
    node = shutil.which("node")
    assert node, "Node is required for the Chromium smoke"
    with isolated_test_schema() as dsn, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        port = listener.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        cfg = make_test_hope_settings(dsn, base_overrides={"public_base_url": origin}, **settings)
        clock = Clock(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock, sms_provider=provider)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and worker.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "local smoke backend failed to start"
            def run_case(filename, **env):
                script = Path(__file__).with_name(filename)
                run = subprocess.run([node, str(script)], env=os.environ | {"HOPE_BROWSER_ORIGIN": origin, "HOPE_BROWSER_NOW": clock.now_bj().isoformat()} | env,
                                     capture_output=True, text=True, timeout=120, check=False)
                assert run.returncode == 0, run.stdout + run.stderr
            run_case.app = app
            yield clock, run_case
        finally:
            server.should_exit = True
            worker.join(timeout=10)

def test_browser_session_privacy_fixture():
    script = Path(__file__).with_name("hope_browser_session_privacy.cjs")
    run = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=45, check=False)
    assert run.returncode == 0, run.stdout + run.stderr



def test_deploy_staging_browser_walks_j_and_restores_unsealed_draft():
    script = Path(__file__).resolve().parents[2] / "deploy" / "staging-browser-smoke.cjs"
    with local_browser_server() as (_, browser):
        result = subprocess.run(["node", str(script)], timeout=90, check=False, text=True, capture_output=True,
                                env=os.environ | {"HOPE_BROWSER_ORIGIN": browser.app.state.hope_cfg.public_base_url})
        assert result.returncode == 0, result.stdout + result.stderr

@pytest.fixture
def historical_browser_checkout(monkeypatch):
    """Only legacy journeys exercise the discontinued independent notes and gifts."""
    from app.hope import router
    from tests.pg_test_helper import historical_order
    original = router.create_order

    def pending_order(pg, *args, **kwargs):
        row = original(pg, *args, **kwargs)
        if row["pay_status"] == "UNPAID" and row["product_version"] == 2:
            historical_order(pg, row)
        return row

    monkeypatch.setattr(router, "create_order", pending_order)


def test_h5_browser_smoke(historical_browser_checkout):
    with local_browser_server() as (_, run_case):
        run_case("hope_h5_browser_smoke.cjs")


@pytest.mark.parametrize('reduced', (0, 1), ids=('motion', 'reduced-motion'))
def test_h5_mobile_lifecycle(tmp_path, reduced, historical_browser_checkout):
    # A synthetic fixture mailbox. No network SMS and no test-only endpoint in the app.
    otp = tmp_path / "sample-sms"
    class FixtureSMS(MockSmsProvider):
        def send_verification_code(self, phone, code):
            result = super().send_verification_code(phone, code)
            otp.write_text(code)
            return result

    with local_browser_server(FixtureSMS()) as (clock, run_case):
        for phase, instant in [
            ("buy", datetime(2026,12,24,21,30,tzinfo=BJ_TZ)),
            ("join", datetime(2026,12,25,12,0,tzinfo=BJ_TZ)),
            ("expired", datetime(2026,12,25,21,30,tzinfo=BJ_TZ)),
            ("open", datetime(2027,12,24,0,0,tzinfo=BJ_TZ)),
        ]:
            clock.set(instant)
            run_case("hope_mobile_lifecycle.cjs", HOPE_PHASE=phase, HOPE_TEST_OTP=str(otp),
                     HOPE_TEST_STATE=str(tmp_path / "sample-cards.json"), HOPE_VELVET_REDUCED=str(reduced),
                     HOPE_VISUAL_DIR="" if reduced else os.environ.get("HOPE_VISUAL_DIR", ""))

def test_h5_mobile_vendor(tmp_path):
    from app.hope import codes_ops

    with local_browser_server() as (clock, run_case):
        app = run_case.app.state
        pg = app.hope_pg
        batch = codes_ops.make_batch(pg,clock,request_id="mobile-test-batch",name="手机端模拟",
                                     location="测试",prefix="TEST",count=1,actor="fixture")
        code = batch["items"][0]["code"]
        codes_ops.change_code(pg,clock,code=code,version=1,action="deliver",name="测试花摊",
                              delivered_at=clock.now_utc(),actor="fixture")
        invite = codes_ops.change_code(pg,clock,code=code,version=2,action="invite",actor="fixture")
        env = dict(HOPE_TEST_STATE=str(tmp_path/"vendor-synthetic.json"), HOPE_TEST_CODE=code,
                   HOPE_TEST_INVITE=invite["activation_token"])
        run_case("hope_mobile_lifecycle.cjs", HOPE_PHASE="vendor-apply", **env)
        import json
        short = json.loads(Path(env["HOPE_TEST_STATE"]).read_text())["short"]
        assert codes_ops.confirm(pg,clock,app.hope_pay_gw,code=code,version=3,short=short,actor="fixture",
                                 evidence="mock-operator",secret=app.hope_cfg.app_secret)["state"] == "BOUND"
        run_case("hope_mobile_lifecycle.cjs", HOPE_PHASE="vendor-sale", **env)
        codes_ops.change_code(pg,clock,code=code,version=4,action="pause",reason="模拟收摊",actor="fixture")
        run_case("hope_mobile_lifecycle.cjs", HOPE_PHASE="vendor-paused", **env)


def test_h5_mobile_checkout_consent_and_recovery():
    # Two paid orders, six terminal-state probes and three bridge timing cases.
    with local_browser_server(ai_day_attempt_budget=(2 + 6 + 3) * 2 * 52) as (_, run_case):
        run_case("hope_mobile_checkout.cjs")
        with run_case.app.state.hope_pg.transaction() as conn:
            assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 11


def test_h5_mobile_checkout_recovers_original_after_reload_and_session_timeout():
    with local_browser_server() as (_, run_case):
        run_case("hope_mobile_checkout.cjs", HOPE_RESTORE_ORDER="1")
        with run_case.app.state.hope_pg.transaction() as conn:
            rows = conn.execute("SELECT seat_count, amount_fen, pay_status FROM orders").fetchall()
            assert rows == [{"seat_count": 5, "amount_fen": 2500, "pay_status": "UNPAID"}]


def test_h5_mobile_checkout_capacity_blocks_cashier_but_keeps_original_query():
    with local_browser_server() as (clock, run_case):
        run_case("hope_mobile_checkout.cjs", HOPE_EXPIRY_STAGE="create")
        state = run_case.app.state
        with state.hope_pg.transaction() as conn:
            order = conn.execute("SELECT out_trade_no FROM orders WHERE pay_status='UNPAID' AND pay_params_json IS NOT NULL").fetchone()
            assert order
            conn.execute("INSERT INTO ai_daily_budgets VALUES (%s,%s)", (clock.today_bj(), state.hope_cfg.ai_day_attempt_budget))
        run_case("hope_mobile_checkout.cjs", HOPE_CAPACITY_ORDER=order["out_trade_no"])
        with state.hope_pg.transaction() as conn:
            assert conn.execute("SELECT pay_status FROM orders").fetchall() == [{"pay_status": "UNPAID"}]


def test_h5_handset_slow_cannot_reopen_expired_order(tmp_path):
    with local_browser_server() as (clock, run_case):
        run_case("hope_mobile_checkout.cjs", HOPE_EXPIRY_STAGE="create")
        clock.advance(minutes=16)
        run_case("hope_mobile_checkout.cjs", HOPE_EXPIRY_STAGE="read")
        def advance_at_bridge():
            deadline = monotonic() + 12
            while not (tmp_path / "clock.ready").exists() and monotonic() < deadline:
                sleep(0.015)
            if (tmp_path / "clock.ready").exists():
                clock.advance(minutes=16)
                (tmp_path / "clock.advanced").touch()
        advance = Thread(target=advance_at_bridge,daemon=True)
        advance.start()
        try:
            run_case("hope_mobile_checkout.cjs", HOPE_CLOCK_SIGNAL=str(tmp_path / "clock"))
        finally:
            advance.join(timeout=15)


def test_new_checkout_joint_letters_and_return_without_buyer_wish():
    with local_browser_server() as (clock, run_case):
        run_case("hope_joint_letters.cjs", HOPE_PHASE="buy")
        clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
        from tests.test_hope_m2_commerce import _seed_bound_vendor
        state = run_case.app.state
        _seed_bound_vendor(state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock, "renew-vendor", "RENEW_ABCDEFGHJK")
        run_case("hope_joint_letters.cjs", HOPE_PHASE="read")


def test_guest_can_finish_after_fifty_failed_attempts():
    from app.hope.ai_guide import MockAIGuideProvider

    with local_browser_server() as (_, run_case):
        state = run_case.app.state
        provider = MockAIGuideProvider(fail_mode="timeout")
        state.hope_ai.provider = provider
        run_case("hope_joint_letters.cjs", HOPE_PHASE="exhausted")
        assert provider.call_count == 50
        with state.hope_pg.transaction() as conn:
            assert conn.execute("SELECT attempts FROM ai_daily_budgets").fetchone()["attempts"] == 50
            assert conn.execute("SELECT count(*) AS n FROM sealed_wishes").fetchone()["n"] == 1


def test_admin_browser_persistent_capacity_and_protected_minimum():
    with local_browser_server(ai_day_attempt_budget=104) as (_, run_case):
        run_case("hope_mobile_checkout.cjs", HOPE_EXPIRY_STAGE="create")
        state = run_case.app.state
        run_case("hope_capacity.cjs", HOPE_LOCAL_ADMIN_FIXTURE=state.hope_cfg.admin_password)
        with state.hope_pg.transaction() as conn:
            assert conn.execute("SELECT day_limit FROM ai_capacity_changes ORDER BY revision").fetchall() == [
                {"day_limit": 52000}, {"day_limit": 156}, {"day_limit": 104}]
