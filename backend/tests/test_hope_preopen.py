"""One retired test purchase, real purchase rules, isolated providers throughout."""

import os
from datetime import timedelta

import pytest

from app.hope import experiences, orders
from app.hope.auth import resolve_or_create_user
from app.hope.jobs import claim_due_jobs
from app.hope.profit_sharing import execute_profit_share_job
from tests.pg_test_helper import invite_test_friend, seal_test_friend
from tests.test_hope_gift_only_orders import (
    checkout,
    pay,
    approve,
    _settle,
    _seed_bound_vendor,
)
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(
    os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium"
)
def test_retire_exact_refunded_trial_keeps_gifts_history_and_one_real_purchase():
    with local_browser_server(ai_day_attempt_budget=10000) as (clock, run):
        app = run.app.state
        pg, cfg, gw = app.hope_pg, app.hope_cfg, app.hope_pay_gw
        assert cfg.mock_mode and cfg.public_base_url.startswith("http://127.0.0.1:")
        with pg.transaction() as c:
            buyer, friend = [
                resolve_or_create_user(c, cfg, openid=k, now=clock.now_utc())
                for k in ("preopen-buyer", "preopen-friend")
            ]
        f = (pg, gw, cfg, clock, buyer, None)
        _seed_bound_vendor(pg, gw, cfg, clock, "preopen-vendor", "PREOPEN_SALE")
        first = checkout(f, "original-first", 2)
        eid = pay(f, first)["experience_id"]
        inv = invite_test_friend(pg, cfg, clock, buyer["id"], eid)
        experiences.confirm_claim_invite(
            pg,
            cfg.build_cipher(),
            clock,
            token=inv["token"],
            claimer_user_id=friend["id"],
        )
        seal_test_friend(pg, cfg, clock, friend["id"], inv)
        approve(f, first["out_trade_no"], 1000)
        _settle(f)
        pay(f, checkout(f, "original-gift", 1, gift_only=True))
        clock.advance(minutes=31)
        with pg.transaction() as c:
            assert orders.has_paid_order(c, buyer["id"])

            def record(number, uid, age=0):
                c.execute(
                    """INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,
                        resource_id,metadata_json,created_at)
                    SELECT 'SYSTEM','test','RETIRE_PREOPEN_PURCHASE','ORDER',out_trade_no,
                           jsonb_build_object('order_id',id,'buyer_id',%s::bigint),%s
                    FROM orders WHERE out_trade_no=%s""",
                    (uid, clock.now_utc() - timedelta(days=age), number),
                )

            record(first["out_trade_no"], buyer["id"], age=1)
            assert orders.has_paid_order(c, buyer["id"])
            record(first["out_trade_no"], friend["id"])
            assert orders.has_paid_order(c, buyer["id"])
            record(first["out_trade_no"], buyer["id"])
            assert not orders.has_paid_order(c, buyer["id"])
        run("hope_preopen.cjs")
        with pg.transaction() as c:
            assert orders.has_paid_order(c, buyer["id"])
            assert c.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 3
            assert (
                c.execute(
                    "SELECT count(*) AS n FROM sealed_notes WHERE experience_id=%s AND status='BOUND'",
                    (eid,),
                ).fetchone()["n"]
                == 2
            )
            current = c.execute(
                "SELECT * FROM orders ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert (
                current["paid_at"]
                and current["entry_source"] == "DIRECT_SCAN"
                and not current["gift_only"]
            )
            assert (
                current["commission_fen"] == 300
                and current["amount_fen"] == 1000
                and current["profit_sharing_enabled"]
            )
            assert current["distributor_openid"] == "preopen-vendor"
            record(current["out_trade_no"], buyer["id"])
            assert orders.has_paid_order(c, buyer["id"])
        clock.advance(minutes=31)
        jobs = claim_due_jobs(
            pg, job_types=["PROFIT_SHARE"], worker_id="preopen", clock=clock, limit=4
        )
        assert len(jobs) == 1
        assert (
            execute_profit_share_job(pg, gw, cfg, clock, jobs[0])["outcome"]
            == "SUCCESS"
        )
        assert pay(f, first)["idempotent"]
        with pg.transaction() as c:
            assert (
                c.execute(
                    "SELECT count(*) AS n FROM profit_sharing_intents WHERE status='SUCCESS'"
                ).fetchone()["n"]
                == 1
            )
