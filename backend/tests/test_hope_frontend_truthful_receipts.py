"""True order/read receipts against isolated PG and Chromium, no external provider."""
import os
from contextlib import contextmanager

import pytest

from app.hope.auth import resolve_or_create_user
from app.hope.config import ATTEMPTS_PER_PERSON
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from app.wechat_pay import PayResult
from tests import test_hope_ops_acceptance as fixture
from tests.test_hope_m2_commerce import _wx_paid_payload
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium")


def make_order(state, clock, name, amount, seats=2):
    with state.hope_pg.transaction("api") as c:
        user=resolve_or_create_user(c,state.hope_cfg,openid=name,now=clock.now_utc())
    order=create_order(state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock,
        buyer_user_id=user["id"],buyer_openid=name,seat_count=seats,checkout_intent=name,
        agreed_after_sales=True,entry_source="ORGANIC",unlock_date_str=clock.today_bj().replace(year=2027).isoformat())
    fact=None
    if amount!="unpaid":
        fact=_wx_paid_payload(order,state.hope_cfg,name,clock.now_bj(),payer_total=amount)
        if amount is None:
            del fact["amount"]["payer_total"]
        assert confirm_payment_from_wx_payload(state.hope_pg,state.hope_cfg,clock,resource=fact)["pay_status"]=="PAID"
    return order,fact


@pytest.mark.parametrize("mode",["amounts","day-ledger","read-race","write-race","legacy-race"])
def test_operator_receipts_are_exact_and_truthful(monkeypatch,mode):
    # 51 historic two-seat orders plus the two current orders (2+3 seats).
    with local_browser_server(ai_day_attempt_budget=(51 * 2 + 2 + 3) * ATTEMPTS_PER_PERSON) as (clock,run):
        state=run.app.state
        assert state.hope_cfg.mock_mode
        if mode=="read-race":
            start=clock.now_utc()
            clock.advance(minutes=-30)
            for i in range(51):
                make_order(state,clock,f"test-receipt-older-{i}","unpaid")
            clock.set(start)
        a,proof=make_order(state,clock,"test-receipt-a",None if mode in ("amounts","day-ledger") else 1000)
        b,_=make_order(state,clock,"test-receipt-b",1500,seats=3)
        if mode in ("amounts","day-ledger"):
            clock.advance(days=1)
            make_order(state,clock,"test-receipt-unknown",None)
            clock.advance(days=1)
            make_order(state,clock,"test-receipt-known",1000)
            clock.advance(days=1)
            make_order(state,clock,"test-receipt-zero",0)
            clock.advance(days=1)
            make_order(state,clock,"test-receipt-unpaid","unpaid")
        if mode=="legacy-race":
            # Historical payment proof is real synthetic channel data; the
            # legacy local confirmation flag has never been backfilled.
            with state.hope_pg.transaction("api") as c:
                c.execute("UPDATE orders SET channel_payment_verified=FALSE WHERE id=%s",(a["order_id"],))
            original=state.hope_pay_gw.query_order
            monkeypatch.setattr(state.hope_pay_gw,"query_order",
                lambda **kw: PayResult(200,"",proof) if kw.get("out_trade_no")==a["out_trade_no"] else original(**kw))
        run("hope_frontend_truthful_receipts.cjs",MODE=mode,OPS_LOGIN=state.hope_cfg.admin_password,
            A=a["out_trade_no"],B=b["out_trade_no"])


@pytest.mark.parametrize("mode",["accepted-outage","lost-accepted","lost-unreceived","definite-rejection","hide-restore","identity-change","preflight-failure"])
def test_owned_case_receipt_recovery(monkeypatch,mode):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=3200) as (clock,run):
            clock.set(start)
            state=run.app.state
            assert state.hope_cfg.mock_mode
            yield state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock
            with state.hope_pg.transaction("api") as c:
                row=c.execute("SELECT out_trade_no,vendor_case_ref::text AS seller_ref FROM orders WHERE checkout_intent='acceptance_a2'").fetchone()
            run("hope_frontend_case_receipt.cjs",MODE=mode,BUY=row["out_trade_no"],SELL=row["seller_ref"])
    monkeypatch.setattr(fixture,"_env",seeded)
    fixture.test_operations_acceptance_document_example()

