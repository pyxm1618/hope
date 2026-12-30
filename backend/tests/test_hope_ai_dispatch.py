"""One event loop must keep serving ordinary work during slow model calls."""
import asyncio
import threading

import anyio
import pytest

from app.hope.ai_dispatch import AIDispatch


def test_default_concurrency_and_explicit_override(monkeypatch):
    from app.hope.config import load_hope_settings
    from tests.pg_test_helper import make_test_hope_settings

    base = make_test_hope_settings("postgresql://localhost/hope_test").base
    monkeypatch.delenv("AI_MAX_CONCURRENCY", raising=False)
    assert load_hope_settings(base, validate=False).ai_max_concurrency == 48
    monkeypatch.setenv("AI_MAX_CONCURRENCY", "8")
    assert load_hope_settings(base, validate=False).ai_max_concurrency == 8


def test_model_wait_avoids_general_pool_and_excess_work_is_rejected():
    async def exercise():
        dispatch = AIDispatch(1)
        dispatch.admission.total_tokens = 2
        release = threading.Event()
        running = asyncio.Event()
        loop = asyncio.get_running_loop()

        def slow(allowed):
            assert allowed
            loop.call_soon_threadsafe(running.set)
            assert release.wait(5)
            return 'first'

        default = anyio.to_thread.current_default_thread_limiter()
        previous = default.total_tokens
        default.total_tokens = 1
        first = asyncio.create_task(dispatch.run(slow))
        try:
            await asyncio.wait_for(running.wait(), 2)
            assert default.borrowed_tokens == 0
            second = asyncio.create_task(dispatch.run(lambda allowed: allowed))
            while not dispatch.slots.statistics().tasks_waiting:
                await asyncio.sleep(0)
            assert not await asyncio.wait_for(dispatch.run(lambda allowed: allowed), 1)
            assert await asyncio.wait_for(anyio.to_thread.run_sync(lambda: 'ordinary'), 1) == 'ordinary'
            assert not second.done()
        finally:
            release.set()
            default.total_tokens = previous
        assert await first == 'first'
        assert await second
        assert dispatch.slots.borrowed_tokens == 0

    asyncio.run(asyncio.wait_for(exercise(), 8))


