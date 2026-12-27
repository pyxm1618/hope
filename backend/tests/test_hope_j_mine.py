"""Browser smoke coverage for the J archive, support and vendor views."""
from datetime import datetime
from pathlib import Path
import subprocess
import pytest
import httpx
from tests.test_hope_h5_browser_smoke import local_browser_server, pytestmark
from app.hope import codes_ops, experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.sms import MockSmsProvider
from tests.test_hope_m3_experiences import _buy_legacy_experience
from tests.pg_test_helper import observed_draft_version
from tests import test_hope_ops_acceptance as ops
from contextlib import contextmanager

def test_j_archive_orders_activation_and_later(tmp_path):
    otp=tmp_path/"synthetic-otp"

    class Sms(MockSmsProvider):
        def send_verification_code(self, phone, code):
            otp.write_text(code)
            return super().send_verification_code(phone,code)

    with local_browser_server(Sms()) as (clock,run):
        state=run.app.state; cfg=state.hope_cfg; pg=state.hope_pg; c=cfg.build_cipher()
        with pg.transaction("api") as con:
            buyer=resolve_or_create_user(con,cfg,openid="mine-j-buyer",now=clock.now_utc())
        order=_buy_legacy_experience(pg,state.hope_pay_gw,cfg,clock,buyer,seat_count=4)
        _buy_legacy_experience(pg,state.hope_pay_gw,cfg,clock,buyer,seat_count=2,intent="b_other")
        own=ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"][-1]["my_seat_id"]
        ex.save_wish_draft(pg,c,clock,user_id=buyer["id"],seat_id=own,wish_text="这是只在开封后显示的本地合成愿望")
        ex.confirm_seal_wish(pg,c,clock,user_id=buyer["id"],seat_id=own,confirmed_explicitly=True,expected_draft_version=observed_draft_version(pg,own))
        batch=codes_ops.make_batch(pg,clock,request_id="mine-j-activation",name="合成批次",location="合成地点",prefix="MINE",count=1,actor="fixture")
        code=batch["items"][0]["code"]
        codes_ops.change_code(pg,clock,code=code,version=1,action="deliver",name="合成花摊",delivered_at=clock.now_utc(),actor="fixture")
        inv=codes_ops.change_code(pg,clock,code=code,version=2,action="invite",actor="fixture")
        run("hope_j_mine.cjs",PHASE="buyer",REF=order["out_trade_no"],TOKEN=inv["activation_token"],OTP=str(otp))
        clock.set(datetime(2026,12,24,21,51,tzinfo=BJ_TZ))
        with httpx.Client(base_url=cfg.public_base_url,trust_env=False) as admin:
            origin={"Origin":cfg.public_base_url}
            assert admin.post("/api/hope/admin/login",headers=origin,json={"password":cfg.admin_password}).status_code==200
            h={**origin,"X-CSRF-Token":admin.get("/api/hope/admin/session").json()["csrf_token"]}
            cases=admin.get("/api/hope/admin/cases").json()["items"]
            case=next(x for x in cases if x["order_no"]==order["out_trade_no"])
            endpoint="/api/hope/admin/cases/"+case["case_no"]
            for payload in ({"action":"STATUS","status":"IN_REVIEW"},
                            {"action":"REPLY","message":"正在核对同一笔付款。"},
                            {"action":"NOTE","message":"仅运营可见的本地备注。"}):
                assert admin.post(endpoint,headers=h,json=payload).status_code==200
        run("hope_j_mine.cjs",PHASE="case-history",REF=order["out_trade_no"])
        clock.set(datetime(2027,12,24,0,0,tzinfo=BJ_TZ))
        run("hope_j_mine.cjs",PHASE="open")

def test_j_vendor_cross_day_and_feedback(monkeypatch):
    @contextmanager
    def acceptance_environment(start):
        with local_browser_server() as (clock, run):
            clock.set(start)
            state=run.app.state
            yield state.hope_pg,state.hope_pay_gw,state.hope_cfg,clock
            run("hope_j_mine.cjs",PHASE="vendor")

    monkeypatch.setattr(ops,"_env",acceptance_environment)
    ops.test_operations_acceptance_document_example()