@pytest.mark.parametrize("mode",["lost-accepted","lost-unreceived","closed-missing","closed-received","reclosed"])
def test_companion_help_receipt_loss(mode):
    from app.hope import experiences as ex
    from app.hope.privacy_cases import scoped_delete
    from tests.pg_test_helper import guide_test_wish
    from tests.test_hope_m4_ai_sms_ops import _buy_paid
    with local_browser_server() as (clock,run):
        state=run.app.state;pg=state.hope_pg;cfg=state.hope_cfg;cipher=cfg.build_cipher()
        assert cfg.mock_mode
        with pg.transaction() as db:
            donor,friend=[resolve_or_create_user(db,cfg,openid='mock-support-'+s,now=clock.now_utc()) for s in ('donor','friend')]
        eid=_buy_paid(pg,state.hope_pay_gw,cfg,clock,donor,intent='local-help-receipt')['experience_id']
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=donor['id'],experience_id=eid)['seats'][0]
        inv=ex.create_self_write_invite(pg,cipher,clock,buyer_user_id=donor['id'],seat_id=seat['seat_id'],
            expected_seat_version=seat['seat_version'],sender_display_name='发信方',recipient_label='朋友',
            attached_note_body='合成私密祝福',confirmed_explicitly=True)
        ex.confirm_claim_invite(pg,cipher,clock,token=inv['token'],claimer_user_id=friend['id'],claimer_display_name='收信方')
        guide_test_wish(pg,cfg,clock,friend['id'],seat['seat_id'])
        request=ex.delete_own_private_content(pg,clock,user_id=donor['id'],impact_acknowledged=True,experience_id=eid)
        clock.advance(seconds=2)
        with pg.transaction() as c:
            scoped_delete(c,uid=donor['id'],eid=eid,request_no=request['request_no'],now=clock.now_utc(),actor='synthetic')
        if mode.startswith("closed-") or mode=="reclosed":
            run("hope_frontend_reopen_receipt.cjs",MODE=mode,INV=inv["token"],EID=str(eid),
                OPS_LOGIN=cfg.admin_password,COMPANION="1")
        else:
            run("hope_frontend_companion_receipt.cjs",MODE=mode,INV=inv["token"],EID=str(eid))
        with pg.transaction() as c:
            rows=c.execute("SELECT author_role,author_user_id FROM support_cases").fetchall()
        assert rows==[{"author_role":"COMPANION","author_user_id":friend["id"]}]


def test_work_scope_delayed_action_receipt(monkeypatch):
    from tests.test_hope_frontend_ops_drill import extra_order
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=3200) as (clock,run):
            clock.set(start);state=run.app.state
            yield state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock
            assert state.hope_cfg.mock_mode
            old=extra_order(state,clock,"ninth-old-unpaid","ORGANIC",False)
            with state.hope_pg.transaction("api") as c:
                c.execute("UPDATE background_jobs SET status='FAILED' WHERE dedupe_key=%s",
                    ("order_expire:"+old["out_trade_no"],))
            clock.set(fixture.bj("2026-12-26T11:00:00"))
            run("hope_frontend_work_receipt.cjs",A=old["out_trade_no"],OPS_LOGIN=state.hope_cfg.admin_password)
    monkeypatch.setattr(fixture,"_env",seeded)
    fixture.test_operations_acceptance_document_example()

@pytest.mark.parametrize("mode",["closed-missing","closed-received","reclosed","open-duplicate"])
def test_buyer_vendor_reopen_receipt_evidence(monkeypatch,mode):
    @contextmanager
    def seeded(start):
        with local_browser_server(ai_day_attempt_budget=3200) as (clock,run):
            clock.set(start);state=run.app.state
            yield state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock
            with state.hope_pg.transaction("api") as c:
                row=c.execute("SELECT out_trade_no,vendor_case_ref::text AS seller_ref FROM orders WHERE checkout_intent='acceptance_a2'").fetchone()
            run("hope_frontend_reopen_receipt.cjs",MODE=mode,BUY=row["out_trade_no"],SELL=row["seller_ref"],OPS_LOGIN=state.hope_cfg.admin_password)
    monkeypatch.setattr(fixture,"_env",seeded)
    fixture.test_operations_acceptance_document_example()

@pytest.mark.parametrize("mode",["created-lost","unreceived","inflight-edit","exact-retry","recovery-rejected"])
def test_batch_intent_payload_not_reused_for_changed_form(mode):
    with local_browser_server() as (clock,run):
        state=run.app.state
        assert state.hope_cfg.mock_mode
        run("hope_frontend_batch_intent.cjs",MODE=mode,OPS_LOGIN=state.hope_cfg.admin_password)
        with state.hope_pg.transaction("api") as conn:
            rows=conn.execute("""SELECT b.name,b.location,count(p.id) AS count,array_agg(p.label ORDER BY p.id) AS labels
                FROM code_batches b JOIN promo_codes p ON p.inventory_batch_id=b.id
                GROUP BY b.id ORDER BY b.id""").fetchall()
        by_name={r["name"]:r for r in rows}
        assert set(by_name)==({"核对甲组"} if mode=="exact-retry" else {"核对甲组","核对乙组"})
        assert by_name["核对甲组"]["location"]=="北门" and by_name["核对甲组"]["count"]==1
        assert by_name["核对甲组"]["labels"][0].startswith("AA")
        if mode!="exact-retry":
            assert by_name["核对乙组"]["location"]=="南门" and by_name["核对乙组"]["count"]==3
            assert all(x.startswith("BB") for x in by_name["核对乙组"]["labels"])


@pytest.mark.parametrize("mode",["ordinary","late-success","late-error","file-change","leave-return"])
def test_bill_import_receipt_bound_to_current_selection(mode,tmp_path):
    from tests.test_hope_operator_bills import _txfile
    with local_browser_server() as (clock,run):
        state=run.app.state;cfg=state.hope_cfg
        assert cfg.mock_mode
        clock.advance(days=2)
        wire=tmp_path/"bill.csv";wire.write_bytes(_txfile(cfg.wxpay_mchid,cfg.wx_appid))
        run("hope_frontend_bill_receipt.cjs",MODE=mode,OPS_LOGIN=cfg.admin_password,CSV=str(wire))

@pytest.mark.parametrize("mode",["success","error"])
def test_selected_code_action_receipt_does_not_pollute_new_selection(mode):
    with local_browser_server() as (clock,run):
        state=run.app.state
        assert state.hope_cfg.mock_mode
        run("hope_frontend_code_row_receipt.cjs",MODE=mode,OPS_LOGIN=state.hope_cfg.admin_password)
