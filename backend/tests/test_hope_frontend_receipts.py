"""Real local browser regression of receipt-dependent copy and in-memory return edits."""
import os
import subprocess
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep

import pytest

from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.orders import create_order, confirm_payment_from_wx_payload
from app.hope.sms import MockSmsProvider, SmsSendResult
from tests.pg_test_helper import guide_test_wish, seal_test_buyer
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m2_commerce import _wx_paid_payload

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated local Chromium")


def user(state, clock, label):
    with state.hope_pg.transaction("api") as conn:
        return resolve_or_create_user(conn, state.hope_cfg, openid=label, now=clock.now_utc())


def buy(state, clock, owner, future="2027-12-24"):
    order = create_order(state.hope_pg, state.hope_pay_gw, state.hope_cfg, clock,
                         buyer_user_id=owner["id"], buyer_openid=owner["openid"], entry_source="ORGANIC",
                         seat_count=2, unlock_date_str=future, checkout_intent="receipt-"+owner["openid"],
                         agreed_after_sales=True)
    return confirm_payment_from_wx_payload(state.hope_pg, state.hope_cfg, clock,
        resource=_wx_paid_payload(order, state.hope_cfg, owner["openid"], clock.now_bj()))["experience_id"]


def pair(state, clock, label="reply", future="2027-12-24"):
    pg, cfg = state.hope_pg, state.hope_cfg
    cipher = cfg.build_cipher()
    owner, receiver = [user(state, clock, f"receipt-{label}-{who}") for who in ("buyer", "receiver")]
    exp = buy(state, clock, owner, future)
    seat = next(s for s in ex.list_sent_seats(pg, clock, buyer_user_id=owner["id"], experience_id=exp)["seats"] if s["available"])
    card = ex.create_self_write_invite(pg, cipher, clock, buyer_user_id=owner["id"], seat_id=seat["seat_id"],
        sender_display_name="合成赠礼人", recipient_label="合成收礼人", attached_note_body="一份合成祝愿",
        expected_seat_version=seat["seat_version"], confirmed_explicitly=True)
    ex.confirm_claim_invite(pg, cipher, clock, token=card["token"], claimer_user_id=receiver["id"], claimer_display_name="默认落款")
    version = guide_test_wish(pg, cfg, clock, receiver["id"], seat["seat_id"])
    return owner, receiver, exp, seat["seat_id"], card["invite_id"], version


@pytest.mark.parametrize("mode", ["unknown", "lost-request", "lost-save", "phone-change"])
def test_folio_sms_real_receipt_not_assumed(tmp_path, mode):
    otp = tmp_path/"synthetic-code"
    class LocalMailbox(MockSmsProvider):
        def send_verification_code(self, phone, code):
            otp.write_text(code)
            res = super().send_verification_code(phone, code)
            return SmsSendResult("UNKNOWN", "", "synthetic timeout") if mode == "unknown" else res

    with local_browser_server(LocalMailbox()) as (clock, run):
        s = run.app.state
        u = user(s, clock, "receipt-sms")
        exp = buy(s, clock, u)
        seal_test_buyer(s.hope_pg, s.hope_cfg, clock, u["id"], exp)
        run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE=mode, HOPE_SYNTHETIC_OTP=str(otp))
        item = ex.list_my_wishes(s.hope_pg, clock, user_id=u["id"])["items"][0]
        assert item["sms_reminder_status"] == ("NOT_SUBSCRIBED" if mode == "phone-change" else "ACTIVE")


