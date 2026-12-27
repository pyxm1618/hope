"""Authorized local operational receipts and cross-period scope; no live channels."""
import os
from contextlib import contextmanager

import pytest

from app.hope.auth import resolve_or_create_user
from app.hope.config import ATTEMPTS_PER_PERSON
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from app.hope.bill_jobs import run_operational_alert_scan
from tests import test_hope_ops_acceptance as fixture
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium")


def extra_order(state, clock, label, source, paid):
    with state.hope_pg.transaction("api") as c:
        user = resolve_or_create_user(c, state.hope_cfg, openid=label, now=clock.now_utc())
    order = create_order(state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock,
        buyer_user_id=user["id"], buyer_openid=label, seat_count=2, unlock_date_str="2027-12-25",
        checkout_intent=label, agreed_after_sales=True, entry_source=source)
    if paid:
        fact=fixture._wx_paid_payload(order,state.hope_cfg,label,clock.now_bj())
        assert confirm_payment_from_wx_payload(state.hope_pg,state.hope_cfg,clock,resource=fact)["pay_status"]=="PAID"
    return order


@pytest.mark.parametrize("mode", ["metrics", "multisource-page", "exact-order", "failed-scopes", "auxiliary-scopes"])
def test_real_operator_drill_and_query_receipt(monkeypatch, mode):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=250*ATTEMPTS_PER_PERSON) as (clock, run):
            clock.set(start)
            s=run.app.state
            yield s.hope_pg,s.hope_pay_gw,s.hope_cfg,clock
            if mode=="multisource-page":
                extra_order(s,clock,"compare-share","SHARE",True)
                extra_order(s,clock,"compare-renewal","RENEWAL",True)
                clock.set(fixture.bj("2026-12-25T00:20:00"))
                # Force a full first page with no paid contributors, while
                # the real server's whole-snapshot count is still three.
                for i in range(51):
                    extra_order(s,clock,f"compare-unpaid-{i}","ORGANIC",False)
            if mode=="exact-order":
                unpaid=extra_order(s,clock,"compare-old-unpaid","ORGANIC",False)
                with s.hope_pg.transaction("api") as c:
                    c.execute("UPDATE background_jobs SET status='FAILED' WHERE dedupe_key=%s",
                        ("order_expire:"+unpaid["out_trade_no"],))
            if mode=="auxiliary-scopes":
                from app.hope.support_cases import _submit, BuyerCase
                with s.hope_pg.transaction("api") as c:
                    orders=c.execute("SELECT out_trade_no,buyer_user_id FROM orders WHERE checkout_intent IN ('acceptance_n1','acceptance_b1') ORDER BY id").fetchall()
                assert len(orders)==2
                for i,o in enumerate(orders):
                    _submit(s.hope_pg,clock,o["out_trade_no"],"BUYER",{"uid":o["buyer_user_id"]},
                        BuyerCase(reason="OTHER",message=f"合成工单 {i}"))
            run_operational_alert_scan(s.hope_pg,s.hope_cfg,clock)
            clock.set(fixture.bj("2026-12-26T11:00:00"))
            run("hope_frontend_ops_drill.cjs",HOPE_DRILL_MODE=mode,OPS_LOGIN=s.hope_cfg.admin_password)
    monkeypatch.setattr(fixture,"_env",seeded)
    fixture.test_operations_acceptance_document_example()
