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
