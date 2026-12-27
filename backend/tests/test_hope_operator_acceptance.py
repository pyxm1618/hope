"""End-to-end operator checks. All identifiers, financial events and codes are synthetic."""
from contextlib import contextmanager
import os

import pytest

from app.hope.bill_jobs import run_operational_alert_scan
from app.hope.codes_ops import make_batch
from app.hope.support_cases import _submit, BuyerCase
from tests import test_hope_ops_acceptance as example
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")


@pytest.mark.parametrize("scenario", ["inventory", "scope", "privacy", "filters", "dates", "exports", "cases",
                                      "lost", "scan", "zero", "ratios"])
def test_admin_acceptance(monkeypatch, scenario):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=52000) as (clock, run):
            clock.set(start)
            state = run.app.state
            pg, cfg = state.hope_pg, state.hope_cfg
            assert cfg.mock_mode
            yield pg, state.hope_pay_gw, cfg, clock
            if scenario == "inventory":
                make_batch(pg, clock, request_id="test-more-inventory", name="分页", location="南门",
                           prefix="MOCK", count=55, actor="fixture")
            if scenario == "cases":
                with pg.transaction("api") as c:
                    order = c.execute("SELECT out_trade_no,buyer_user_id FROM orders WHERE checkout_intent='acceptance_n1'").fetchone()
                _submit(pg, clock, order["out_trade_no"], "BUYER", {"uid": order["buyer_user_id"]},
                        BuyerCase(reason="OTHER", message="合成售后问题"))
            run_operational_alert_scan(pg, cfg, clock)
            run("hope_operator_acceptance.cjs", SCENARIO=scenario, OPS_LOGIN=cfg.admin_password)
    monkeypatch.setattr(example, "_env", seeded)
    example.test_operations_acceptance_document_example()
