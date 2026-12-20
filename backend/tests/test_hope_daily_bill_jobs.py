from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.hope.auth import resolve_or_create_user
from app.hope.bill_jobs import FixtureTransactionBills, list_local_alerts, run_local_daily_check, run_mock_transaction_pull, run_operational_alert_scan
from app.hope.bill_reconcile import apply_bill, bill_status
from app.hope.clock import BJ_TZ, Clock
from app.hope.orders import create_order
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_operator_bills import DAY, PAID, PREFIX, _operator, _txfile


def test_mock_daily_intake_is_disabled_by_default_and_not_live():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(datetime(2026, 12, 25, 9, 59, tzinfo=BJ_TZ))
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url):
            raw = _txfile(cfg.wxpay_mchid, cfg.wx_appid)
            fixture = FixtureTransactionBills({DAY: raw})
            assert run_mock_transaction_pull(pg, cfg, clock) == {"status": "DISABLED"}
            assert run_mock_transaction_pull(pg, cfg, clock, fixture) == {"status": "NOT_DUE"}
            with pytest.raises(ValueError):
                run_mock_transaction_pull(pg, replace(cfg, app_env="production"), clock, fixture)
            clock.advance(minutes=1)
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(lambda _: run_mock_transaction_pull(pg, cfg, clock, fixture), range(2)))
            assert {r["status"] for r in outcomes} == {"IMPORTED", "ALREADY_CHECKED"}
            result = bill_status(pg, cfg, clock, "TRANSACTION", DAY)
            assert result["bill"]["import_source"] == "MOCK_FIXTURE"
            assert result["status"] == "NEEDS_REVIEW"  # unknown fixtures do not create financial records
            with pg.transaction() as conn:
                assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 0
                assert conn.execute("SELECT actor_type FROM audit_events WHERE event_type='BILL_IMPORTED'").fetchone() == {
                    "actor_type": "WORKER"
                }
            clock.advance(days=1)
            assert run_mock_transaction_pull(pg, cfg, clock, fixture)["status"] == "WAITING_BILL"
            assert bill_status(pg, cfg, clock, "TRANSACTION", clock.today_bj().replace(day=25))["label"] == "待取账"
            clock.advance(days=1)
            assert run_mock_transaction_pull(pg, cfg, clock, FixtureTransactionBills({
                clock.today_bj().replace(day=26): b"not an official-format fixture"
            }))["status"] == "INVALID_FIXTURE"


def test_daily_check_refreshes_import_and_local_financial_alerts_without_editing_orders():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(PAID)
        app = create_hope_app(cfg, clock=clock)
        pg = app.state.hope_pg
        with TestClient(app, base_url=cfg.public_base_url) as client:
            with pg.transaction() as conn:
                buyer = resolve_or_create_user(conn, cfg, openid="bill-watch-buyer", now=PAID)
            order = create_order(pg, app.state.hope_pay_gw, cfg, clock, buyer_user_id=buyer["id"],
                                 buyer_openid="bill-watch-buyer", seat_count=2, unlock_date_str="2027-12-24",
                                 checkout_intent="bill-watch-order", agreed_after_sales=True, entry_source="ORGANIC")
            with pg.transaction() as conn:
                conn.execute("UPDATE orders SET pay_status='ANOMALY_REVIEW' WHERE out_trade_no=%s", (order["out_trade_no"],))
            clock.advance(days=1)
            raw = _txfile(cfg.wxpay_mchid, cfg.wx_appid, order=order["out_trade_no"])
            preview = apply_bill(pg, cfg, clock, "TRANSACTION", DAY, raw, None, operator="test")
            apply_bill(pg, cfg, clock, "TRANSACTION", DAY, raw, preview["file_digest"], operator="test")
            fixture = FixtureTransactionBills({DAY:raw})
            assert run_mock_transaction_pull(pg, cfg, clock, fixture)["status"] == "EXISTING_REVIEWED"
            assert run_local_daily_check(pg, cfg, clock) == {"status": "CHECKED", "reviewed_bills": 0, "local_alerts": 1}
            assert run_local_daily_check(pg, cfg, clock)["status"] == "ALREADY_CHECKED"
            assert client.get(PREFIX + "/alerts").status_code == 401
            sec = _operator(client, cfg)
            first = client.get(PREFIX + "/alerts", headers=sec).json()["alerts"][0]
            assert first["signal"] == "PAYMENT_REVIEW" and first["occurrences"] == 1
            clock.advance(days=1)
            assert run_local_daily_check(pg, cfg, clock) == {"status": "CHECKED", "reviewed_bills": 1, "local_alerts": 1}
            after = list_local_alerts(pg, cfg)["alerts"][0]
            assert first["id"] == after["id"] and after["occurrences"] == 2
            with pg.transaction() as conn:
                row = conn.execute("SELECT pay_status,payer_total_fen FROM orders").fetchone()
                assert row == {"pay_status": "ANOMALY_REVIEW", "payer_total_fen": None}
                conn.execute("UPDATE orders SET pay_status='CLOSED' WHERE out_trade_no=%s", (order["out_trade_no"],))
            clock.advance(days=1)
            assert run_local_daily_check(pg, cfg, clock)["local_alerts"] == 0
            assert list_local_alerts(pg, cfg)["alerts"] == []
            with pg.transaction() as conn:
                assert conn.execute("SELECT present FROM hope_financial_watch").fetchone() == {"present": False}


