"""UI adopts a verified proposal only after acceptance; stale old question is not forced."""
import os
from datetime import datetime

import pytest

from app.hope import experiences as ex
from app.hope.ai_guide import AIGuideService, MockAIGuideProvider
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m4_ai_sms_ops import _buy_paid

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")


def test_frozen_tone_adoption_and_rejection():
    with local_browser_server() as (clock,run):
        clock.set(datetime(2026,12,31,21,30,tzinfo=BJ_TZ))
        run("hope_frozen_tone.cjs",CHECK_ADOPT="yes")
        run("hope_frozen_tone.cjs",CHECK_ADOPT="no")


def test_frozen_stale_revisit_bypasses_old_question():
    with local_browser_server() as (clock,run):
        clock.set(datetime(2026,12,24,21,30,tzinfo=BJ_TZ))
        state=run.app.state
        pg,cfg,gw=state.hope_pg,state.hope_cfg,state.hope_pay_gw
        cipher=cfg.build_cipher()
        with pg.transaction("api") as conn:
            user=resolve_or_create_user(conn,cfg,openid="folio-stale-revisit",now=clock.now_utc())
        _buy_paid(pg,gw,cfg,clock,user,intent="folio_stale_revisit")
        seat=ex.list_my_wishes(pg,clock,user_id=user["id"])["items"][0]["my_seat_id"]
        who={"user_id":user["id"],"seat_id":seat}
        ai=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider())
        ai.submit_turn(**who,request_id="first",user_input="想换工作，也想有时间陪家人")
        ai.submit_turn(**who,request_id="second",user_input="能保住周末就不换了")
        reply=ai.submit_turn(**who,request_id="finish",user_input="守住陪家人的时间",finish_now=True)
        assert reply["revisit_question_turn_id"] is not None
        draft=ex.get_or_init_draft(pg,cipher,clock,**who)
        assert draft["revisit_valid"]
        revised=ex.save_wish_draft(pg,cipher,clock,**who,expected_draft_version=draft["draft_version"],wish_text="我想学会古典吉他")
        assert not revised["analysis_valid"] and not revised["revisit_valid"]
        ex.confirm_seal_wish(pg,cipher,clock,**who,expected_draft_version=revised["draft_version"],confirmed_explicitly=True)
        clock.set(datetime(2027,12,24,0,0,tzinfo=BJ_TZ))
        run("hope_frozen_stale_revisit.cjs")


def test_frozen_lock_has_real_date_during_late_or_failed_art():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026,12,24,21,30,tzinfo=BJ_TZ))
        state=run.app.state
        pg,cfg,gw=state.hope_pg,state.hope_cfg,state.hope_pay_gw
        cipher=cfg.build_cipher()
        with pg.transaction("api") as conn:
            user=resolve_or_create_user(conn,cfg,openid="folio-lock-loading",now=clock.now_utc())
        _buy_paid(pg,gw,cfg,clock,user,intent="folio_lock_loading")
        seat=ex.list_my_wishes(pg,clock,user_id=user["id"])["items"][0]["my_seat_id"]
        who={"user_id":user["id"],"seat_id":seat}
        ai=AIGuideService(pg,cipher,cfg,clock,provider=MockAIGuideProvider())
        ai.submit_turn(**who,request_id="own",user_input="希望家人健康",finish_now=True)
        draft=ex.get_or_init_draft(pg,cipher,clock,**who)
        ex.confirm_seal_wish(pg,cipher,clock,**who,expected_draft_version=draft["draft_version"],confirmed_explicitly=True)
        run("hope_frozen_lock_loading.cjs")


def test_frozen_recovery_art_cannot_delay_existing_account_entry():
    with local_browser_server() as (_, run):
        run("hope_frozen_recovery_loading.cjs")
