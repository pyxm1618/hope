"""Question-only dialogue under retries, concurrent edits and invalid provider responses."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException

from app.hope.ai_guide import AIGuideService, AIProviderError, MAX_HISTORY_TURNS, MockAIGuideProvider
from app.hope.experiences import get_or_init_draft, previous_question, save_unsent_input, save_wish_draft
from app.hope.router import UnsentInputReq
from test_hope_wish_guidance import writer  # noqa: F401


def test_question_only_failed_choice_keeps_question_handwriting_and_unsent_answer(writer):
    pg, cipher, cfg, clock, who = writer
    provider = MockAIGuideProvider()
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    first = svc.submit_turn(**who, request_id="open", user_input="想学绘画", question_only=True)
    answer = "还没想好是否发送这个回答"
    save_unsent_input(pg, cipher, clock, who["seat_id"], who["user_id"], UnsentInputReq(
        expected_draft_version=first["draft_version"], expected_step=first["guide_step"],
        revision=0, stage="questioning", text=answer,
    ))
    manual = "我自己写下的愿望"
    version = save_wish_draft(pg, cipher, clock, **who, expected_draft_version=first["draft_version"],
                              mode="HANDWRITTEN", wish_text=manual)["draft_version"]
    provider.fail_mode = "timeout"
    args = dict(**who, question_only=True, observed_step=first["guide_step"], observed_draft_version=version)
    failed = svc.submit_turn(**args, request_id="failed", user_input=first["options"][0])
    assert failed["retryable"] and failed["retry_new_request"]
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["pending_question"] == {"question": first["question"], "options": first["options"]}
    assert draft["guide_step"] == failed["guide_step"] == first["guide_step"]
    assert draft["unsent"]["text"] == answer and draft["current_wish"] == manual
    assert draft["my_phrases"] == ["想学绘画"]
    provider.fail_mode = ""
    with pytest.raises(HTTPException) as stale:
        svc.submit_turn(**args, request_id="failed", user_input=first["options"][0])
    assert stale.value.status_code == 409
    second = svc.submit_turn(**args, request_id="retry", user_input="想画水彩")
    assert second["type"] == "ask" and second["current_wish"] == manual
    assert svc.submit_turn(**args, request_id="retry", user_input="想画水彩")["idempotent"]
    assert provider.call_count == 4
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["my_phrases"] == ["想学绘画", "想画水彩"] and not draft["unsent"]
    previous_question(pg, cipher, clock, **who, expected_step=second["guide_step"],
                      expected_draft_version=version, revision=draft["unsent_revision"])
    restored = get_or_init_draft(pg, cipher, clock, **who)
    assert restored["unsent"]["text"] == "想画水彩" and restored["current_wish"] == manual
    with pg.transaction() as c:
        assert c.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id=%s",
                         (who["seat_id"],)).fetchone()["guide_attempts"] == 4


def test_question_only_rejects_old_questions_outside_provider_window(writer):
    pg, cipher, cfg, clock, who = writer

    class RepeatingProvider(MockAIGuideProvider):
        def next_step(self, **params):
            assert len(params["turns"]) <= MAX_HISTORY_TURNS
            result = super().next_step(**params)
            if not params["followup_count"]:
                self.first = result.payload["question"]
            if params["followup_count"] == 6:
                assert self.first not in str(params["turns"])
                result.payload["question"] = self.first
            return result

    provider = RepeatingProvider(fail_mode="always_ask")
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    for i in range(6):
        last = svc.submit_turn(**who, request_id=f"step-{i}", user_input=f"想法 {i}", question_only=True)
        assert last["type"] == "ask"
    duplicate = svc.submit_turn(**who, request_id="duplicate", user_input="再想想", question_only=True)
    assert duplicate["error_code"] == "MODEL_UNHELPFUL_ASK" and provider.call_count == 8
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["pending_question"]["question"] == last["question"]


@pytest.mark.parametrize("retry", [False, True])
def test_question_only_leaves_newer_unsent_answer_on_late_response(writer, retry):
    pg, cipher, cfg, clock, who = writer
    provider = MockAIGuideProvider()
    svc = AIGuideService(pg, cipher, cfg, clock, provider=provider)
    first = svc.submit_turn(**who, request_id="open", user_input="想学绘画", question_only=True)
    request = dict(**who, request_id="answer", user_input=first["options"][0], question_only=True,
                   observed_draft_version=first["draft_version"], observed_step=first["guide_step"])
    started, finish = Event(), Event()
    original = provider.next_step
    calls = []

    def delayed(**params):
        calls.append(1)
        started.set()
        assert finish.wait(5)
        if retry:
            raise AIProviderError("MODEL_TIMEOUT", "离线超时", retryable=True)
        return original(**params)

    provider.next_step = delayed
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(svc.submit_turn, **request)
        try:
            assert started.wait(5)
            with pytest.raises(HTTPException) as pending_duplicate:
                svc.submit_turn(**request)
            assert pending_duplicate.value.status_code == 409
            save_unsent_input(pg, cipher, clock, who["seat_id"], who["user_id"], UnsentInputReq(
                expected_draft_version=first["draft_version"], expected_step=first["guide_step"],
                revision=0, stage="questioning", text="另一个窗口刚写的回答",
            ))
        finally:
            finish.set()
        with pytest.raises(HTTPException) as stale:
            pending.result(timeout=5)
        assert stale.value.status_code == 409
    draft = get_or_init_draft(pg, cipher, clock, **who)
    assert draft["pending_question"]["question"] == first["question"]
    assert draft["unsent"]["text"] == "另一个窗口刚写的回答"
    assert draft["my_phrases"] == ["想学绘画"] and calls == [1]
    with pg.transaction() as c:
        assert c.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id=%s",
                         (who["seat_id"],)).fetchone()["guide_attempts"] == 2


def test_question_only_retries_malformed_wire_response_offline(writer, monkeypatch):
    import json
    from dataclasses import replace

    import httpx

    from app.hope.ai_guide import DeepSeekAIGuideProvider
    from app.hope.config import DEEPSEEK_BASE, DEEPSEEK_MODEL

    pg, cipher, cfg, clock, who = writer
    config = replace(cfg, base=replace(cfg.base, mock_mode=False), deepseek_base_url=DEEPSEEK_BASE,
                     deepseek_model=DEEPSEEK_MODEL, deepseek_api_key="offline-fixture")
    sent = []

    def reply(request):
        envelope = json.loads(request.content)
        sent.append(envelope)
        assert "candidate_wish" not in envelope["messages"][0]["content"]
        response = {"type": "ask", "question": "哪种颜色让你特别想画下来？",
                    "options": ["蓝色", "橙色", "墨绿"], "slots": None}
        if len(sent) == 1:
            response["candidate_wish"] = "不应出现"
        return httpx.Response(200, json={"model": DEEPSEEK_MODEL,
            "usage": {"prompt_tokens": 150, "completion_tokens": 70},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}]})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        provider = DeepSeekAIGuideProvider(config)
        monkeypatch.setattr(provider, "_connection_pool", lambda: client)
        svc = AIGuideService(pg, cipher, config, clock, provider=provider)
        result = svc.submit_turn(**who, request_id="wire", user_input="想学画画", question_only=True)
    assert len(sent) == 2 and sent[0] == sent[1]
    assert result["type"] == "ask" and result["options"] == ["蓝色", "橙色", "墨绿"]
    assert result["current_wish"] == "想学画画"
    with pg.transaction() as conn:
        usage = conn.execute("SELECT success,completion_tokens FROM ai_usage_ledger WHERE seat_id=%s ORDER BY id",
                             (who["seat_id"],)).fetchall()
        assert usage == [{"success": False, "completion_tokens": 70}, {"success": True, "completion_tokens": 70}]