def test_operational_alerts_scan_deadline_reopen_and_permission():
    with isolated_test_schema() as dsn:
        cfg = make_test_hope_settings(dsn)
        clock = Clock(PAID)
        app = create_hope_app(cfg,clock=clock)
        pg = app.state.hope_pg
        with TestClient(app,base_url=cfg.public_base_url) as client:
            with pg.transaction() as conn:
                buyer=resolve_or_create_user(conn,cfg,openid="watch-review-buyer",now=PAID)
            o=create_order(pg,app.state.hope_pay_gw,cfg,clock,buyer_user_id=buyer["id"],
                           buyer_openid=buyer["openid"],seat_count=2,unlock_date_str="2027-12-24",
                           checkout_intent="watch-review-intent",agreed_after_sales=True,entry_source="ORGANIC")
            ref=o["out_trade_no"]
            with pg.transaction() as conn:
                row=conn.execute("SELECT id FROM orders WHERE out_trade_no=%s",(ref,)).fetchone()
                conn.execute("""INSERT INTO profit_sharing_intents(order_id,out_trade_no,transaction_id,out_order_no,
                    receiver_openid,amount_fen,eligible_at,created_at,updated_at)
                    VALUES(%s,%s,'tx-alert','split-alert','mock-receiver',300,%s,%s,%s)""",(row["id"],ref,PAID,PAID,PAID))
            assert run_operational_alert_scan(pg,cfg,clock)["observed"]==0
            clock.advance(seconds=169)
            assert run_operational_alert_scan(pg,cfg,clock)["observed"]==0
            clock.advance(seconds=11)
            with ThreadPoolExecutor(max_workers=2) as executor:
                runs=list(executor.map(lambda _:run_operational_alert_scan(pg,cfg,clock),[0,1]))
            assert {r["status"] for r in runs}=={"CHECKED","NOT_DUE"}
            observed=list_local_alerts(pg,cfg)["alerts"][0]
            assert observed["first_seen_at"]==PAID+timedelta(minutes=3)
            assert observed["signal"]=="SPLIT_STALE" and observed["occurrences"]==1
            action=PREFIX+"/alerts/"+str(observed["id"])+"/review"
            form={"assigned_to":"ops-1","next_step":"核对微信原分账单"}
            assert client.post(action,json=form).status_code==401
            sec=_operator(client,cfg)
            assert client.post(action,headers=sec,json=form).status_code==200
            assert list_local_alerts(pg,cfg)["alerts"][0]["assigned_to"]=="ops-1"
            with pg.transaction() as conn:
                assert conn.execute("SELECT status FROM profit_sharing_intents").fetchone()=={"status":"PENDING"}
                assert conn.execute("SELECT pay_status FROM orders").fetchone()=={"pay_status":"UNPAID"}
                conn.execute("UPDATE profit_sharing_intents SET status='SUCCESS',receiver_success_at=%s,wx_detail_id='detail-late'",(clock.now_utc(),))
            clock.advance(seconds=11)
            assert run_operational_alert_scan(pg,cfg,clock)["observed"]==0
            assert list_local_alerts(pg,cfg)["alerts"]==[]
            old=list_local_alerts(pg,cfg,include_cleared=True)["alerts"][0]
            assert old["id"]==observed["id"] and old["resolved_at"] is not None
            with pg.transaction() as conn:
                # A separately observed late anomaly, then a recurrence of the time-based condition.
                conn.execute("UPDATE profit_sharing_intents SET status='MANUAL_REVIEW'")
            clock.advance(seconds=11)
            assert run_operational_alert_scan(pg,cfg,clock)["observed"]==1
            assert [r["signal"] for r in list_local_alerts(pg,cfg)["alerts"]]==["SPLIT_REVIEW"]
            with pg.transaction() as conn:
                conn.execute("UPDATE profit_sharing_intents SET status='PROCESSING'")
            clock.advance(seconds=11)
            assert run_operational_alert_scan(pg,cfg,clock)["observed"]==1
            reopened=list_local_alerts(pg,cfg)["alerts"][0]
            assert reopened["id"]==observed["id"] and reopened["occurrences"]==2
            assert reopened["assigned_to"]=="ops-1" and reopened["reviewed_at"] is None and reopened["resolved_at"] is None
