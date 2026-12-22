"""Real Chromium on a local FastAPI server; all orders and identities are synthetic."""
import os
from contextlib import contextmanager

import pytest

from app.hope.bill_jobs import run_operational_alert_scan
from tests import test_hope_ops_acceptance as fixture
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to use Chromium")
def test_real_operator_j_workbench(monkeypatch):
    @contextmanager
    def acceptance_environment(start):
        with local_browser_server() as (clock, run_case):
            clock.set(start)
            state = run_case.app.state
            # Reuse the acceptance fixture's source-of-truth finance assertions
            # and exact two-day local database, without exposing fixture APIs.
            yield state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock
            run_operational_alert_scan(state.hope_pg, state.hope_cfg, clock)
            run_case("hope_j_operator.cjs", HOPE_OPS_PASS=state.hope_cfg.admin_password)

    monkeypatch.setattr(fixture, "_env", acceptance_environment)
    fixture.test_operations_acceptance_document_example()


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to use Chromium")
def test_real_operator_code_inventory_scope_and_trade_period():
    from datetime import datetime, timedelta

    from app.hope.auth import resolve_or_create_user
    from app.hope.clock import BJ_TZ
    from app.hope.codes_ops import apply, change_code, confirm, make_batch

    with local_browser_server() as (clock, run_case):
        clock.set(datetime(2026,12,25,11,tzinfo=BJ_TZ))
        state = run_case.app.state
        pg, gw, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        a=make_batch(pg,clock,request_id="chrome-scope-a",name="A-批次",location="",prefix="SCOPEA",count=1,actor="fixture")
        b=make_batch(pg,clock,request_id="chrome-scope-b",name="B-批次",location="",prefix="SCOPEB",count=2,actor="fixture")
        code=a["items"][0]["code"]
        with pg.transaction() as c:
            seller=resolve_or_create_user(c,cfg,openid="scope-vendor",now=clock.now_utc())
        delivery=change_code(pg,clock,code=code,version=1,action="deliver",actor="fixture",name="A-摊位",
                             delivered_at=clock.now_utc()-timedelta(days=1))
        invitation=change_code(pg,clock,code=code,version=delivery["version"],action="invite",actor="fixture")
        applied=apply(pg,clock,token=invitation["activation_token"],user_id=seller["id"],secret=cfg.app_secret)
        assert confirm(pg,clock,gw,code=code,version=invitation["version"],short=applied["short_code"],actor="fixture",
                       evidence="SYNTHETIC-SCOPE",secret=cfg.app_secret)["state"]=="BOUND"
        with pg.transaction() as c:
            vendor=c.execute("SELECT id FROM distributors WHERE openid=%s", (seller["openid"],)).fetchone()["id"]
        run_case("hope_operator_code_scope.cjs", HOPE_OPS_PASS=cfg.admin_password,
                 HOPE_CODES_A=code, HOPE_CODES_B1=b["items"][0]["code"], HOPE_CODES_B2=b["items"][1]["code"],
                 HOPE_CODES_VENDOR=str(vendor), HOPE_CODES_BATCH_A=str(a["batch_id"]))