@pytest.mark.parametrize("legacy", [False, True], ids=["folio", "legacy"])
def test_real_cancel_receipt_matches_concurrent_delivery(tmp_path, legacy):
    from tests.test_hope_m4_ai_sms_ops import _buy_paid
    p = MockSmsProvider()
    with local_browser_server(p) as (clock, run):
        s = run.app.state
        u = user(s, clock, "receipt-cancel")
        exp = _buy_paid(s.hope_pg, s.hope_pay_gw, s.hope_cfg, clock, u, intent="receipt-cancel", legacy=legacy)["experience_id"]
        seal_test_buyer(s.hope_pg, s.hope_cfg, clock, u["id"], exp)
        phone = "13800000093"
        s.hope_sms.request_verification_code(user_id=u["id"], experience_id=exp, phone=phone)
        s.hope_sms.subscribe_unlock_reminder(user_id=u["id"], experience_id=exp, phone=phone, code=p.sent_codes[phone])
        origin = s.hope_cfg.public_base_url
        script = Path(__file__).with_name("hope_frontend_receipts.cjs")
        with subprocess.Popen(["node", str(script)], env=os.environ|{"HOPE_BROWSER_ORIGIN":origin,
                "HOPE_RECEIPT_MODE":"cancel-legacy" if legacy else "cancel",
                "HOPE_BROWSER_NOW":clock.now_bj().isoformat(), "HOPE_SYNC_DIR":str(tmp_path)}) as proc:
            deadline = monotonic()+20
            while not (tmp_path/"open").exists() and monotonic()<deadline and proc.poll() is None:
                sleep(.05)
            try:
                assert (tmp_path/"open").exists()
                clock.set(datetime(2027, 12, 24, 0, 5, tzinfo=BJ_TZ))
                receipts = s.hope_sms.dispatch_due_reminders(worker_id="receipt-local-only", limit=1)
                assert receipts[0]["status"]=="SENT"
                (tmp_path/"ready").touch()
                assert proc.wait(timeout=25)==0
            finally:
                if proc.poll() is None:
                    proc.terminate()
        assert ex.list_my_wishes(s.hope_pg, clock, user_id=u["id"])["items"][0]["sms_reminder_status"] == "SENT"


@pytest.mark.parametrize("mode", ["reply-back", "reply-rejected", "reply-lost", "reply-restart", "reply-reload", "reply-reload-failed"])
def test_reply_autosave_and_verified_reentry(mode):
    with local_browser_server() as (clock, run):
        s = run.app.state
        _, receiver, _, seat, _, _ = pair(s, clock)
        run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE=mode)
        with s.hope_pg.transaction("api") as conn:
            row = conn.execute("SELECT reply_version FROM wish_drafts WHERE seat_id=%s", (seat,)).fetchone()
        assert row["reply_version"] >= (2 if mode in {"reply-rejected", "reply-lost"} else 1)


@pytest.mark.parametrize("new_year", [False, True])
def test_studio_actual_open_date_for_next_day_and_new_year(new_year):
    with local_browser_server() as (clock, run):
        s = run.app.state
        if new_year:
            clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        u = user(s, clock, "receipt-date")
        exp = buy(s, clock, u, "2027-12-31" if new_year else "2027-12-24")
        with s.hope_pg.transaction("api") as conn:
            seat = conn.execute("SELECT id FROM seats WHERE experience_id=%s AND role='BUYER'", (exp,)).fetchone()
        guide_test_wish(s.hope_pg, s.hope_cfg, clock, u["id"], seat["id"])
        # On the actual purchase day the approved anniversary language stays.
        run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE="date", HOPE_DATE_EXACT="1",
            HOPE_OPEN_DATE="2027-12-31" if new_year else "2027-12-24")
        clock.set(datetime(2027, 1, 1, 9, tzinfo=BJ_TZ) if new_year else datetime(2026, 12, 25, 9, tzinfo=BJ_TZ))
        run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE="date", HOPE_DATE_EXACT="0",
            HOPE_OPEN_DATE="2027-12-31" if new_year else "2027-12-24")


@pytest.mark.parametrize("first_open_late", [False, True])
def test_late_history_keeps_actual_original_and_open_dates(first_open_late):
    with local_browser_server() as (clock, run):
        s = run.app.state
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        owner, receiver, exp, seat, invite, version = pair(s, clock, "history", "2027-12-31")
        seal_test_buyer(s.hope_pg, s.hope_cfg, clock, owner["id"], exp)
        rr = ex.save_reply(s.hope_pg, s.hope_cfg.build_cipher(), clock, seat_id=seat, user_id=receiver["id"],
            invite_id=invite, expected_reply_version=0, expected_draft_version=version, body="合成回赠", signature="合成落款")
        ex.confirm_seal_wish(s.hope_pg, s.hope_cfg.build_cipher(), clock, seat_id=seat, user_id=receiver["id"],
            expected_draft_version=version, expected_invite_id=invite, expected_reply_version=rr["reply_version"], confirmed_explicitly=True)
        if not first_open_late:
            clock.set(datetime(2027, 12, 31, 9, tzinfo=BJ_TZ))
            run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE="history", HOPE_DATE_EXACT="1")
        clock.set(datetime(2029, 3, 18, 9, tzinfo=BJ_TZ))
        run("hope_frontend_receipts.cjs", HOPE_RECEIPT_MODE="history", HOPE_DATE_EXACT="0")
