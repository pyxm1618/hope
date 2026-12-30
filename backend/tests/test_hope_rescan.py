"""Same public QR, different customer states. All orders and splits stay local."""
import os
from datetime import datetime

import pytest

from app.hope.clock import BJ_TZ
from app.hope.jobs import claim_due_jobs
from app.hope.orders import confirm_payment_from_wx_payload
from app.hope.profit_sharing import execute_profit_share_job
from tests.pg_test_helper import invite_test_friend
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m2_commerce import _seed_bound_vendor

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")


def test_scan_recovers_product_without_new_order_or_split():
    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, gw, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        _seed_bound_vendor(pg, gw, cfg, clock, "shop-first", "RESCAN_FIRST_001")
        _seed_bound_vendor(pg, gw, cfg, clock, "shop-second", "RESCAN_SECOND_02")

        def snapshot():
            with pg.transaction() as conn:
                rows = conn.execute("""SELECT o.id, o.out_trade_no, o.buyer_user_id, o.promo_code,
                    o.distributor_openid, o.commission_fen, o.pay_status, e.id AS experience_id
                    FROM orders o LEFT JOIN experiences e ON e.order_id=o.id""").fetchall()
                assert len(rows) == 1
                return rows[0]

        run("hope_rescan.cjs", PHASE="buy")
        before = snapshot()
        assert before["pay_status"] == "PAID" and before["commission_fen"] == 300
        assert before["promo_code"] == "RESCAN_FIRST_001" and before["distributor_openid"] == "shop-first"
        invite = invite_test_friend(pg, cfg, clock, before["buyer_user_id"], before["experience_id"])
        run("hope_rescan.cjs", PHASE="friend", INVITE=invite["token"])
        clock.advance(minutes=31)
        jobs = claim_due_jobs(pg, job_types=["PROFIT_SHARE"], worker_id="test-rescan", clock=clock, limit=4)
        assert len(jobs) == 1
        assert execute_profit_share_job(pg, gw, cfg, clock, jobs[0])["outcome"] == "SUCCESS"
        run("hope_rescan.cjs", PHASE="later")
        assert snapshot() == before
        clock.set(datetime(2027, 12, 24, 0, 5, tzinfo=BJ_TZ))
        run("hope_rescan.cjs", PHASE="anniversary")
        assert snapshot() == before
        with pg.transaction() as conn:
            assert conn.execute("SELECT amount_fen FROM profit_sharing_intents").fetchall() == [{"amount_fen":300}]
            assert conn.execute("SELECT count(*) AS n FROM wish_openings").fetchone()["n"] == 1


def test_pending_scan_does_not_reorder():
    with local_browser_server() as (clock, run):
        s = run.app.state
        _seed_bound_vendor(s.hope_pg, s.hope_pay_gw, s.hope_cfg, clock, "shop-first", "RESCAN_FIRST_001")
        run("hope_rescan.cjs", PHASE="pending")
        with s.hope_pg.transaction() as conn:
            assert conn.execute("SELECT pay_status FROM orders").fetchall() == [{"pay_status":"UNPAID"}]
            assert conn.execute("SELECT count(*) AS n FROM profit_sharing_intents").fetchone()["n"] == 0
            number = conn.execute("SELECT out_trade_no FROM orders").fetchone()["out_trade_no"]
        cfg = s.hope_cfg
        closed = confirm_payment_from_wx_payload(s.hope_pg, cfg, clock, resource={
            "appid": cfg.wx_appid, "mchid": cfg.wxpay_mchid, "trade_state": "CLOSED", "out_trade_no": number,
        })
        assert closed["pay_status"] == "CLOSED"
        run("hope_rescan.cjs", PHASE="closed")
        with s.hope_pg.transaction() as conn:
            assert conn.execute("SELECT out_trade_no,pay_status FROM orders").fetchall() == [
                {"out_trade_no": number, "pay_status": "CLOSED"}
            ]
            assert conn.execute("SELECT count(*) AS n FROM profit_sharing_intents").fetchone()["n"] == 0


@pytest.mark.parametrize("minutes,count", [(1, 3), (31, 1)])
def test_gift_purchase_keeps_one_personal_wish_and_both_receipts(minutes, count):
    with local_browser_server() as (clock, run):
        s = run.app.state
        _seed_bound_vendor(s.hope_pg, s.hope_pay_gw, s.hope_cfg, clock, "shop-first", "RESCAN_FIRST_001")
        run("hope_rescan.cjs", PHASE="buy")
        clock.advance(minutes=minutes)
        run("hope_rescan.cjs", PHASE="repurchase", GIFT_COUNT=str(count))
        with s.hope_pg.transaction() as conn:
            orders = conn.execute("""SELECT id,pay_status,entry_source,payer_total_fen,gift_only,
                commission_fen,buyer_user_id FROM orders ORDER BY id""").fetchall()
            assert orders[0]["buyer_user_id"] == orders[1]["buyer_user_id"]
            assert [(o["entry_source"],o["payer_total_fen"],o["gift_only"],o["commission_fen"]) for o in orders] == [
                ("DIRECT_SCAN",1000,False,300),("RENEWAL",500*count,True,0)]
            assert conn.execute("SELECT count(*) AS n FROM seats WHERE role='BUYER'").fetchone()["n"] == 1
            assert conn.execute("SELECT count(*) AS n FROM profit_sharing_intents").fetchone()["n"] == 1
            assert len(orders) == 2 and all(o["pay_status"] == "PAID" for o in orders)
            assert conn.execute("SELECT count(DISTINCT order_id) AS n FROM experiences").fetchone()["n"] == 2
