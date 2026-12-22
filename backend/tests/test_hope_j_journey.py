"""Real local Chromium test of the production J studio, seal, pause, and opening."""
import os
from datetime import datetime

import pytest
import httpx

from app.hope.clock import BJ_TZ
from app.hope.config import AFTER_SALES_TERMS_VERSION
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="set HOPE_BROWSER_SMOKE=1 to run Chromium")


def _fixture(app, clock):
    settings = app.state.hope_cfg
    with httpx.Client(base_url=settings.public_base_url, follow_redirects=True, trust_env=False) as client:
        assert client.get("/h5?mock_openid=j-journey-owner").status_code == 200
        session = client.get("/api/hope/session").json()
        headers = {"X-Hope-CSRF": session["csrf"]}
        sale = client.post("/api/hope/orders", headers=headers, json={
            "quote_day": clock.now_bj().date().isoformat(), "seat_count": 2,
            "unlock_date": "2027-12-31", "checkout_intent": "ci_j_journey",
            "agreed_after_sales": True, "terms_version": AFTER_SALES_TERMS_VERSION,
        })
        assert sale.status_code == 200, sale.text
        trade = sale.json()["out_trade_no"]
        paid = client.post(f"/api/hope/mock/pay-success/{trade}", headers=headers, json={})
        assert paid.json()["pay_status"] == "PAID"


@pytest.mark.parametrize("width", [320, 375, 390, 430])
def test_j_journey_local(width):
    with local_browser_server() as (clock, run_case):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        _fixture(run_case.app, clock)
        run_case("hope_j_journey.cjs", HOPE_J_WIDTH=str(width), HOPE_J_PHASE="seal")
        clock.set(datetime(2027, 12, 31, tzinfo=BJ_TZ))
        run_case("hope_j_journey.cjs", HOPE_J_WIDTH=str(width), HOPE_J_PHASE="open")


def test_j_retry_returns_to_real_conversation():
    from app.hope.ai_guide import MockAIGuideProvider, AIProviderError
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        _fixture(run.app,clock)
        provider=MockAIGuideProvider()
        original=provider.next_step
        calls=[]
        def first_outage(**kw):
            calls.append(1)
            if len(calls)<=2:
                raise AIProviderError("MODEL_TIMEOUT","隔离模拟",retryable=True)
            return original(**kw)
        provider.next_step=first_outage
        run.app.state.hope_ai.provider=provider
        run("hope_j_journey.cjs", HOPE_J_PHASE="original-retry")
        assert len(calls)==3


def test_j_journey_paused():
    with local_browser_server() as (clock, run_case):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        _fixture(run_case.app, clock)
        run_case.app.state.hope_ai.provider.fail_mode = "timeout"
        run_case("hope_j_journey.cjs", HOPE_J_WIDTH="390", HOPE_J_PHASE="pause")

def test_j_named_ceremony_uses_real_seal_open_and_authorized_note():
    from app.hope import experiences as ex
    from app.hope.ai_guide import AIProviderResult
    from app.hope.auth import resolve_or_create_user

    class LocalCeremonyProvider:
        """Fixed text only from this loopback test's non-private visual fixture."""

        def next_step(self, *, turns, slots, followup_count, force_draft):
            answers = [t["id"] for t in turns if t["role"]=="USER_ANSWER"]
            if answers:
                payload = {"type":"draft", "analysis":"哪怕会紧张，你也想把这首歌唱到最后。",
                           "candidate_wish":"毕业前，我想在台上\n唱完自己写的那首歌。",
                           "cited_turn_ids":answers,"revisit_question_turn_id":answers[-1],"slots":slots}
            else:
                payload = {"type":"ask","question":"第一次上台，怎样就算成功？",
                           "options":["唱完整首歌","把歌词唱给朋友听"],"slots":slots}
            return AIProviderResult(payload,"mock","local-ceremony-fixture",1,1,1)

    with local_browser_server() as (clock, run):
        clock.set(datetime(2026,12,31,21,30,tzinfo=BJ_TZ))
        app=run.app;_fixture(app,clock);state=app.state
        pg=state.hope_pg;cfg=state.hope_cfg;c=cfg.build_cipher()
        state.hope_ai.provider=LocalCeremonyProvider()
        with pg.transaction("api") as con:
            buyer, companion=[resolve_or_create_user(con,cfg,openid=name,now=clock.now_utc())
                              for name in ("j-journey-owner","j-ceremony-note-author")]
        exp=ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"][0]["experience_id"]
        seat=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=exp)["seats"][0]["seat_id"]
        inv=ex.create_self_write_invite(pg,c,clock,buyer_user_id=buyer["id"],seat_id=seat,sender_display_name="小林",recipient_label="阿宁")
        ex.confirm_claim_invite(pg,c,clock,token=inv["token"],claimer_user_id=companion["id"],claimer_display_name="阿宁")
        ex.send_sealed_note(pg,c,clock,experience_id=exp,sender_user_id=companion["id"],recipient_user_id=buyer["id"],
                            sender_display_name="阿宁",body="万一忘词了，就看第一排。\n我会对口型。")
        run("hope_j_journey.cjs",HOPE_J_WIDTH="390",HOPE_J_PHASE="ceremony-seal")
        clock.set(datetime(2027,12,31,0,0,tzinfo=BJ_TZ))
        run("hope_j_journey.cjs",HOPE_J_WIDTH="390",HOPE_J_PHASE="ceremony-open")


@pytest.mark.parametrize("width", [320, 390])
def test_j_wish_conversation_states(width):
    from app.hope.ai_guide import AIProviderResult, _guide_answer_ids

    class LocalGuide:
        def rewrite_tone(self, *, wish_text, target_tone):
            assert target_tone == "firm"
            return AIProviderResult({"candidate_wish": "我一定要" + wish_text}, "mock", "j-tone-fixture", 1, 1, 1)

        def next_step(self, *, turns, slots, followup_count, force_draft):
            text = next(t["content"] for t in reversed(turns) if t["role"].startswith("USER_"))
            eligible = _guide_answer_ids(turns)
            if force_draft:
                answer_ref = eligible[-1] if eligible else None
                obj = {"type": "draft", "candidate_wish": text, "cited_turn_ids": [answer_ref] if answer_ref else [],
                       "revisit_question_turn_id": answer_ref, "analysis": ""}
            elif followup_count:
                obj = {"type": "ask", "question": "你最想兑现对妈妈的哪件事？", "options": []}
            else:
                obj = {"type": "ask", "question": "现在最想给什么留时间？", "options": ["陪家人", "留给自己"]}
            return AIProviderResult(obj, "mock", "j-state-fixture", 1, 1, 1)

    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        _fixture(run.app, clock)
        run.app.state.hope_ai.provider = LocalGuide()
        run("hope_j_journey.cjs", HOPE_J_WIDTH=str(width), HOPE_J_PHASE="guide-states")
