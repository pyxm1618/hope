"""Use the documented two-day synthetic ledger and actual Chromium routes."""
import os
from contextlib import contextmanager

import pytest

from app.hope.config import ATTEMPTS_PER_PERSON

from tests import test_hope_ops_acceptance as fixture
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium")


@pytest.mark.parametrize("mode", ["drill", "refund", "summary-failure", "report-failure"])
def test_workbench_exact_report_scope_and_failure_retention(monkeypatch, mode):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=100 * ATTEMPTS_PER_PERSON) as (clock, run):
            clock.set(start)
            s = run.app.state
            yield s.hope_pg, s.hope_pay_gw, s.hope_cfg, clock
            run("hope_frontend_report_scope.cjs", HOPE_REPORT_SCOPE_MODE=mode,
                OPS_TEST_LOGIN=s.hope_cfg.admin_password)
    monkeypatch.setattr(fixture, "_env", seeded)
    fixture.test_operations_acceptance_document_example()
