"""HOPE guide • synthetic conversations on real isolated PostgreSQL, no network."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

import pytest
from fastapi import HTTPException

from app.hope.ai_guide import (
    AIGuideService, AIProviderResult, DeepSeekAIGuideProvider, MAX_GUIDE_ATTEMPTS, MockAIGuideProvider,
)
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from app.hope.experiences import (
    confirm_seal_wish, get_or_init_draft, list_my_wishes, open_my_wish, restart_wish_topic, save_wish_draft,
)
from test_hope_m4_ai_sms_ops import _buy_paid, _setup


@pytest.fixture
def writer():
    with _setup(datetime(2026, 12, 24, 21, tzinfo=BJ_TZ)) as (pg, pay, cfg, cipher, clock):
        with pg.transaction() as conn:
            user = resolve_or_create_user(conn, cfg, openid="guided_wish", now=clock.now_utc())
        _buy_paid(pg, pay, cfg, clock, user, intent="guided_wish")
        seat = list_my_wishes(pg, clock, user_id=user["id"])["items"][0]["my_seat_id"]
        yield pg, cipher, cfg, clock, dict(seat_id=seat, user_id=user["id"])


def test_correct_the_first_suggestion_then_seal_only_the_revised_text(writer):
    pg, cipher, cfg, clock, who = writer
    svc = AIGuideService(pg, cipher, cfg, clock)
    first = svc.submit_turn(**who, request_id="start", user_input="我想换工作，就这么写")
    assert first["type"] == "draft"
    # A draft marked finished can still be revised until the user seals it.
    with pg.transaction() as conn:
        conn.execute("UPDATE wish_drafts SET ai_finished = true WHERE seat_id = %s", (who["seat_id"],))
    question = svc.submit_turn(**who, request_id="reject", user_input="不对", observed_step=first["guide_step"])
    assert question["type"] == "ask" and question["options"] == []
    assert question["current_wish"] == first["candidate_wish"]
    with pytest.raises(HTTPException) as old_tab:
        svc.submit_turn(**who, request_id="stale", user_input="过期意见", observed_step=first["guide_step"])
    assert old_tab.value.status_code == 409
    final = svc.submit_turn(**who, request_id="clarify", user_input="我希望答应妈妈的事都能做到",
                            observed_step=question["guide_step"])
    assert final["type"] == "draft" and final["draft_version"] > first["draft_version"]
    assert svc.submit_turn(**who, request_id="clarify", user_input="我希望答应妈妈的事都能做到",
                           observed_step=question["guide_step"])["idempotent"]
    with pytest.raises(HTTPException) as unconfirmed:
        confirm_seal_wish(pg, cipher, clock, **who, expected_draft_version=final["draft_version"], confirmed_explicitly=False)
    assert unconfirmed.value.status_code == 400
    with pytest.raises(HTTPException) as stale:
        confirm_seal_wish(pg, cipher, clock, **who, expected_draft_version=first["draft_version"], confirmed_explicitly=True)
    assert stale.value.status_code == 409
    wording = "答应妈妈的事，我要说到做到。"
    updated = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=final["draft_version"], wish_text=wording)
    sw = confirm_seal_wish(pg, cipher, clock, **who, expected_draft_version=updated["draft_version"],
                           confirmed_explicitly=True)
    assert "my_phrases" not in get_or_init_draft(pg, cipher, clock, **who)
    with pytest.raises(HTTPException):
        restart_wish_topic(pg, clock, **who, expected_draft_version=final["draft_version"],
                           expected_step=final["guide_step"], confirmed_explicitly=True)
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    opened = open_my_wish(pg, cipher, clock, user_id=who["user_id"], sealed_wish_id=sw["sealed_wish_id"],
                          revisit_action="SKIP")
    assert opened["final_wish"] == wording and opened["revisit_old_answer"] != "不对"
    assert {"original_input", "qa_history"}.isdisjoint(opened)
    with pg.transaction() as conn:
        assert conn.execute(
            "SELECT 1 FROM ai_turns WHERE seat_id=%s AND (content_encrypted<>'' OR metadata_encrypted<>'' OR options_encrypted<>'')",
            (who["seat_id"],),
        ).fetchone() is None


def test_restart_discards_only_this_topic_without_resetting_budgets(writer):
    pg, cipher, cfg, clock, who = writer
    svc = AIGuideService(pg, cipher, cfg, clock)
    svc.submit_turn(**who, request_id="start", user_input="换工作")
    svc.submit_turn(**who, request_id="answer", user_input="想有周末", finish_now=True)
    svc.switch_tone_once(**who, request_id="tone", target_tone="firm")
    before = get_or_init_draft(pg, cipher, clock, **who)
    args = dict(**who, expected_draft_version=before["draft_version"], expected_step=before["guide_step"],
                confirmed_explicitly=True)
    for overrides, status in [({"confirmed_explicitly": False}, 400), ({"expected_step": 0}, 409),
                              ({"user_id": who["user_id"] + 1}, 403)]:
        with pytest.raises(HTTPException) as exc:
            restart_wish_topic(pg, clock, **(args | overrides))
        assert exc.value.status_code == status
    restart_wish_topic(pg, clock, **args)
    with pytest.raises(HTTPException):
        restart_wish_topic(pg, clock, **args)
    after = get_or_init_draft(pg, cipher, clock, **who)
    assert after["write_deadline_at"] == before["write_deadline_at"] and after["tone_switch_used"]
    assert after["my_phrases"] == [] and after["guide_step"] == 0 and after["pending_question"] is None
    assert after["current_wish"] == after["original_input"] == after["ai_analysis"] == ""
    with pg.transaction() as conn:
        budget = conn.execute("SELECT guide_attempts,tone_attempts FROM ai_seat_budgets WHERE seat_id=%s",
                              (who["seat_id"],)).fetchone()
    assert budget == {"guide_attempts": 2, "tone_attempts": 1}

    result = svc.submit_turn(**who, request_id="new", user_input="愿外婆平安，就这么写")
    sw = confirm_seal_wish(pg, cipher, clock, **who, expected_draft_version=result["draft_version"], confirmed_explicitly=True)
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    opened = open_my_wish(pg, cipher, clock, user_id=who["user_id"], sealed_wish_id=sw["sealed_wish_id"])
    assert opened["stage"] == "OPENED" and opened["revisit_status"] == "NO_QUESTION"
    assert opened["final_wish"] == "愿外婆平安" and "工作" not in str(opened)


def test_revision_feedback_is_never_a_revisit_answer_and_empty_options_are_valid(writer):
    pg, cipher, cfg, clock, who = writer

    class IncorrectCitation:
        def next_step(self, *, turns, **kwargs):
            if len(turns) == 1:
                out = {"type": "draft", "candidate_wish": "希望平安", "cited_turn_ids": []}
            elif turns[-1]["content"] == "改得自然点":
                out = {"type": "draft", "candidate_wish": "虚构", "cited_turn_ids": [turns[-1]["id"]]}
            else:
                out = {"type": "ask", "question": "你最想保留什么？"}
            return AIProviderResult(out, "mock", "fixture", 10, 5, 1)

    svc = AIGuideService(pg, cipher, cfg, clock, provider=IncorrectCitation())
    first = svc.submit_turn(**who, request_id="first", user_input="平安")
    fail = svc.submit_turn(**who, request_id="edit", user_input="改得自然点")
    assert fail["error_code"] == "MODEL_BAD_OUTPUT" and fail["current_wish"] == first["candidate_wish"]
    next_q = svc.submit_turn(**who, request_id="new", user_input="想继续聊")
    assert next_q["options"] == []
    repeated = svc.submit_turn(**who, request_id="repeat", user_input="没想好")
    assert repeated["error_code"] == "MODEL_UNHELPFUL_ASK"
    assert repeated["followup_count"] == 1 and repeated["current_wish"] == "希望平安"


@pytest.mark.parametrize("question_only", [False, True])
def test_budget_never_picks_or_seals_a_wish(writer, question_only):
    pg, cipher, cfg, clock, who = writer
    provider = MockAIGuideProvider(fail_mode="always_ask")
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    for i in range(MAX_GUIDE_ATTEMPTS):
        r = svc.submit_turn(**who, request_id=f"q{i}", user_input=f"我的想法 {i}", question_only=question_only)
        assert r["type"] == "ask"
    assert not r["guide_available"]
    for i in (1, 2):
        r = svc.submit_turn(**who, request_id=f"more{i}", user_input="我还在想", question_only=question_only)
        assert r["error_code"] == "AI_SEAT_BUDGET" and "candidate_wish" not in r
    assert provider.call_count == MAX_GUIDE_ATTEMPTS
    d = get_or_init_draft(pg, cipher, clock, **who)
    assert not d["guide_available"] and d["status"] == "EDITING" and len(d["my_phrases"]) == MAX_GUIDE_ATTEMPTS
    save_wish_draft(pg, cipher, clock, **who, expected_draft_version=d["draft_version"], wish_text="这句由我来写")
    assert get_or_init_draft(pg, cipher, clock, **who)["current_wish"] == "这句由我来写"
    clock.advance(days=30)
    assert "my_phrases" not in get_or_init_draft(pg, cipher, clock, **who)
    with pytest.raises(HTTPException) as expired:
        restart_wish_topic(pg, clock, **who, expected_draft_version=d["draft_version"] + 1,
                           expected_step=d["guide_step"], confirmed_explicitly=True)
    assert expired.value.status_code == 403


def test_late_model_cannot_restore_an_abandoned_topic(writer):
    pg, cipher, cfg, clock, who = writer
    entered, resume = Event(), Event()

    class Paused(MockAIGuideProvider):
        def next_step(self, **kwargs):
            entered.set()
            assert resume.wait(10)
            return super().next_step(**kwargs)

    svc = AIGuideService(pg, cipher, cfg, clock, provider=Paused())
    with ThreadPoolExecutor(max_workers=1) as pool:
        response = pool.submit(svc.submit_turn, **who, request_id="old", user_input="希望换工作")
        try:
            assert entered.wait(10)
            d = get_or_init_draft(pg, cipher, clock, **who)
            restart_wish_topic(pg, clock, **who, expected_draft_version=d["draft_version"],
                               expected_step=d["guide_step"], confirmed_explicitly=True)
        finally:
            resume.set()
        with pytest.raises(HTTPException) as late:
            response.result(timeout=10)
        assert late.value.status_code == 409
    assert get_or_init_draft(pg, cipher, clock, **who)["my_phrases"] == []


def test_deepseek_soft_guidance_and_explicit_request_use_distinct_instructions(monkeypatch):
    provider = DeepSeekAIGuideProvider(None)
    calls = []

    def capture(messages, *, schema):
        calls.append(messages)
        return AIProviderResult(
            payload={"type": "draft", "candidate_wish": "我们一家人一起吃饭", "analysis": None,
                     "revisit": "R1", "direct_answer": True},
            provider="mock", model_name="mock-deepseek", prompt_tokens=1, completion_tokens=1, latency_ms=1,
        )

    monkeypatch.setattr(provider, "_call_chat", capture)
    history = [
        {"id": 1, "step_no": 1, "role": "USER_INITIAL", "content": "平安"},
        {"id": 2, "step_no": 2, "role": "AI_DRAFT", "content": "愿平安"},
        {"id": 3, "step_no": 3, "role": "USER_ANSWER", "content": "别写成诗"},
        {"id": 4, "step_no": 4, "role": "AI_ASK", "content": "你希望什么一直不变？"},
        {"id": 5, "step_no": 5, "role": "USER_ANSWER", "content": "我们一家人一起吃饭"},
    ]
    for finish in (False, True):
        reply = provider.next_step(turns=history, slots={}, followup_count=5, force_draft=finish)
        assert reply.payload["cited_turn_ids"] == [5] and reply.payload["revisit_question_turn_id"] == 5
    normal, requested = calls
    for messages in calls:
        assert "turn_id" not in str(messages)
        assert messages[-1]["content"] == "【回答 R1】我们一家人一起吃饭"
        assert all("【回答 " not in item["content"] for item in messages[:-1])
    assert "本次可选回答标签：R1。" in requested[0]["content"]
    assert "本次可选回答标签：R1。" in normal[0]["content"]
    assert "不按轮数" in normal[0]["content"] and "只返回 draft" not in normal[0]["content"]
    assert "只返回 draft" in requested[0]["content"]


def test_real_fifth_answer_survives_reentry_and_reopens_without_its_old_answer(writer):
    pg, cipher, cfg, clock, who = writer
    svc = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider(fail_mode="always_ask"))
    for i in range(5):
        question = svc.submit_turn(**who, request_id=f"q{i}", user_input=f"想法 {i}")
    d = get_or_init_draft(pg, cipher, clock, **who)
    assert d["pending_question"]["question"] == question["question"]
    latest = "我想兑现答应妈妈的事"
    trial = AIGuideService(pg, cipher, cfg, clock).submit_turn(
        **who, request_id="review", observed_draft_version=d["draft_version"], observed_step=d["guide_step"],
        user_input=latest, finish_now=True,
    )
    assert trial["candidate_wish"] == latest
    sealed = confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                               expected_draft_version=trial["draft_version"])
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    args = dict(user_id=who["user_id"], sealed_wish_id=sealed["sealed_wish_id"])
    preview = open_my_wish(pg, cipher, clock, **args)
    assert preview["revisit_question"] == question["question"] and latest not in str(preview)
    opened = open_my_wish(pg, cipher, clock, **args, revisit_action="ANSWER", revisit_new_answer="我做到了")
    assert opened["revisit_old_answer"] == opened["final_wish"] == latest


def test_daily_gate_stops_new_external_calls_without_growing_unanswered_history(writer):
    from dataclasses import replace

    pg, cipher, cfg, clock, who = writer
    provider = MockAIGuideProvider()
    svc = AIGuideService(pg, cipher, replace(cfg, ai_day_attempt_budget=1), clock, provider=provider)
    svc.submit_turn(**who, request_id="one", user_input="想多点自己的时间")
    for key in ("two", "three"):
        response = svc.submit_turn(**who, request_id=key, user_input="我还想想")
        assert response["error_code"] == "AI_DAILY_BUDGET"
    assert provider.call_count == 1
    result = get_or_init_draft(pg, cipher, clock, **who)
    assert result["my_phrases"] == ["想多点自己的时间"] and result["status"] == "EDITING"


def test_manual_topic_change_does_not_revisit_abandoned_answer(writer):
    pg, cipher, cfg, clock, who = writer
    svc = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider(fail_mode="always_ask"))
    svc.submit_turn(**who, request_id="first-manual-topic", user_input="想换工作")
    candidate = AIGuideService(pg, cipher, cfg, clock).submit_turn(
        **who, request_id="try-work", user_input="想要腾出自己的周末", finish_now=True,
    )
    assert candidate["type"] == "draft" and candidate["revisit_question_turn_id"]
    new_wish = "我想陪外婆学剪纸"
    previous_version = candidate["draft_version"]
    version = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=previous_version,
                                  wish_text=new_wish)["draft_version"]
    with pytest.raises(HTTPException) as stale:
        confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                          expected_draft_version=previous_version)
    assert stale.value.status_code == 409
    sealed = confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                               expected_draft_version=version)
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    opened = open_my_wish(pg, cipher, clock, user_id=who["user_id"], sealed_wish_id=sealed["sealed_wish_id"])
    assert opened["final_wish"] == new_wish
    assert opened["stage"] == "OPENED" and opened["revisit_status"] == "NO_QUESTION"
    assert "ai_analysis" not in opened

@pytest.mark.parametrize("has_prior_draft,try_old_again", [(True, False), (True, True), (False, False)])
def test_resumed_hand_edit_keeps_current_context_and_replay_uses_only_new_answer(writer, has_prior_draft, try_old_again):
    from app.hope.ai_guide import AIProviderResult, _guide_answer_ids, answered_pairs

    pg, cipher, cfg, clock, who = writer
    initial = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider(fail_mode="always_ask"))
    initial.submit_turn(**who, request_id="ask-work", user_input="想换工作")
    old_answer = None
    if has_prior_draft:
        earlier = AIGuideService(pg, cipher, cfg, clock).submit_turn(
            **who, request_id="trial-work", user_input="想留出周末", finish_now=True,
        )
        old_answer = earlier["revisit_question_turn_id"]
        assert old_answer is not None
        initial.submit_turn(**who, request_id="stale-ask", user_input="多说一点")

    manual = "我想陪外婆学剪纸"
    d = get_or_init_draft(pg, cipher, clock, **who)
    saved = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=d["draft_version"], wish_text=manual)

    class FeedbackProvider:
        def next_step(self, *, turns, slots, followup_count, force_draft):
            assert turns[0]["role"] == "EDIT_CONTEXT" and turns[0]["content"] == manual
            assert turns[-1]["role"] == "USER_FEEDBACK" and not _guide_answer_ids(turns)
            assert not any(answer == "措辞自然点" for _, _, answer in answered_pairs(turns))
            return AIProviderResult({"type":"ask","question":"想和外婆试剪什么？","options":[]},
                                    "mock", "new-topic", 1, 1, 1)

    AIGuideService(pg, cipher, cfg, clock, provider=FeedbackProvider()).submit_turn(
        **who, request_id="editor-feedback", user_input="措辞自然点", editor_feedback=True,
        editor_text=manual, observed_draft_version=saved["draft_version"],
    )
    resumed = get_or_init_draft(pg, cipher, clock, **who)
    assert resumed["current_wish"] == manual
    assert resumed["pending_question"]["question"] == "想和外婆试剪什么？"
    assert any(t["role"] == "USER_FEEDBACK" for t in resumed["recent_guide_history"])

    class FreshAnswerProvider:
        def next_step(self, *, turns, slots, followup_count, force_draft):
            assert turns[0]["role"] == "EDIT_CONTEXT" and turns[0]["content"] == manual
            answer_id, = _guide_answer_ids(turns)
            assert answer_id != old_answer and turns[-1]["content"] == "试试纸窗花"
            return AIProviderResult({"type":"draft","candidate_wish":"陪外婆剪一张纸窗花",
                                    "cited_turn_ids":[answer_id],"revisit_question_turn_id":answer_id},
                                    "mock", "fresh-answer", 1, 1, 1)

    trial = AIGuideService(pg, cipher, cfg, clock, provider=FreshAnswerProvider()).submit_turn(
        **who, request_id="fresh-answer", user_input="试试纸窗花", observed_step=resumed["guide_step"],
        observed_draft_version=resumed["draft_version"], finish_now=True,
    )
    assert trial["revisit_question_turn_id"]
    if try_old_again:
        class TriesOldQuestion:
            def next_step(self, *, turns, slots, followup_count, force_draft):
                assert old_answer not in _guide_answer_ids(turns)
                return AIProviderResult({"type":"draft","candidate_wish":"跟外婆剪窗花",
                                        "cited_turn_ids":[],"revisit_question_turn_id":old_answer},
                                        "mock", "obsolete-question", 1, 1, 1)
        refused = AIGuideService(pg, cipher, cfg, clock, provider=TriesOldQuestion()).submit_turn(
            **who, request_id="old-again", user_input="改几个字", editor_feedback=True,
        )
        assert refused["type"] == "fallback_handwritten" and refused["error_code"] == "MODEL_BAD_OUTPUT"
    sealed = confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                               expected_draft_version=trial["draft_version"])
    clock.set(datetime(2027, 12, 24, tzinfo=BJ_TZ))
    args = dict(user_id=who["user_id"], sealed_wish_id=sealed["sealed_wish_id"])
    first = open_my_wish(pg, cipher, clock, **args)
    assert first["stage"] == "REVISIT_QUESTION" and first["revisit_question"] == "想和外婆试剪什么？"
    assert "试试纸窗花" not in str(first)
    opened = open_my_wish(pg, cipher, clock, **args, revisit_action="SKIP")
    assert opened["revisit_old_answer"] == "试试纸窗花"

def test_new_draft_cannot_revive_a_superseded_but_still_visible_question(writer):
    from app.hope.ai_guide import AIProviderResult, _guide_answer_ids
    pg, cipher, cfg, clock, who = writer
    ask = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider(fail_mode="always_ask"))
    ask.submit_turn(**who, request_id="start-replay", user_input="平安")
    ask.submit_turn(**who, request_id="answer-1", user_input="想和家人常见面")

    class DraftProvider:
        def __init__(self, index):
            self.index = index

        def next_step(self, *, turns, slots, followup_count, force_draft):
            ids = _guide_answer_ids(turns)
            assert len(ids) == 2
            return AIProviderResult({"type":"draft","candidate_wish":f"愿望试写 {self.index}",
                                    "cited_turn_ids":[],"revisit_question_turn_id":ids[self.index]},
                                    "mock", "replay-consistency", 1, 1, 1)

    latest = AIGuideService(pg, cipher, cfg, clock, provider=DraftProvider(1)).submit_turn(
        **who, request_id="answer-2", user_input="周末一起吃一顿饭", finish_now=True,
    )
    assert latest["revisit_question_turn_id"] is not None
    old = AIGuideService(pg, cipher, cfg, clock, provider=DraftProvider(0)).submit_turn(
        **who, request_id="correct", user_input="说得更自然", editor_feedback=True,
    )
    assert old["type"] == "draft" and old["revisit_question_turn_id"] is None

def test_default_mock_understands_editor_feedback_without_citing_it(writer):
    pg, cipher, cfg, clock, who = writer
    service = AIGuideService(pg, cipher, cfg, clock)
    trial = service.submit_turn(**who, request_id="emit-first-trial", user_input="想换工作，就这么写")
    assert trial["type"] == "draft"
    corrected = service.submit_turn(**who, request_id="reject-mock-draft", user_input="不对", editor_feedback=True,
                                    observed_draft_version=trial["draft_version"], observed_step=trial["guide_step"])
    assert corrected["type"] == "ask" and corrected["options"] == []
    updated = service.submit_turn(**who, request_id="genuine-reply", user_input="答应妈妈的事都能做到",
                                  observed_draft_version=corrected["draft_version"], observed_step=corrected["guide_step"])
    assert updated["type"] == "draft" and updated["candidate_wish"] == "答应妈妈的事都能做到"
    assert updated["revisit_question_turn_id"] is not None


def test_deepseek_only_maps_current_answer_labels_and_preserves_options(monkeypatch):
    from app.hope.ai_guide import AIProviderError, validate_guide_payload

    provider = DeepSeekAIGuideProvider(None)
    turns = [{"id": 8001 + i, "step_no": i, "role": role, "content": text}
             for i, (role, text) in enumerate([
                 ("USER_INITIAL", "想旅行"), ("AI_ASK", "去哪？"), ("USER_ANSWER", "海边"),
                 ("AI_ASK", "什么时候？"), ("USER_ANSWER", "春天"), ("USER_FEEDBACK", "写得短些")])]
    def run(payload):
        def capture(messages, *, schema):
            assert "本次可选回答标签：R1、R2。" in messages[0]["content"]
            assert all(str(turn["id"]) not in str(messages) for turn in turns)
            assert messages[3]["content"] == "【回答 R1】海边"
            assert messages[5]["content"] == "【回答 R2】春天"
            assert "纠正" in messages[6]["content"]
            return AIProviderResult(payload, "mock", "mock", 1, 1, 1)
        monkeypatch.setattr(provider, "_call_chat", capture)
        result = provider.next_step(turns=turns, slots={}, followup_count=2, force_draft=False)
        return validate_guide_payload(result.payload, {8003, 8005})
    ask = {"type":"ask", "question":"想和谁去？", "options":["自己", "家人"]}
    assert run(ask) == ask
    draft = {"type":"draft", "candidate_wish":"春天去海边", "revisit":"R2","direct_answer":True}
    mapped = run(draft)
    assert mapped["cited_turn_ids"] == [8005] and mapped["revisit_question_turn_id"] == 8005
    for invalid in ["R3", 8005, "8005", ["R1", "R2"]]:
        with pytest.raises(AIProviderError):
            run({**draft, "revisit": invalid})


@pytest.mark.parametrize("mode", ["bad_json", "timeout", "always_ask", ""])
def test_fiftieth_attempt_unlocks_only_manual_completion(writer, mode):
    pg, cipher, cfg, clock, who = writer
    provider = MockAIGuideProvider(fail_mode="bad_json")
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    assert MAX_GUIDE_ATTEMPTS == 50
    for i in range(49):
        result = svc.submit_turn(**who, request_id=f"failure-{i}", user_input=f"第{i+1}句")
        assert not result["guide_exhausted"] and not result["can_handwrite"]
    with pytest.raises(HTTPException, match="梳理"):
        confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                          expected_draft_version=result["draft_version"])
    provider.fail_mode = mode
    last = svc.submit_turn(**who, request_id="last", user_input="早起看日出", finish_now=not mode)
    assert last["guide_exhausted"] and not last["guide_available"]
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["guide_exhausted"] and not draft["pending_question"]
    assert draft["my_phrases"][-1] == "早起看日出"
    assert draft["guide_received"] == (mode in ("", "always_ask"))
    assert draft["current_wish"] == ("第1句" if mode else last["candidate_wish"])
    assert provider.call_count == 50
    more = svc.submit_turn(**who, request_id="over-limit", user_input="这条不会发给模型")
    assert more["guide_exhausted"] and not more["guide_available"]
    assert provider.call_count == 50
    with pytest.raises(HTTPException, match="保留原稿"):
        restart_wish_topic(pg, clock, **who, expected_draft_version=draft["draft_version"],
                           expected_step=draft["guide_step"], confirmed_explicitly=True)
    saved = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=draft["draft_version"],
                            wish_text="我想看一场日出")
    with pytest.raises(HTTPException):
        confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=False,
                          expected_draft_version=saved["draft_version"])
    confirm_seal_wish(pg, cipher, clock, **who, confirmed_explicitly=True,
                      expected_draft_version=saved["draft_version"])
    assert get_or_init_draft(pg, cipher, clock, **who)["status"] == "SEALED"
    assert provider.call_count == 50
    with pg.transaction() as conn:
        label = conn.execute("SELECT ai_assisted_label FROM sealed_wishes WHERE seat_id=%s",
                             (who["seat_id"],)).fetchone()["ai_assisted_label"]
        assert label == draft["guide_received"]


def test_flash_max_fifty_valid_turns_and_separate_tone(writer, monkeypatch):
    """Exercise the real serializer, response validation, budgets and recovery offline."""
    import json
    from dataclasses import replace
    import httpx
    from app.hope.config import DEEPSEEK_BASE, DEEPSEEK_MODEL

    pg, cipher, cfg, clock, who = writer
    config = replace(cfg, base=replace(cfg.base, mock_mode=False), deepseek_base_url=DEEPSEEK_BASE,
                     deepseek_model=DEEPSEEK_MODEL, deepseek_api_key="offline-fixture")
    sent = []

    def respond(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "deepseek-flash" and body["reasoning_effort"] == "max"
        assert body["thinking"] == {"type":"enabled"} and body["max_tokens"] == 8192
        assert body["response_format"] == {"type":"json_object"}
        sent.append(body)
        messages = body["messages"]
        assert len(messages) == 2 and "13712345678" not in str(body)
        if len(sent) <= 50:
            doc = json.loads(messages[1]["content"])
            assert len(doc["history"]) <= 7 and doc["current"]["role"] == "user"
            assert f"第{len(sent)}条" in doc["current"]["text"]
            result = {"type":"draft","candidate_wish":f"第{len(sent)}条愿望",
                      "question":None, "options":[], "analysis":None, "revisit":None,
                      "direct_answer":False, "same_meaning":False, "slots":None}
            if len(sent) == 1:
                result["opening_state"] = "clear"
        else:
            assert "第50条愿望" in messages[1]["content"]
            assert "第49条" not in str(messages)
            result = {"candidate_wish":"我想把这句话留给未来的自己。"}
        return httpx.Response(200, json={"model":body["model"],
            "usage":{"prompt_tokens":1500, "completion_tokens":3000},
            "choices":[{"finish_reason":"stop","message":{"content":json.dumps(result)}}]})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    for i in range(1,51):
        if i in (1,21,50):
            svc = AIGuideService(pg, cipher, config, clock)
        request = dict(**who, request_id=f"turn-{i}", user_input=f"第{i}条 13712345678")
        res = svc.submit_turn(**request)
        assert res["type"] == "draft" and res["guide_exhausted"] == (i == 50)
        assert svc.submit_turn(**request)["idempotent"] and len(sent) == i
    snapshot = get_or_init_draft(pg, cipher, clock, **who)
    assert snapshot["guide_exhausted"] and not snapshot["guide_available"]
    assert snapshot["current_wish"] == "第50条愿望"
    svc.submit_turn(**who, request_id="turn-51", user_input="不应发出")
    assert len(sent) == 50
    svc.switch_tone_once(**who, request_id="tone-01", target_tone="gentle",
                         observed_draft_version=snapshot["draft_version"])
    assert len(sent) == 51
    with pg.transaction() as conn:
        logs = conn.execute("SELECT provider,model_name,success FROM ai_usage_ledger WHERE seat_id=%s",
                            (who["seat_id"],)).fetchall()
        assert len(logs)==51 and all(r["provider"]=="deepseek" and r["model_name"]=="deepseek-flash"
                                     and r["success"] for r in logs)
        budget = conn.execute("SELECT guide_attempts,tone_attempts FROM ai_seat_budgets WHERE seat_id=%s",
                              (who["seat_id"],)).fetchone()
        assert budget == {"guide_attempts":50,"tone_attempts":1}


@pytest.mark.parametrize("failure", ["throttle", "long_pause", "unexpected_question"])
def test_guide_retry_waits_before_reserving_and_validates_again(writer, failure):
    from app.hope.ai_guide import AIProviderError

    pg, cipher, cfg, clock, who = writer
    calls = []

    class Recovering(MockAIGuideProvider):
        def next_step(self, **params):
            calls.append(params["force_draft"])
            if len(calls) == 1:
                if failure == "unexpected_question":
                    return AIProviderResult({"type": "ask", "question": "还想说什么？", "options": []},
                                            "mock", "fixture", 1, 1, 1)
                raise AIProviderError("MODEL_HTTP_429", "busy", retry_after=30 if failure == "long_pause" else 1)
            return super().next_step(**params)

    svc = AIGuideService(pg, cipher, cfg, clock, provider=Recovering())
    payload = dict(**who, request_id="recovery", user_input="希望能陪家人去海边", finish_now=True)
    result = svc.submit_turn(**payload)
    if failure == "long_pause":
        assert result["error_code"] == "MODEL_HTTP_429"
        assert calls == [True] and svc.pacer.claim() > 20
    else:
        assert result["type"] == "draft" and calls == [True, True]
        assert svc.submit_turn(**payload)["idempotent"] and len(calls) == 2
    with pg.transaction("api") as conn:
        rows = conn.execute("SELECT success FROM ai_usage_ledger WHERE seat_id=%s ORDER BY id",
                            (who["seat_id"],)).fetchall()
        budget = conn.execute("SELECT guide_attempts, lease_token FROM ai_seat_budgets WHERE seat_id=%s",
                              (who["seat_id"],)).fetchone()
    assert [r["success"] for r in rows] == ([False] if failure == "long_pause" else [False, True])
    assert budget["guide_attempts"] == len(calls) and not budget["lease_token"]


def test_provider_reuses_connections_without_forwarding_cookies(monkeypatch):
    from dataclasses import replace
    import httpx
    from app.hope.config import DEEPSEEK_BASE, DEEPSEEK_MODEL
    from tests.pg_test_helper import make_test_hope_settings

    cfg = make_test_hope_settings("postgresql://localhost/hope_test")
    provider = DeepSeekAIGuideProvider(replace(
        cfg, base=replace(cfg.base, mock_mode=False), deepseek_api_key="offline-fixture",
        deepseek_base_url=DEEPSEEK_BASE, deepseek_model=DEEPSEEK_MODEL))
    clients = []
    requests = []
    client_type = httpx.Client

    def respond(request):
        requests.append(request)
        return httpx.Response(200, headers={"Set-Cookie": "sample=fixture; Path=/"}, json={
            "model": DEEPSEEK_MODEL, "usage": {"prompt_tokens": 5, "completion_tokens": 6},
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})

    def build(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        client = client_type(transport=httpx.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "Client", build)
    provider._call_chat([])
    provider._call_chat([])
    assert len(clients) == 1 and not clients[0].is_closed
    assert len(requests) == 2 and all("cookie" not in req.headers for req in requests)
    provider.close()
    assert clients[0].is_closed


def test_previous_question_restores_answer_and_keeps_usage(writer):
    from app.hope.experiences import previous_question

    pg, cipher, cfg, clock, who = writer
    svc = AIGuideService(pg, cipher, cfg, clock, provider=MockAIGuideProvider())
    first = svc.submit_turn(**who, request_id="one", user_input="希望有更多时间陪家人")
    second = svc.submit_turn(**who, request_id="two", user_input="之前的回答")
    assert first["type"] == second["type"] == "ask"
    draft = get_or_init_draft(pg, cipher, clock, **who)
    observed = dict(expected_draft_version=draft["draft_version"], expected_step=draft["guide_step"],
                    revision=draft["unsent_revision"])
    with pytest.raises(HTTPException) as other:
        previous_question(pg, cipher, clock, **(who | {"user_id": who["user_id"] + 1}), **observed)
    assert other.value.status_code == 403
    with pytest.raises(HTTPException) as stale:
        previous_question(pg, cipher, clock, **who, **(observed | {"revision": observed["revision"] + 1}))
    assert stale.value.status_code == 409

    previous_question(pg, cipher, clock, **who, **observed)
    with pytest.raises(HTTPException) as replay:
        previous_question(pg, cipher, clock, **who, **observed)
    assert replay.value.status_code == 409
    restored = get_or_init_draft(pg, cipher, clock, **who)
    assert restored["pending_question"]["question"] == first["question"]
    assert restored["pending_question"]["options"] == first["options"]
    assert restored["unsent"]["text"] == "之前的回答"
    assert restored["followup_count"] == 1
    assert restored["write_deadline_at"] == draft["write_deadline_at"]
    with pg.transaction() as conn:
        assert conn.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id=%s",
                            (who["seat_id"],)).fetchone()["guide_attempts"] == 2
    result = svc.submit_turn(**who, request_id="new", user_input="每周日一起吃饭",
                             observed_step=restored["guide_step"], observed_draft_version=restored["draft_version"])
    assert result["followup_count"] == 2
    history = get_or_init_draft(pg, cipher, clock, **who)["recent_guide_history"]
    assert "之前的回答" not in [t["content"] for t in history]
    assert "每周日一起吃饭" in [t["content"] for t in history]


def test_question_only_never_uses_the_handwritten_wish_as_model_input(writer, monkeypatch):
    from app.hope.deepseek import build_request
    import json

    pg, cipher, cfg, clock, who = writer
    provider = DeepSeekAIGuideProvider(None)
    calls = []

    def capture(messages, *, schema):
        calls.append(build_request(messages, schema, 1024))
        assert schema["properties"]["type"]["enum"] == ["ask"]
        assert schema["properties"]["options"]["minItems"] == schema["properties"]["options"]["maxItems"] == 3
        return AIProviderResult({"type": "ask", "question": f"第{len(calls)}问，你最想改变什么？",
                                 "options": ["通勤", "加班", "周末"], "slots": None},
                                "mock", "question-test", 1, 1, 1)

    monkeypatch.setattr(provider, "_call_chat", capture)
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    first = svc.submit_turn(**who, request_id="opening", user_input="想换工作", question_only=True)
    manual = "这是我亲手写的正文，只有自己能看"
    saved = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=first["draft_version"],
                            mode="HANDWRITTEN", wish_text=manual)
    args = dict(**who, request_id="answer", user_input="每天通勤太久了", observed_step=first["guide_step"],
                observed_draft_version=saved["draft_version"], question_only=True)
    result = svc.submit_turn(**args)
    assert result["type"] == "ask" and result["current_wish"] == manual
    assert svc.submit_turn(**args)["idempotent"] and len(calls) == 2
    assert manual not in json.dumps(calls, ensure_ascii=False)
    record = json.loads(calls[-1]["messages"][-1]["content"])
    assert "每天通勤太久了" in record["current"]["text"]
    assert "想换工作" in record["history"][0]["text"]
    with pytest.raises(HTTPException) as mismatch:
        svc.submit_turn(**{**args, "question_only": False})
    assert mismatch.value.status_code == 409
    for key, value in [("editor_text", manual), ("finish_now", True), ("editor_feedback", True)]:
        with pytest.raises(HTTPException) as incompatible:
            svc.submit_turn(**who, request_id="invalid", question_only=True, user_input="我的回答", **{key: value})
        assert incompatible.value.status_code == 400
    assert len(calls) == 2


@pytest.mark.parametrize("options", [[], ["甲", "乙"], ["甲", "甲 ", "乙"], None])
def test_question_only_rejects_partial_choices_or_early_drafts(writer, options):
    pg, cipher, cfg, clock, who = writer

    class InvalidResponse(MockAIGuideProvider):
        def next_step(self, **kwargs):
            self.call_count += 1
            assert kwargs["question_only"]
            payload = ({"type": "ask", "question": "你最想改变什么？", "options": options}
                       if options is not None else
                       {"type": "draft", "candidate_wish": "不应出现的试写", "cited_turn_ids": []})
            return AIProviderResult(payload, "mock", "question-test", 1, 1, 1)

    provider = InvalidResponse()
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    result = svc.submit_turn(**who, request_id="wrong-format", user_input="我的原话", question_only=True)
    assert result["error_code"] == "MODEL_BAD_OUTPUT" and result["retryable"]
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["pending_question"] is None and not draft["guide_received"]
    assert draft["current_wish"] == "我的原话" and provider.call_count == 2
    assert not draft["ai_candidate"] and draft["status"] == "EDITING"