def test_wait_timeout_and_cancellation_never_start_a_late_call_or_leak_capacity(monkeypatch):
    async def exercise():
        dispatch = AIDispatch(1)
        observed = []
        async with dispatch.slots:
            pending = asyncio.create_task(dispatch.run(observed.append))
            while not dispatch.slots.statistics().tasks_waiting:
                await asyncio.sleep(0)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert not observed

        async def hold():
            async with dispatch.slots:
                ready.set()
                await finish.wait()

        ready, finish = asyncio.Event(), asyncio.Event()
        holder = asyncio.create_task(hold())
        await ready.wait()
        try:
            await dispatch.run(observed.append)
            assert observed == [False]
        finally:
            finish.set()
            await holder
        def fail(allowed):
            assert allowed
            raise ValueError("provider error")

        with pytest.raises(ValueError, match="provider error"):
            await dispatch.run(fail)
        await dispatch.run(observed.append)
        assert observed == [False, True]
        assert dispatch.slots.borrowed_tokens == 0

    monkeypatch.setattr('app.hope.ai_dispatch.QUEUE_SECONDS', .1)
    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_http_busy_keeps_receipts_and_quota_while_payments_and_logins_continue(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from datetime import datetime

    from fastapi.testclient import TestClient

    from app.hope.ai_guide import MockAIGuideProvider
    from app.hope.clock import BJ_TZ, Clock
    from app.hope.config import AFTER_SALES_TERMS_VERSION
    from app.hope.router import create_hope_app
    from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
    from tests.test_hope_m5_http_e2e import _csrf, _enter

    monkeypatch.setattr("app.hope.ai_dispatch.QUEUE_SECONDS", 0.1)
    started, release = threading.Event(), threading.Event()

    class SlowProvider(MockAIGuideProvider):
        def next_step(self, **params):
            if params["turns"][0]["content"] == "每周游泳":
                started.set()
                assert release.wait(10)
            return super().next_step(**params)

    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn, ai_max_concurrency=1)
        clock = Clock(datetime(2026, 12, 24, 20, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock, ai_provider=SlowProvider())
        with ExitStack() as stack:
            def buy(index):
                # Separate buyers each have an editable personal seat. All
                # requests compete for the same application-wide AI capacity.
                client = stack.enter_context(TestClient(app, base_url=cfg.public_base_url))
                openid = f"pool-test-{index}"
                headers = _csrf(_enter(client, "/h5/share", openid))
                quote = client.get("/api/hope/checkout/quote").json()
                assert not quote["gift_only"]
                order = client.post("/api/hope/orders", headers=headers, json={
                    "checkout_intent": f"isolated-buyer-{index}", "seat_count": 2,
                    "quote_day": quote["quote_day"], "unlock_date": quote["unlock_date_default"],
                    "terms_version": AFTER_SALES_TERMS_VERSION,
                    "displayed_terms_version": AFTER_SALES_TERMS_VERSION, "return_entry_saved": True, "agreed_after_sales": True,
                }).json()
                assert order["commission_fen"] == 0
                ref = order["out_trade_no"]
                fact = {"appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid, "out_trade_no": ref,
                        "transaction_id": "TX_" + ref, "trade_state": "SUCCESS",
                        "payer": {"openid": openid}, "success_time": clock.now_utc().isoformat(),
                        "amount": {"total": 1000, "payer_total": 1000, "currency": "CNY"}}
                notify = client.post("/api/pay/notify", json={"event_type": "TRANSACTION.SUCCESS", "resource": fact})
                assert notify.status_code == 200 and notify.json()["code"] == "SUCCESS"
                items = client.get("/api/hope/wishes/mine").json()["items"]
                item, = items
                return client, headers, item["my_seat_id"]

            def turn(buyer, text, key):
                client, headers, seat = buyer
                base = f"/api/hope/seats/{seat}"
                version = client.get(base + "/draft").json()["draft_version"]
                payload = {"request_id": key, "user_input": text, "expected_draft_version": version,
                           "processing_consent": True, "processing_provider": "deepseek", "finish_now": True}
                return lambda: client.post(base + "/ai/turn", headers=headers, json=payload)

            def charges():
                with app.state.hope_pg.transaction() as conn:
                    return conn.execute("SELECT sum(attempts) AS n FROM ai_daily_budgets").fetchone()["n"]

            original = buy(1)
            client, headers, first = original
            replay = turn(original, "每天写日记", "original")
            assert replay().json()["type"] == "draft"
            tone = {"request_id": "tone-1", "target_tone": "gentle", "processing_provider": "deepseek",
                    "expected_draft_version": client.get(f"/api/hope/seats/{first}/draft").json()["draft_version"]}
            second = buy(2)
            slow = turn(second, "每周游泳", "slow")
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(slow)
                try:
                    assert started.wait(4)
                    assert replay().json()["idempotent"]
                    third = buy(3)
                    assert len({first, second[2], third[2]}) == 3
                    busy = turn(third, "早上读书", "busy")().json()
                    assert busy["error_code"] == "AI_BUSY" and busy["retryable"]
                    rejected = client.post(f"/api/hope/seats/{first}/ai/tone", headers=headers, json=tone)
                    assert rejected.status_code == 503 and rejected.headers["X-Hope-Error"] == "TONE_NOT_STARTED"
                    assert charges() == 2 and not pending.done()
                    _enter(client, "/h5/share", "pool-test-1")
                finally:
                    release.set()
                assert pending.result().json()["type"] == "draft"
            assert charges() == 2


def test_pacing_spreads_starts_and_recovers_gradually_after_429(monkeypatch):
    from app.hope import ai_dispatch

    now = [100.0]
    monkeypatch.setattr(ai_dispatch, "monotonic", lambda: now[0])
    pace = ai_dispatch.ModelPacer()
    assert pace.claim() == 0
    initial = pace.claim()
    assert 0.04 < initial < 0.1
    now[0] += 30
    assert pace.claim() == 0
    assert pace.claim() == pytest.approx(initial)  # no accumulated burst
    pace.throttle(2)
    assert pace.claim() == pytest.approx(2)
    now[0] += 2
    assert pace.claim() == 0
    assert pace.claim() > initial
    now[0] += 60
    assert pace.claim() == 0
    assert pace.claim() == pytest.approx(initial)


def test_pacing_deadline_releases_slot_and_never_calls_late(monkeypatch):
    from app.hope import ai_dispatch

    async def exercise():
        gate = AIDispatch(48)
        assert gate.admission.total_tokens == 200
        gate.pacer.throttle(2)
        seen = []
        await gate.run(seen.append)
        assert seen == [False]
        assert gate.admission.borrowed_tokens == gate.slots.borrowed_tokens == 0

    monkeypatch.setattr(ai_dispatch, 'QUEUE_SECONDS', 0.05)
    asyncio.run(asyncio.wait_for(exercise(), 2))