def test_j_archive_four_actual_states_keep_compact_actions():
    with local_browser_server() as (clock,run):
        app=run.app.state;cfg=app.hope_cfg;pg=app.hope_pg;c=cfg.build_cipher()
        def bj(year, hour=21):
            return datetime(year,12,31,hour,30,tzinfo=BJ_TZ)
        clock.set(bj(2024))
        with pg.transaction("api") as con:
            owner,friend=[resolve_or_create_user(con,cfg,openid="j-archive-four-"+k,now=clock.now_utc())
                          for k in ("owner","friend")]

        def seal_for(next_year, intent):
            exp=_buy_legacy_experience(pg,app.hope_pay_gw,cfg,clock,owner,unlock=f"{next_year}-12-31",intent=intent)["experience_id"]
            seat=next(row["my_seat_id"] for row in ex.list_my_wishes(pg,clock,user_id=owner["id"])["items"]
                      if row["experience_id"]==exp)
            ex.save_wish_draft(pg,c,clock,user_id=owner["id"],seat_id=seat,wish_text="仅用于验收的私密愿望")
            return ex.confirm_seal_wish(pg,c,clock,user_id=owner["id"],seat_id=seat,confirmed_explicitly=True,
                expected_draft_version=observed_draft_version(pg,seat))["sealed_wish_id"]

        old=seal_for(2025,"archive_opened")
        clock.set(bj(2025))
        ex.open_my_wish(pg,c,clock,user_id=owner["id"],sealed_wish_id=old,revisit_action="SKIP")
        seal_for(2026,"archive_due")
        clock.set(bj(2026,20))
        group=_buy_legacy_experience(pg,app.hope_pay_gw,cfg,clock,friend,unlock="2027-12-31",intent="archive_invite")["experience_id"]
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=friend["id"],experience_id=group)["seats"][0]["seat_id"]
        inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=friend["id"],seat_id=seat,sender_display_name="合成同伴",recipient_label="合成收件人")
        ex.confirm_claim_invite(pg,c,clock,token=inv["token"],claimer_user_id=owner["id"],claimer_display_name="合成收件人")
        clock.set(bj(2026))
        seal_for(2027,"archive_sealed")
        original=next(row for row in ex.list_my_wishes(pg,clock,user_id=owner["id"])["items"] if row["is_buyer"])
        run("hope_j_mine.cjs",PHASE="archive-four",SENT_EXP=str(original["experience_id"]))


def test_j_reminder_error_feedback_without_providers():
    subprocess.run(["node", str(Path(__file__).with_name("hope_sms_feedback.cjs"))], check=True, timeout=120)


def test_mixed_archive_legacy_page_deletion_request():
    from tests.test_hope_m4_ai_sms_ops import _buy_paid
    from tests.pg_test_helper import seal_test_buyer

    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, gateway, cfg = state.hope_pg, state.hope_pay_gw, state.hope_cfg
        clock.set(datetime(2026, 11, 14, 20, tzinfo=BJ_TZ))
        with pg.transaction() as conn:
            owner = resolve_or_create_user(conn, cfg, openid="mixed-browser", now=clock.now_utc())
        # Forty legacy experiences plus one modern experience exercise the actual page boundary.
        for i in range(40):
            order = _buy_legacy_experience(pg, gateway, cfg, clock, owner, intent=f"old-browser-{i}")
            if i == 0:
                oldest = order["experience_id"]
                seal_test_buyer(pg, cfg, clock, owner["id"], oldest)
            clock.advance(days=1)
        modern = _buy_paid(pg, gateway, cfg, clock, owner, intent="new-browser")["experience_id"]
        run("hope_j_mine.cjs", PHASE="mixed-privacy", OLDEST=str(oldest))
        with pg.transaction() as conn:
            assert conn.execute("SELECT user_id,experience_id,status FROM deletion_requests").fetchall() == [
                {"user_id": owner["id"], "experience_id": oldest, "status": "PENDING"}]
            assert conn.execute("SELECT NOT deleted_by_owner AS intact FROM sealed_wishes WHERE experience_id=%s",
                                (oldest,)).fetchone()["intact"]
            assert conn.execute("SELECT count(*) AS n FROM seats WHERE experience_id=%s", (modern,)).fetchone()["n"] == 2


def test_activation_uses_server_deadline_not_device_clock_and_preserves_binding():
    subprocess.run(["node",str(Path(__file__).with_name("hope_activation_deadline.cjs"))],check=True,timeout=90)


@pytest.mark.parametrize("older", ["modern-gift", "no-gift", "legacy-gift"])
def test_archive_paging_keeps_the_readers_selected_record_type(older):
    from app.hope.config import ATTEMPTS_PER_PERSON
    from tests.test_hope_m4_ai_sms_ops import _buy_paid

    with local_browser_server(ai_day_attempt_budget=42 * 2 * ATTEMPTS_PER_PERSON) as (clock, run):
        app = run.app.state
        pg, gw, cfg = app.hope_pg, app.hope_pay_gw, app.hope_cfg
        clock.set(datetime(2026, 12, 24, 7, tzinfo=BJ_TZ))
        with pg.transaction() as conn:
            reader, sender = [resolve_or_create_user(conn, cfg, openid=k, now=clock.now_utc())
                              for k in ("archive-reader", "archive-sender")]
        for idx in range(42):
            gift = idx == 40 or (idx == 0 and older != "no-gift")
            buyer = sender if gift else reader
            exp = _buy_paid(pg, gw, cfg, clock, buyer, intent=f"record-{idx}",
                            legacy=idx < 2 and older == "legacy-gift")["experience_id"]
            if gift:
                seat = ex.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"][0]
                invite = ex.create_self_write_invite(
                    pg, cfg.build_cipher(), clock, buyer_user_id=buyer["id"], seat_id=seat["seat_id"],
                    expected_seat_version=seat.get("seat_version"), sender_display_name="甲", recipient_label="乙",
                    attached_note_body="测试祝福", confirmed_explicitly=True,
                )
                ex.confirm_claim_invite(pg, cfg.build_cipher(), clock, token=invite["token"],
                                        claimer_user_id=reader["id"], claimer_display_name="乙")
            clock.advance(minutes=12)
        run("hope_j_mine.cjs", PHASE="archive-tabs", OLDER=older)
