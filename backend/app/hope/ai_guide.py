from __future__ import annotations

import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from .clock import BJ_TZ, Clock, is_within_write_window
from .ai_dispatch import ModelPacer
from .ai_capacity import current_setting, lock_capacity
from .deepseek import ALLOWED_SLOT_KEYS, SYSTEM_PROMPT_GUIDE, SYSTEM_PROMPT_QUESTION, SYSTEM_PROMPT_TONE, guide_schema, build_request, validate_structure
from .config import DEEPSEEK_BASE, DEEPSEEK_MODEL, MAX_GUIDE_ATTEMPTS, MAX_TONE_ATTEMPTS, HopeSettings
from .crypto import FieldCipher
from .experiences import (
    _acquire_user_privacy_barrier, _draft_aad, _has_guidance, _require_seat_experience,
    _require_joint_wish_possible, _without_punctuation, answered_pairs, guide_turn_role,
)
from .pg import PgDatabase

# Spend caps, not a directive to finish the customer's wish.
MAX_COMPLETION_TOKENS = 8192
_ANSWER_LABEL = re.compile(r"(?<![A-Za-z0-9])R[1-9][0-9]*(?![A-Za-z0-9])")
MAX_HISTORY_TURNS = 8
MAX_HISTORY_TURN_CHARS = 600

# Conservative peak rates, without cache discounts. This ledger is an estimate.
INPUT_MICRO_YUAN_PER_TOKEN = 2
OUTPUT_MICRO_YUAN_PER_TOKEN = 8

_PII_SEP = r"[ \t\u00a0\u2009\u2010-\u2014-]{0,4}"
_PII_SHADOW = str.maketrans("０１２３４５６７８９＋（）　", "0123456789+() ")
_PII_PATTERN = re.compile(
    rf"(?P<email>[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{{2,}})"
    rf"|(?P<identity>(?<![0-9])[0-9]{{6}}{_PII_SEP}(?:18|19|20)[0-9]{{2}}{_PII_SEP}"
    rf"(?:0[1-9]|1[0-2]){_PII_SEP}(?:0[1-9]|[12][0-9]|3[01]){_PII_SEP}[0-9]{{3}}[0-9Xx](?![0-9Xx]))"
    rf"|(?P<phone>(?<![0-9])(?:(?:\(\+?86\)|\+?86){_PII_SEP})?"
    rf"1[3-9][0-9]{_PII_SEP}[0-9]{{4}}{_PII_SEP}[0-9]{{4}}(?![0-9]))"
)
_PII_LABELS = {"phone": "[手机号已脱敏]", "email": "[邮箱已脱敏]", "identity": "[身份号码已脱敏]"}


def strip_pii(text: str) -> str:
    # Detect representative formats on a same-length shadow. Preserve every
    # outside character exactly as typed; this is not general anonymization.
    out: list[str] = []
    at = 0
    for match in _PII_PATTERN.finditer(text.translate(_PII_SHADOW)):
        out.extend((text[at:match.start()], _PII_LABELS[str(match.lastgroup)]))
        at = match.end()
    return "".join((*out, text[at:]))


def sanitize_slots(raw: Any) -> dict[str, str | None]:
    """Fix I07: strict whitelist + PII redaction on slots before sending to external model."""
    out: dict[str, str | None] = {k: None for k in ALLOWED_SLOT_KEYS}
    if not isinstance(raw, dict):
        return out
    for k in ALLOWED_SLOT_KEYS:
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = strip_pii(v.strip())[:160]
    return out


def estimate_cost_micro_yuan(prompt_tokens: int, completion_tokens: int) -> int:
    return int(prompt_tokens) * INPUT_MICRO_YUAN_PER_TOKEN + int(completion_tokens) * OUTPUT_MICRO_YUAN_PER_TOKEN


@dataclass
class AIProviderResult:
    payload: dict[str, Any]
    provider: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


class AIProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = True,
        retry_after: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.latency_ms = latency_ms


class AIGuideProvider(Protocol):
    def next_step(
        self,
        *,
        turns: list[dict[str, Any]],
        slots: dict[str, Any],
        followup_count: int,
        force_draft: bool,
        question_only: bool = False,
    ) -> AIProviderResult: ...

    def rewrite_tone(
        self,
        *,
        wish_text: str,
        target_tone: str,
    ) -> AIProviderResult: ...


class MockAIGuideProvider:
    def __init__(self, *, fail_mode: str = "") -> None:
        self.fail_mode = fail_mode
        self.call_count = 0

    def next_step(
        self,
        *,
        turns: list[dict[str, Any]],
        slots: dict[str, Any],
        followup_count: int,
        force_draft: bool,
        question_only: bool = False,
    ) -> AIProviderResult:
        self.call_count += 1
        if self.fail_mode == "timeout":
            raise AIProviderError("MODEL_TIMEOUT", "模型响应超时", retryable=True)
        if self.fail_mode == "bad_json":
            raise AIProviderError("MODEL_BAD_OUTPUT", "模型输出格式无效", retryable=False, prompt_tokens=400, completion_tokens=50)

        user_texts = [t["content"] for t in turns if t["role"] in ("USER_INITIAL", "USER_ANSWER", "USER_FEEDBACK")]
        latest = user_texts[-1] if user_texts else ""
        initial = user_texts[0] if user_texts else ""
        answer_turn_ids = _guide_answer_ids(turns)

        if self.fail_mode == "always_ask" or (question_only and followup_count >= 2):
            return AIProviderResult(
                payload={
                    "type": "ask",
                    "question": f"关于想法 {followup_count + 1}，还有什么想补充的吗？",
                    "options": ["一件小事", "当时的感受", "想留住的变化"] if question_only else ["继续想想", "就先这样"],
                    "slots": slots,
                },
                provider="mock",
                model_name="mock-deepseek-flash",
                prompt_tokens=600,
                completion_tokens=120,
                latency_ms=15,
            )

        explicit_keep = any(kw in latest for kw in ("就这么写", "直接确认", "已经想清楚"))
        # The offline double echoes the latest correction. Never invent a goal from keywords.
        after_draft = any(t["role"] in ("AI_DRAFT", "AI_TONE_REWRITE") for t in turns)
        if not question_only and (force_draft or explicit_keep or after_draft or followup_count >= 2):
            candidate = re.sub(r"[，,。]?就这么写[。！!]*$", "", latest).strip() or latest
            if after_draft and latest in ("不对", "不是这个意思", "还差一点") and not force_draft:
                return AIProviderResult(
                    {"type": "ask", "question": "明年发生什么事，你才会觉得这次真的如愿了？", "options": []},
                    "mock", "mock-deepseek-flash", 500, 80, 10,
                )
            return AIProviderResult(
                payload={
                    "type": "draft",
                    "analysis": "先用你自己的话写下来，看看还想改哪里。",
                    "candidate_wish": candidate[:500],
                    "cited_turn_ids": answer_turn_ids[-2:],
                    "revisit_question_turn_id": answer_turn_ids[-1] if answer_turn_ids else None,
                    "slots": {"wanted": candidate[:160]},
                },
                provider="mock",
                model_name="mock-deepseek-flash",
                prompt_tokens=900,
                completion_tokens=200,
                latency_ms=18,
            )

        if followup_count == 0:
            if "不知道" in initial or "没想好" in initial:
                q = "今年有哪一件事，你不想明年再经历一次？"
                opts = ["总在加班", "睡得太晚", "很少回家"] if question_only else []
            elif "换工作" in initial:
                q = "假如现在的工作能保证周末休息，你还想换吗？"
                opts = ["能保住周末就不换了", "还是想换个更有成长的方向", "我想先搞清楚自己要什么"]
            else:
                q = "到了明年今天，发生什么具体的事会让你觉得这个愿望真的实现了？"
                opts = ["能自在安排时间", "能多陪家人", "能坚持做喜欢的事"] if question_only else []
            return AIProviderResult(
                payload={
                    "type": "ask",
                    "question": q,
                    "options": opts,
                    "slots": {"wanted": initial[:60], "success_signal": None, "must_preserve": None},
                },
                provider="mock",
                model_name="mock-deepseek-flash",
                prompt_tokens=650,
                completion_tokens=140,
                latency_ms=14,
            )

        return AIProviderResult(
            payload={
                "type": "ask",
                "question": "为了实现这个愿望，有没有哪样东西是你绝对不愿意牺牲的？",
                "options": ["健康和作息", "陪家人朋友的时间", "内心的踏实感"],
                "slots": {"wanted": slots.get("wanted") or initial[:60], "success_signal": latest[:60], "must_preserve": None},
            },
            provider="mock",
            model_name="mock-deepseek-flash",
            prompt_tokens=800,
            completion_tokens=150,
            latency_ms=16,
        )

    def rewrite_tone(self, *, wish_text: str, target_tone: str) -> AIProviderResult:
        if self.fail_mode == "timeout":
            raise AIProviderError("MODEL_TIMEOUT", "模型响应超时", retryable=True)
        prefixes = {
            "gentle": "愿明年温柔而坚定地：",
            "firm": "明年一定做到：",
            "concise": "",
        }
        prefix = prefixes.get(target_tone, "")
        rewritten = f"{prefix}{wish_text.strip()}"
        return AIProviderResult(
            payload={"candidate_wish": rewritten[:200]},
            provider="mock",
            model_name="mock-deepseek-flash",
            prompt_tokens=300,
            completion_tokens=80,
            latency_ms=10,
        )


def _omit_model_cookies(request: httpx.Request) -> None:
    request.headers.pop("cookie", None)


class DeepSeekAIGuideProvider:
    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg
        self._client: httpx.Client | None = None
        self._client_lock = threading.Lock()

    def _connection_pool(self) -> httpx.Client:
        # Share only the transport between calls. Authentication and dialogue
        # are supplied per request, and no response cookie may reach another turn.
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(
                    timeout=self.cfg.deepseek_timeout_seconds, follow_redirects=False, trust_env=False,
                    limits=httpx.Limits(max_connections=self.cfg.ai_max_concurrency,
                                        max_keepalive_connections=self.cfg.ai_max_concurrency),
                    event_hooks={"request": [_omit_model_cookies]},
                )
            return self._client

    def close(self) -> None:
        with self._client_lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def _call_chat(self, messages: list[dict[str, str]], *, schema: dict | None = None) -> AIProviderResult:
        if self.cfg.mock_mode or self.cfg.deepseek_base_url != DEEPSEEK_BASE or self.cfg.deepseek_model != DEEPSEEK_MODEL:
            raise AIProviderError("MODEL_DESTINATION_BLOCKED", "AI 服务连接配置待核实", retryable=False)
        if not self.cfg.deepseek_api_key:
            raise AIProviderError("DEEPSEEK_NOT_CONFIGURED", "未配置 DEEPSEEK_API_KEY", retryable=False)
        t0 = time.monotonic()
        try:
            resp = self._connection_pool().post(
                f"{self.cfg.deepseek_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.deepseek_api_key}"},
                json=build_request(messages, schema, MAX_COMPLETION_TOKENS),
            )
        except httpx.TimeoutException as exc:
            raise AIProviderError("MODEL_TIMEOUT", "AI 服务响应超时", retryable=True, latency_ms=int((time.monotonic() - t0) * 1000)) from exc
        except httpx.HTTPError as exc:
            raise AIProviderError("MODEL_HTTP_ERROR", "AI 服务连接异常", retryable=True, latency_ms=int((time.monotonic() - t0) * 1000)) from exc

        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code != 200:
            hint = resp.headers.get("Retry-After", "").strip()
            seconds = int(hint) if re.fullmatch(r"[0-9]{1,6}", hint) else 0
            raise AIProviderError(
                f"MODEL_HTTP_{resp.status_code}",
                f"AI 服务返回异常状态 {resp.status_code}",
                retryable=(resp.status_code >= 500 or resp.status_code == 429),
                retry_after=seconds,
                latency_ms=latency_ms,
            )

        # Fix I07: extract billable usage tokens BEFORE parsing JSON content so malformed JSON still logs actual usage!
        prompt_tokens = 0
        completion_tokens = 0
        retry_format = False
        try:
            body = resp.json()
            usage = body.get("usage") or {}
            counts = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if any(type(n) is not int or n < 0 or n > 1_048_576 for n in counts):
                raise ValueError("invalid model usage")
            prompt_tokens, completion_tokens = counts
            choice = body["choices"][0]
            if (body.get("model") != DEEPSEEK_MODEL or prompt_tokens <= 0 or completion_tokens <= 0
                    or choice.get("finish_reason") != "stop"):
                raise ValueError("incomplete completion")
            content = choice["message"]["content"]
            retry_format = schema is not None
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
            if schema is not None:
                validate_structure(parsed, schema)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
            raise AIProviderError(
                "MODEL_BAD_OUTPUT",
                "AI 返回格式异常",
                retryable=retry_format,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
            ) from exc

        return AIProviderResult(
            payload=parsed,
            provider="deepseek",
            model_name=self.cfg.deepseek_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
        )

    def next_step(
        self,
        *,
        turns: list[dict[str, Any]],
        slots: dict[str, Any],
        followup_count: int,
        force_draft: bool,
        question_only: bool = False,
    ) -> AIProviderResult:
        labels = {f"R{i}": answer for i, answer in enumerate(_guide_answer_ids(turns), 1)}
        answer_tags = {answer: tag for tag, answer in labels.items()}
        prefixes = {"USER_INITIAL": "最初的想法", "AI_ASK": "提问", "AI_DRAFT": "试写",
                    "AI_TONE_REWRITE": "改写", "USER_FEEDBACK": "对试写的纠正",
                    "EDIT_CONTEXT": "用户当前亲手改过的正文，以此为准"}
        history = []
        for t in turns:
            role = "assistant" if t["role"].startswith("AI_") else "user"
            tag = answer_tags.get(t.get("id")) if t["role"] == "USER_ANSWER" else None
            prefix = f"回答 {tag}" if tag else prefixes.get(t["role"], "补充想法")
            content = strip_pii(t["content"])[:MAX_HISTORY_TURN_CHARS]
            history.append({"role": role, "content": f"【{prefix}】{content}"})
        if question_only:
            messages = [{"role": "system", "content": SYSTEM_PROMPT_QUESTION}]
            clues = sanitize_slots(slots)
            if any(clues.values()):
                messages.append({"role": "user", "content": "此前线索，仅供参考 " + json.dumps(clues, ensure_ascii=False)})
            return self._call_chat(messages + history, schema=guide_schema([], question_only=True))
        available = "、".join(labels) or "无，没有可重答的真实问答，revisit 必须为 null"
        instruction = f"部分历史可能省略。本次可选回答标签：{available}。"
        if force_draft:
            instruction += "本人主动要求现在试写。有本人表达的心愿时只返回 draft，不再提问。若无心愿可写，禁止虚构。"
        opening = not force_draft and len(turns) == 1 and turns[0]["role"] == "USER_INITIAL"
        instruction += (
            "严格按 schema 输出，示意中省略的字段也要填。ask 只写问题和必要选项；draft 只写正文和必要附注。"
            "不用的文本填 null，没选项填 []。顶层 revisit 只能是本次单个标签字符串或 null。"
            "direct_answer 和 same_meaning 是独立顶层布尔值，不适用填 false。"
            "slots 不需更新时填 null，更新时各项只能是字符串或 null。"
            "两个方向可以兼得时，若给选项就包含两者都要；本人已经说都要，就一起写，不再让他选。"
        )
        if opening:
            instruction += (
                "本人首次选择的是「陪我想一想」，没有点「先试写一句」。先判 opening_state，再选 type。"
                "本人有心愿并在文字里明确要求照写、试写或停止追问，选 requested，直接 draft。"
                "否则，只有抽象结果、行动名称、烦恼或经历，同一句可能对应很不同的生活，选 explore，"
                "用 ask 帮他想起一次具体感受或说清想改变什么，不能把起点照抄或润色当作试写。"
                "本人已能说清想发生或保留的具体事情，选 clear，直接 draft，哪怕不现实或只想维持现状。"
                "不按字数判断，不要求交代理由、数字或计划。"
            )
        # Never splice user-derived summaries into the trusted instructions.
        messages = [{"role": "system", "content": SYSTEM_PROMPT_GUIDE + instruction}]
        clues = sanitize_slots(slots)
        if any(clues.values()):
            messages.append({"role": "user", "content": "此前线索，仅供参考 " + json.dumps(clues, ensure_ascii=False)})
        messages.extend(history)
        if force_draft and history and history[-1]["role"] == "assistant":
            messages.append({"role": "user", "content": "先根据我说过的话试写一句。"})
        result = self._call_chat(messages, schema=guide_schema(list(labels), opening=opening))
        payload = result.payload
        if opening and isinstance(payload, dict):
            payload.pop("opening_state", None)
        if isinstance(payload, dict) and payload.get("type") == "draft":
            payload = dict(payload)
            tag = payload.pop("revisit", None)
            if ("cited_turn_ids" in payload or "revisit_question_turn_id" in payload
                    or (tag is not None and (not isinstance(tag, str) or tag not in labels))):
                raise AIProviderError("MODEL_BAD_OUTPUT", "无效的重答标签", retryable=False,
                                      prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                                      latency_ms=result.latency_ms)
            analysis = payload.get("analysis")
            if isinstance(analysis, str) and any(
                label in labels and not any(
                    t["role"] in ("USER_INITIAL", "USER_ANSWER", "USER_FEEDBACK", "EDIT_CONTEXT")
                    and label in _ANSWER_LABEL.findall(t["content"]) for t in turns
                )
                for label in _ANSWER_LABEL.findall(analysis)
            ):
                payload["analysis"] = None
            direct = payload.pop("direct_answer", None) is True
            same_meaning = payload.pop("same_meaning", None) is True
            answer = labels.get(tag) if direct else None
            if answer is not None and not same_meaning:
                # A question preceding the previous draft may no longer apply.
                # A fresh answer after that draft remains eligible.
                previous = next((t for t in reversed(turns) if t["role"] in ("AI_DRAFT", "AI_TONE_REWRITE")), None)
                if previous and next(t["step_no"] for t in turns if t["id"] == answer) < previous["step_no"]:
                    candidate = payload.get("candidate_wish")
                    if (not isinstance(candidate, str)
                            or _without_punctuation(candidate) != _without_punctuation(previous["content"])):
                        answer = None
            payload["cited_turn_ids"] = [] if answer is None else [answer]
            payload["revisit_question_turn_id"] = answer
            result.payload = payload
        return result

    def rewrite_tone(self, *, wish_text: str, target_tone: str) -> AIProviderResult:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT_TONE},
            {"role": "user", "content": f"原愿望：{strip_pii(wish_text)}\n目标语气：{target_tone}"},
        ]
        return self._call_chat(messages)


def _guide_answer_ids(turns: list[dict[str, Any]]) -> list[int]:
    pairs = [i for i, _, _ in answered_pairs(turns)]
    if turns and turns[0]["role"] == "EDIT_CONTEXT":
        # Earlier questions may describe a different subject. On the
        # manually edited path only a directly answered current question
        # may be suggested for a future replay; never the revision note.
        return [pairs[-1]] if pairs and pairs[-1] == turns[-1]["id"] else []
    return pairs


def model_text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError("invalid model text")
    value = value.strip()
    # Reject JSON-escaped unpaired surrogates, which otherwise fail later at encryption.
    value.encode("utf-8")
    return value


def validate_guide_payload(payload: Any, valid_answer_ids: set[int]) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("type") not in ("ask", "draft"):
        raise ValueError("invalid model response type")
    result = dict(payload)
    raw_slots = payload.get("slots")
    if raw_slots is not None:
        if not isinstance(raw_slots, dict):
            raise ValueError("invalid model slots")
        for k in ALLOWED_SLOT_KEYS:
            v = raw_slots.get(k)
            if isinstance(v, str) and len(v) <= 160 and not v.strip():
                continue
            if v is not None:
                model_text(v, 160)
    if payload["type"] == "ask":
        result["question"] = model_text(payload.get("question"), 300)
        options = payload.get("options", [])
        if not isinstance(options, list) or len(options) not in (0, 2, 3):
            raise ValueError("invalid model options")
        result["options"] = [model_text(option, 60) for option in options]
    else:
        analysis = payload.get("analysis")
        if analysis is None or (isinstance(analysis, str) and len(analysis) <= 400 and not analysis.strip()):
            result["analysis"] = ""
        else:
            result["analysis"] = model_text(analysis, 400)
        result["candidate_wish"] = model_text(payload.get("candidate_wish"), 500)
        citations = payload.get("cited_turn_ids")
        if not isinstance(citations, list) or len(citations) > MAX_HISTORY_TURNS:
            raise ValueError("invalid model citations")
        if any(type(citation) is not int or citation not in valid_answer_ids for citation in citations):
            raise ValueError("invalid model citation")
        result["cited_turn_ids"] = list(dict.fromkeys(citations))
        revisit = payload.get("revisit_question_turn_id")
        if revisit is not None and (type(revisit) is not int or revisit not in valid_answer_ids):
            raise ValueError("invalid model revisit question")
        result["revisit_question_turn_id"] = revisit
    return result


class AIGuideService:
    """Authorize each AI call and recheck the draft and deadline before accepting results."""

    def __init__(
        self,
        pg: PgDatabase,
        cipher: FieldCipher,
        cfg: HopeSettings,
        clock: Clock,
        provider: AIGuideProvider | None = None,
    ) -> None:
        self.pg = pg
        self.cipher = cipher
        self.cfg = cfg
        self.clock = clock
        if provider is not None:
            self.provider: AIGuideProvider = provider
        elif cfg.mock_mode:
            self.provider = MockAIGuideProvider()
        else:
            self.provider = DeepSeekAIGuideProvider(cfg)
        self.pacer = ModelPacer()
        self._sem = threading.BoundedSemaphore(cfg.ai_max_concurrency)

    def _failure_provider(self) -> str:
        if isinstance(self.provider, DeepSeekAIGuideProvider):
            return "deepseek"
        if isinstance(self.provider, MockAIGuideProvider):
            return "mock"
        return "mock" if self.cfg.mock_mode else "deepseek"

    def _reserve_attempt(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_version: int,
        expected_step: int, operation: str, token: str, retry: bool = False,
        answer_revision: int | None = None,
    ) -> str | None:
        """Lock order is seat -> draft -> seat budget -> day budget; no network inside the transaction."""
        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id or seat["status"] != "CLAIMED" or seat["mode"] != "SELF_WRITE":
                raise HTTPException(403, "无权操作该席位")
            exp = _require_seat_experience(conn, seat)
            step = conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"]
            now = self.clock.now_utc()
            if (
                draft is None or draft["status"] != "EDITING" or draft["draft_version"] != expected_version
                or (answer_revision is not None and draft["unsent_revision"] != answer_revision)
                or step != expected_step or not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"])
                or (operation == "tone" and draft["tone_switch_used"])
            ):
                raise HTTPException(409, "草稿已更新、封存或过期，未调用 AI")
            return self._reserve_budget_in_tx(conn,seat_id=seat_id,user_id=user_id,operation=operation,token=token,retry=retry,exp=exp)

    def _reserve_budget_in_tx(self,conn,*,seat_id,user_id,operation,token,retry,exp):
        """The caller already holds author, seat and draft, in that order."""
        _require_joint_wish_possible(conn,seat_id,user_id)
        budget=conn.execute("SELECT * FROM ai_seat_budgets WHERE seat_id=%s FOR UPDATE",(seat_id,)).fetchone()
        lock_capacity(conn)
        now = self.clock.now_utc()
        if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
            raise HTTPException(403, "填写期已结束")
        if retry and (not budget or budget["lease_token"]!=token or budget["lease_until"] is None or budget["lease_until"]<=now):
            return "AI_BUSY"
        if not retry and budget and budget["lease_until"] is not None and budget["lease_until"]>now:
            return "AI_BUSY"
        per_seat_limit=MAX_GUIDE_ATTEMPTS if operation=="guide" else MAX_TONE_ATTEMPTS
        if budget and budget[f"{operation}_attempts"]>=per_seat_limit:
            return "AI_SEAT_BUDGET"
        day_limit = current_setting(conn, self.cfg.ai_day_attempt_budget)["day_limit"]
        if day_limit<=0:
            return "AI_DAILY_BUDGET"
        reserved=conn.execute("""INSERT INTO ai_daily_budgets(budget_date,attempts) VALUES(%s,1)
            ON CONFLICT(budget_date) DO UPDATE SET attempts=ai_daily_budgets.attempts+1
            WHERE ai_daily_budgets.attempts<%s RETURNING attempts""",(now.astimezone(BJ_TZ).date(),day_limit)).fetchone()
        if reserved is None:
            return "AI_DAILY_BUDGET"
        conn.execute("INSERT INTO ai_seat_budgets(seat_id) VALUES(%s) ON CONFLICT DO NOTHING",(seat_id,))
        conn.execute("""UPDATE ai_seat_budgets SET guide_attempts=guide_attempts+%s,tone_attempts=tone_attempts+%s,
             lease_token=%s,lease_until=%s WHERE seat_id=%s""",(int(operation=="guide"),int(operation=="tone"),token,
                now+timedelta(seconds=4*self.cfg.deepseek_timeout_seconds+15),seat_id))
        return None

    def _release_lease(self, seat_id: int, token: str) -> None:
        with self.pg.transaction("api") as conn:
            conn.execute(
                "UPDATE ai_seat_budgets SET lease_token = '', lease_until = NULL WHERE seat_id = %s AND lease_token = %s",
                (seat_id, token),
            )

    @staticmethod
    def _require_fencing_token(conn: Any, seat_id: int, token: str) -> None:
        lease = conn.execute("SELECT lease_token FROM ai_seat_budgets WHERE seat_id = %s", (seat_id,)).fetchone()
        if lease is None or lease["lease_token"] != token:
            raise HTTPException(409, "AI 结果已过期，未覆盖原草稿")

    def _record_usage(
        self,
        *,
        experience_id: int,
        seat_id: int,
        request_id: str,
        provider: str,
        model_name: str,
        attempt_no: int,
        success: bool,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
        error_code: str = "",
    ) -> None:
        now = self.clock.now_utc()
        cost = estimate_cost_micro_yuan(prompt_tokens, completion_tokens)
        with self.pg.transaction("api") as conn:
            conn.execute(
                """
                INSERT INTO ai_usage_ledger (
                    experience_id, seat_id, request_id, provider, model_name,
                    attempt_no, success, prompt_tokens, completion_tokens,
                    estimated_cost_micro_yuan, latency_ms, error_code, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    experience_id,
                    seat_id,
                    request_id,
                    provider,
                    model_name,
                    attempt_no,
                    success,
                    prompt_tokens,
                    completion_tokens,
                    cost,
                    latency_ms,
                    error_code[:60],
                    now,
                ),
            )

    def _replay_completed_result(self,conn,*,seat_id,draft,request_key,intent):
        row=conn.execute("SELECT * FROM ai_turns WHERE seat_id=%s AND request_id=%s",(seat_id,request_key)).fetchone()
        if row is None:
            return None
        meta=self.cipher.decrypt_json(row["metadata_encrypted"],default={},aad=f"ai_turns:{seat_id}:{request_key}:meta")
        latest=conn.execute("SELECT COALESCE(MAX(step_no),0) AS m FROM ai_turns WHERE seat_id=%s",(seat_id,)).fetchone()["m"]
        # A replay requires an exact match with the saved request and current draft.
        if (meta.get("_request_intent")!=intent or row["draft_id"]!=draft["id"]
            or row["step_no"]!=latest or meta.get("guide_step")!=latest
            or meta.get("draft_version")!=draft["draft_version"]):
            raise HTTPException(409,"原请求、草稿或对话已变化，请重新打开核对")
        return {**{k:v for k,v in meta.items() if k not in ("_request_intent","_saved_editor_version")},"idempotent":True}

    def _safe_fallback_response(
        self,
        *,
        seat_id: int,
        user_id: int,
        orig_plain: str,
        followup_count: int,
        expected_draft_version: int,
        error_code: str,
        message: str,
        retryable: bool = False,
        retry_original_request: bool = True,
        retry_new_request: bool = False,
        conn: Any = None,
    ) -> dict[str, Any]:
        """Re-read the authorized current draft, never return a stale AI request snapshot."""

        def _check(c: Any) -> dict[str, Any]:
            seat = c.execute(
                "SELECT experience_id, holder_user_id, mode, status, write_deadline_at FROM seats WHERE id=%s FOR UPDATE",
                (seat_id,),
            ).fetchone()
            if not seat or seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
                raise HTTPException(403, "无权操作该席位")
            _require_joint_wish_possible(c,seat_id,user_id)
            if c.execute("SELECT 1 FROM sealed_wishes WHERE seat_id=%s", (seat_id,)).fetchone():
                raise HTTPException(409, "愿望已封存，不可再查看原稿或继续 AI 引导")
            dr = c.execute(
                """SELECT status, experience_id, owner_user_id, draft_version, current_wish_encrypted
                   FROM wish_drafts WHERE seat_id=%s FOR UPDATE""", (seat_id,),
            ).fetchone()
            if not dr or dr["owner_user_id"] != user_id or dr["experience_id"] != seat["experience_id"]:
                raise HTTPException(409, "草稿已变更，请重新打开")
            if dr["status"] != "EDITING" or int(dr["draft_version"]) != expected_draft_version:
                raise HTTPException(409, "愿望草稿已封存或过期")
            exp = _require_seat_experience(c, seat)
            if not is_within_write_window(exp["paid_at"], self.clock.now_utc(), exp["write_deadline_at"]):
                raise HTTPException(403, "填写期已结束，无法继续查看或编辑草稿")
            budget = c.execute("SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id=%s", (seat_id,)).fetchone()
            exhausted = bool(budget and budget["guide_attempts"] >= MAX_GUIDE_ATTEMPTS)
            received = _has_guidance(c, seat_id)
            eligible = exhausted or received
            available = error_code != "AI_DAILY_BUDGET" and not exhausted
            step = c.execute("SELECT COALESCE(MAX(step_no),0) AS n FROM ai_turns WHERE seat_id=%s", (seat_id,)).fetchone()["n"]
            return {
                "type": "fallback_handwritten",
                "guide_step": step,
                "guide_available": available,
                "guide_exhausted": exhausted,
                "retryable": available and retryable,
                "retry_original_request": retry_original_request,
                "retry_new_request":retry_new_request,
                "error_code": error_code,
                "message": "AI 就陪你梳理到这里。接下来，用自己的话写下愿望吧。" if exhausted else message,
                "preserved_input": orig_plain,
                "current_wish": self.cipher.decrypt_text(dr["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")),
                "draft_version": expected_draft_version,
                "can_handwrite": eligible, "can_save_draft": True,
                "can_confirm": eligible and bool(dr["current_wish_encrypted"]), "guide_received": received,
                "followup_count": followup_count,
            }

        if conn is not None:
            # Only submit_turn supplies this connection, after acquiring the
            # same privacy barrier and seat lock. Never borrow a second pool slot.
            return _check(conn)
        with self.pg.transaction("api") as c:
            _acquire_user_privacy_barrier(c, user_id)
            return _check(c)

    def submit_turn(
        self,
        *,
        user_id: int,
        seat_id: int,
        request_id: str,
        user_input: str = "",
        finish_now: bool = False,
        question_only: bool = False,
        editor_text: str | None = None,
        editor_feedback: bool = False,
        observed_step: int | None = None,
        observed_draft_version: int | None = None,
        allow_model_call: bool = True,
    ) -> dict[str, Any]:
        if question_only and (finish_now or editor_text is not None or editor_feedback):
            raise HTTPException(400, "追问只能提交本题回答")
        acquired = allow_model_call and self._sem.acquire(timeout=2)
        try:
            return self._submit_turn(user_id=user_id,seat_id=seat_id,request_id=request_id,user_input=user_input,
                finish_now=finish_now,question_only=question_only,editor_text=editor_text,editor_feedback=editor_feedback,observed_step=observed_step,
                observed_draft_version=observed_draft_version,acquired=acquired)
        finally:
            if acquired:
                self._sem.release()

    def _submit_turn(self,*,user_id,seat_id,request_id,user_input,finish_now,question_only,editor_text,editor_feedback,
                     observed_step,observed_draft_version,acquired):
        token=secrets.token_hex(16)
        request_id = request_id.strip()[:64]
        if not request_id:
            raise HTTPException(400, "缺少请求幂等号 request_id")
        user_input = user_input.strip()
        if len(user_input) > 500:
            raise HTTPException(400, "请把这次的想法写在 500 字以内")
        if editor_text is not None and (len(editor_text) > 500 or observed_draft_version is None):
            raise HTTPException(400, "当前正文不超过 500 字，并需附带草稿版本")
        if not user_input and not finish_now:
            raise HTTPException(400, "请先写一句想法")

        now = self.clock.now_utc()

        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
                raise HTTPException(403, "无权使用该席位的 AI 引导")
            exp = _require_seat_experience(conn, seat)
            now = self.clock.now_utc()
            if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
                raise HTTPException(403, "填写期已结束")
            _require_joint_wish_possible(conn,seat_id,user_id)
            if conn.execute("SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone():
                raise HTTPException(409, "愿望已封存，不可继续 AI 对话")

            draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
            if draft is None:
                draft = conn.execute(
                    """
                    INSERT INTO wish_drafts (
                        seat_id, experience_id, owner_user_id, draft_version,
                        mode, status, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, 1, 'HANDWRITTEN', 'EDITING', %s, %s)
                    RETURNING *
                    """,
                    (seat_id, exp["id"], user_id, now, now),
                ).fetchone()
                assert draft is not None
            elif draft["status"] != "EDITING":
                raise HTTPException(409, "当前草稿已封存或关闭")

            ai_req_key = f"ai:{request_id}"
            retry_intent = {"input": user_input, "editor": editor_text, "feedback": bool(editor_feedback),
                            "finish": bool(finish_now), "observed_step": observed_step,
                            "observed_version": observed_draft_version}
            if question_only:
                retry_intent["question_only"] = True
            replay=self._replay_completed_result(conn,seat_id=seat_id,draft=draft,request_key=ai_req_key,intent=retry_intent)
            if replay is not None:
                return replay

            pending = conn.execute(
                "SELECT lease_until, guide_attempts FROM ai_seat_budgets WHERE seat_id = %s", (seat_id,)
            ).fetchone()
            if pending is not None and pending["lease_until"] is not None and pending["lease_until"] > self.clock.now_utc():
                # A different arrival cannot invalidate the first request simply by inserting a new turn.
                # Retry the same input after the in-flight turn without silently saving it as a new answer.
                raise HTTPException(409, "上一次 AI 梳理还在进行，请稍后重试，或直接手写")
            initial_turn = conn.execute(
                "SELECT * FROM ai_turns WHERE seat_id = %s AND role = 'USER_INITIAL' ORDER BY step_no LIMIT 1",
                (seat_id,),
            ).fetchone()
            if not user_input and initial_turn is None:
                raise HTTPException(400, "先告诉我一点想法，再试写一句。")
            user_req_key = f"u:{request_id}"
            user_turn = conn.execute(
                "SELECT * FROM ai_turns WHERE seat_id=%s AND request_id=%s", (seat_id, user_req_key),
            ).fetchone()
            has_user_turn = user_turn is not None
            latest = conn.execute(
                "SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,),
            ).fetchone()["m"]

            own_retry = False
            if user_turn and user_turn["metadata_encrypted"]:
                original_meta = self.cipher.decrypt_json(user_turn["metadata_encrypted"], default={},
                    aad=f"ai_turns:{seat_id}:{user_req_key}:meta")
                if "retry_intent" in original_meta:
                    if original_meta["retry_intent"] != retry_intent:
                        raise HTTPException(409, "请求内容已变化，请按最新草稿重新开始")
                    own_retry = (int(user_turn["step_no"]) == latest and
                                 original_meta.get("after_version") == int(draft["draft_version"]))
                    if not own_retry:
                        raise HTTPException(409, "草稿或对话已更新，请重新打开核对")
            if not has_user_turn and conn.execute(
                "SELECT 1 FROM ai_usage_ledger WHERE seat_id=%s AND request_id=%s LIMIT 1",(seat_id,request_id)
            ).fetchone():
                raise HTTPException(409,"原请求无法核对，请重新打开草稿再继续")
            if has_user_turn and not own_retry:
                # Pre-snapshot interrupted attempts cannot prove the original edit,
                # feedback or finish intent. Do not spend quota by guessing.
                raise HTTPException(409, "这轮旧对话无法核对原请求，请重新打开草稿再继续")
            if not own_retry and observed_draft_version is not None and int(draft["draft_version"]) != observed_draft_version:
                raise HTTPException(409, "草稿已更新，请重新查看最新内容后使用 AI")
            if not own_retry and observed_step is not None and observed_step != latest:
                raise HTTPException(409, "对话已更新，请重新打开核对")
            # Reserve the first actual attempt before writing any conversation.
            # A peer taking the last slot cannot leave a partial AI thread.
            unavailable=(self._reserve_budget_in_tx(conn,seat_id=seat_id,user_id=user_id,operation="guide",token=token,retry=False,exp=exp)
                         if acquired else "AI_BUSY")
            if unavailable:
                if user_input and not draft["original_input_encrypted"] and not draft["current_wish_encrypted"]:
                    draft=conn.execute("""UPDATE wish_drafts SET original_input_encrypted=%s,
                        current_wish_encrypted=%s,draft_version=draft_version+1,updated_at=%s
                        WHERE id=%s RETURNING *""",(
                            self.cipher.encrypt_text(user_input,aad=_draft_aad(seat_id,"original_input")),
                            self.cipher.encrypt_text(user_input[:500],aad=_draft_aad(seat_id,"current_wish")),
                            now,draft["id"])).fetchone()
                messages={"AI_DAILY_BUDGET":"AI 暂不可用，可以先用自己的话写下愿望。",
                          "AI_SEAT_BUDGET":"AI 就陪你梳理到这里。接下来，用自己的话写下愿望吧。",
                          "AI_BUSY":"当前使用人数较多，你可以直接手写愿望或稍后重试。"}
                return self._safe_fallback_response(user_id=user_id,seat_id=seat_id,
                    orig_plain=self.cipher.decrypt_text(draft["original_input_encrypted"],aad=_draft_aad(seat_id,"original_input")) or user_input,
                    followup_count=draft["followup_count"],expected_draft_version=draft["draft_version"],
                    error_code=unavailable,message=messages[unavailable],retryable=(unavailable=="AI_BUSY"),retry_original_request=has_user_turn,conn=conn)
            if not is_within_write_window(exp["paid_at"], self.clock.now_utc(), exp["write_deadline_at"]):
                raise HTTPException(403,"填写期已结束")
            # A failed follow-up must leave the question and any independent
            # unsent response intact. Commit the answer together with a valid
            # next question. No database lock is held during the external call.
            answer_revision = (draft["unsent_revision"]
                               if question_only and initial_turn and not has_user_turn else None)
            if user_input and not has_user_turn and answer_revision is None:
                next_step = latest + 1
                latest = next_step
                is_initial = initial_turn is None
                u_role = "USER_INITIAL" if is_initial else "USER_ANSWER"
                enc_u = self.cipher.encrypt_text(user_input, aad=f"ai_turns:{seat_id}:{next_step}:content")
                # Encrypted, seat-bound receipt for this exact input. No unencrypted content
                # or implicit permission to continue after another editor has changed it.
                after_version = int(draft["draft_version"]) + int(
                    is_initial and not draft["original_input_encrypted"] and not draft["current_wish_encrypted"])
                mark = self.cipher.encrypt_json({"editor_feedback":bool(editor_feedback),
                    "retry_intent":retry_intent,"after_version":after_version},
                    aad=f"ai_turns:{seat_id}:{user_req_key}:meta")
                conn.execute(
                    """
                    INSERT INTO ai_turns (
                        seat_id, draft_id, step_no, request_id, role,
                        followup_index, content_encrypted, metadata_encrypted, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (seat_id, draft["id"], next_step, user_req_key, u_role, draft["followup_count"], enc_u, mark, now),
                )
                if is_initial and not draft["original_input_encrypted"]:
                    draft = conn.execute(
                        """
                        UPDATE wish_drafts
                        SET mode = 'AI_GUIDED',
                            original_input_encrypted = %s,
                            draft_version = draft_version + CASE WHEN COALESCE(current_wish_encrypted, '') = '' THEN 1 ELSE 0 END,
                            current_wish_encrypted = COALESCE(NULLIF(current_wish_encrypted, ''), %s),
                            updated_at = %s
                        WHERE id = %s RETURNING *
                        """,
                        (
                            self.cipher.encrypt_text(user_input, aad=_draft_aad(seat_id, "original_input")),
                            self.cipher.encrypt_text(user_input[:500], aad=_draft_aad(seat_id, "current_wish")),
                            now,
                            draft["id"],
                        ),
                    ).fetchone()
                    assert draft is not None
                else:
                    conn.execute(
                        "UPDATE wish_drafts SET mode = 'AI_GUIDED', updated_at = %s WHERE id = %s",
                        (now, draft["id"]),
                    )
                if is_initial:
                    initial_turn = conn.execute(
                        "SELECT * FROM ai_turns WHERE seat_id = %s AND request_id = %s", (seat_id, user_req_key),
                    ).fetchone()

            # Start with the original user input, then the latest chronological suffix of the
            # context (including the latest user message). Nothing older goes to the provider.
            saved_text = self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish"))
            saved_version = int(draft["draft_version"])
            edited = (editor_text or "").strip()
            if not question_only and not edited and not editor_feedback:
                # Only the newest AI question may carry the writer's previous
                # agreement to use this exact saved text. Ordinary handwrites,
                # later drafts and revisions never qualify implicitly.
                latest_question = conn.execute(
                    """SELECT role, request_id, metadata_encrypted FROM ai_turns
                       WHERE seat_id = %s AND role IN ('AI_ASK', 'AI_DRAFT', 'AI_TONE_REWRITE')
                       ORDER BY step_no DESC LIMIT 1""", (seat_id,),
                ).fetchone()
                if latest_question and latest_question["role"] == "AI_ASK" and latest_question["metadata_encrypted"]:
                    meta = self.cipher.decrypt_json(latest_question["metadata_encrypted"], default={},
                        aad=f"ai_turns:{seat_id}:{latest_question['request_id']}:meta")
                    if meta.get("_saved_editor_version") == saved_version:
                        edited = saved_text
            carry_saved_editor = bool(edited and edited == saved_text)
            # This is supplied only on explicit AI actions; never add it to
            # the actual Q&A or offer it as an answer to replay next year.
            edited = strip_pii(edited)[:MAX_HISTORY_TURN_CHARS]
            recent_count = (MAX_HISTORY_TURNS - int(initial_turn is not None)
                            - int(bool(edited)) - int(answer_revision is not None))
            recent = conn.execute(
                """
                SELECT * FROM ai_turns WHERE seat_id = %s AND step_no <> %s
                ORDER BY step_no DESC LIMIT %s
                """,
                (seat_id, initial_turn["step_no"] if initial_turn else 0, recent_count),
            ).fetchall()
            existing_turns = ([initial_turn] if initial_turn else []) + list(reversed(recent))
            plain_turns = [
                {
                    "id": int(t["id"]),
                    "step_no": int(t["step_no"]),
                    "role": guide_turn_role(self.cipher, seat_id, t),
                    "content": strip_pii(self.cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content"))[:MAX_HISTORY_TURN_CHARS],
                }
                for t in existing_turns
            ]
            if edited:
                plain_turns.insert(0, {
                    "id": 0, "step_no": 0, "role": "EDIT_CONTEXT", "content": edited,
                })
            if answer_revision is not None:
                plain_turns.append({
                    "id": 0, "step_no": latest + 1, "role": "USER_ANSWER",
                    "content": strip_pii(user_input)[:MAX_HISTORY_TURN_CHARS],
                })
            # The provider gets a bounded context. Only the local duplicate
            # check needs earlier questions from this active draft.
            asked = {t["content"].strip() for t in plain_turns if t["role"] == "AI_ASK"}
            if question_only and recent and draft["followup_count"] > len(asked):
                earlier = conn.execute("""SELECT step_no,content_encrypted FROM ai_turns
                    WHERE seat_id=%s AND draft_id=%s AND role='AI_ASK' AND step_no<%s""",
                    (seat_id,draft["id"],recent[-1]["step_no"])).fetchall()
                for t in earlier:
                    text = self.cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content")
                    asked.add(strip_pii(text).strip())
            slots = sanitize_slots(self.cipher.decrypt_json(draft["slots_encrypted"], default={}, aad=_draft_aad(seat_id, "slots")))
            if edited:
                # Manually revised text may represent an entirely new subject.
                slots = {}
            followup_count = int(draft["followup_count"])
            expected_draft_version = int(draft["draft_version"])
            expected_max_step = latest
            exp_id = int(exp["id"])
            draft_id = int(draft["id"])
            orig_plain = self.cipher.decrypt_text(draft["original_input_encrypted"], aad=_draft_aad(seat_id, "original_input")) or user_input

        try:
            return self._complete_guide(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_draft_version=expected_draft_version,
                expected_max_step=expected_max_step, exp_id=exp_id, request_id=request_id, ai_req_key=ai_req_key,
                plain_turns=plain_turns, slots=slots, followup_count=followup_count, orig_plain=orig_plain,
                asked=asked, answer_revision=answer_revision,
                force_draft=finish_now, question_only=question_only, carry_saved_editor=carry_saved_editor, token=token, retry_intent=retry_intent,
            )
        finally:
            self._release_lease(seat_id, token)

    def _complete_guide(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_draft_version: int,
        expected_max_step: int, exp_id: int, request_id: str, ai_req_key: str, plain_turns: list[dict[str, Any]],
        asked: set[str], answer_revision: int | None,
        slots: dict[str, Any], followup_count: int, orig_plain: str, force_draft: bool, question_only: bool, carry_saved_editor: bool, token: str, retry_intent: dict,
    ) -> dict[str, Any]:
        provider_res: AIProviderResult | None = None
        last_err: AIProviderError | None = None
        valid_answer_ids = set(_guide_answer_ids(plain_turns))
        for attempt in range(1, 3):
            # Retry only after backoff, then recheck ownership, version and budget.
            if last_err is not None and not self.pacer.wait_retry(last_err.retry_after):
                break
            unavailable = self._reserve_attempt(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_version=expected_draft_version,
                expected_step=expected_max_step, operation="guide", token=token, retry=True, answer_revision=answer_revision,
            ) if attempt>1 else None
            if unavailable:
                last_err = AIProviderError(unavailable, "暂不能继续 AI 梳理", retryable=False)
                break
            try:
                provider_res = self.provider.next_step(
                    turns=plain_turns,
                    slots=slots,
                    followup_count=followup_count,
                    force_draft=force_draft,
                    **({"question_only": True} if question_only else {}),
                )
                try:
                    provider_res.payload = validate_guide_payload(provider_res.payload, valid_answer_ids)
                    step = provider_res.payload
                    if question_only and (step["type"] != "ask" or len(set(step["options"])) != 3):
                        raise ValueError("expected one question and three distinct answers")
                    if step["type"] == "ask" and (force_draft or strip_pii(step["question"]) in asked):
                        raise AIProviderError(
                            "MODEL_UNHELPFUL_ASK", "未得到合适的新问题", retryable=question_only or (force_draft and attempt == 1),
                            prompt_tokens=provider_res.prompt_tokens, completion_tokens=provider_res.completion_tokens,
                            latency_ms=provider_res.latency_ms,
                        )
                except (ValueError, TypeError) as err:
                    raise AIProviderError(
                        "MODEL_BAD_OUTPUT", "AI 返回格式异常", retryable=question_only,
                        prompt_tokens=provider_res.prompt_tokens, completion_tokens=provider_res.completion_tokens,
                        latency_ms=provider_res.latency_ms,
                    ) from err
                self._record_usage(
                    experience_id=exp_id,
                    seat_id=seat_id,
                    request_id=request_id,
                    provider=provider_res.provider,
                    model_name=provider_res.model_name,
                    attempt_no=attempt,
                    success=True,
                    prompt_tokens=provider_res.prompt_tokens,
                    completion_tokens=provider_res.completion_tokens,
                    latency_ms=provider_res.latency_ms,
                )
                break
            except AIProviderError as exc:
                provider_res = None
                last_err = exc
                if exc.code == "MODEL_HTTP_429":
                    self.pacer.throttle(exc.retry_after)
                self._record_usage(
                    experience_id=exp_id,
                    seat_id=seat_id,
                    request_id=request_id,
                    provider=self._failure_provider(),
                    model_name=self.cfg.deepseek_model,
                    attempt_no=attempt,
                    success=False,
                    prompt_tokens=exc.prompt_tokens,
                    completion_tokens=exc.completion_tokens,
                    latency_ms=exc.latency_ms,
                    error_code=exc.code,
                )
                if not exc.retryable:
                    break

        if provider_res is None:
            return self._safe_fallback_response(
                user_id=user_id,
                seat_id=seat_id,
                orig_plain=orig_plain,
                followup_count=followup_count,
                expected_draft_version=expected_draft_version,
                error_code=last_err.code if last_err else "AI_UNAVAILABLE",
                retryable=bool(last_err and (last_err.retryable or last_err.code == "AI_BUSY")),
                retry_original_request=bool(retry_intent["input"]) and answer_revision is None,
                retry_new_request=not retry_intent["input"] or answer_revision is not None,
                message=(
                    "先看看自己说过的话吧。可以挑一句改，也可以换个角度继续聊。"
                    if last_err and last_err.code == "MODEL_UNHELPFUL_ASK" else
                    "暂不能继续 AI 梳理，你已写下的内容仍在，可以按自己的想法继续手写，不会自动封存。"
                    if last_err and last_err.code.startswith("AI_") else
                    "AI 暂时无法整理这次回答，你已写下的内容仍在，可以继续手写或稍后再试。"
                ),
            )

        payload = provider_res.payload
        res_type = payload["type"]
        now2 = self.clock.now_utc()

        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat = conn.execute("SELECT holder_user_id,status,mode,experience_id,write_deadline_at FROM seats WHERE id=%s FOR UPDATE", (seat_id,)).fetchone()
            if not seat or seat["holder_user_id"] != user_id or seat["status"] != "CLAIMED" or seat["mode"] != "SELF_WRITE" or seat["experience_id"] != exp_id:
                raise HTTPException(403, "无权操作该席位")
            _require_joint_wish_possible(conn,seat_id,user_id)
            self._require_fencing_token(conn, seat_id, token)
            exp = _require_seat_experience(conn, seat)
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            if (not draft or draft["seat_id"] != seat_id or draft["owner_user_id"] != user_id or
                draft["status"] != "EDITING" or not is_within_write_window(exp["paid_at"], self.clock.now_utc(), exp["write_deadline_at"])):
                raise HTTPException(409, "愿望已封存或超过填写期限，已拒绝晚到的 AI 结果")

            replay=self._replay_completed_result(conn,seat_id=seat_id,draft=draft,request_key=ai_req_key,intent=retry_intent)
            if replay is not None:
                return replay

            # Fix B08: Reject stale late AI result if draft was modified or another step completed concurrently!
            cur_max_step = int(conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"])
            if (int(draft["draft_version"]) != expected_draft_version or cur_max_step != expected_max_step
                    or (answer_revision is not None and draft["unsent_revision"] != answer_revision)):
                raise HTTPException(409, "草稿已更新或有更新的对话步骤，已丢弃过期 AI 结果，未覆盖你的内容")

            ai_step = cur_max_step + 1
            guide_available = conn.execute(
                "SELECT guide_attempts FROM ai_seat_budgets WHERE seat_id = %s", (seat_id,),
            ).fetchone()["guide_attempts"] < MAX_GUIDE_ATTEMPTS
            new_slots = sanitize_slots(payload.get("slots")) if isinstance(payload.get("slots"), dict) else slots

            if res_type == "ask":
                if answer_revision is not None:
                    conn.execute("""INSERT INTO ai_turns
                        (seat_id,draft_id,step_no,request_id,role,followup_index,content_encrypted,created_at)
                        VALUES (%s,%s,%s,%s,'USER_ANSWER',%s,%s,%s)""",
                        (seat_id,draft_id,ai_step,"u:"+request_id,followup_count,
                         self.cipher.encrypt_text(retry_intent["input"],aad=f"ai_turns:{seat_id}:{ai_step}:content"),now2))
                    ai_step += 1
                question = payload["question"]
                options = payload["options"]
                new_followups = int(draft["followup_count"]) + 1
                response_obj = {
                    "type": "ask",
                    "guide_step": ai_step,
                    "guide_exhausted": not guide_available,
                    "guide_available": guide_available,
                    "question": question,
                    "draft_version": expected_draft_version,
                    "current_wish": self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")),
                    "options": options,
                    "followup_count": new_followups,
                    "can_finish_now": guide_available,
                    "can_handwrite": True,
                    "idempotent": False,
                }
                conn.execute(
                    """
                    INSERT INTO ai_turns (
                        seat_id, draft_id, step_no, request_id, role,
                        followup_index, content_encrypted, options_encrypted, metadata_encrypted, created_at
                    )
                    VALUES (%s, %s, %s, %s, 'AI_ASK', %s, %s, %s, %s, %s)
                    """,
                    (
                        seat_id,
                        draft_id,
                        ai_step,
                        ai_req_key,
                        new_followups,
                        self.cipher.encrypt_text(question, aad=f"ai_turns:{seat_id}:{ai_step}:content"),
                        self.cipher.encrypt_json(options, aad=f"ai_turns:{seat_id}:{ai_step}:options"),
                        self.cipher.encrypt_json(
                            {**response_obj, "_request_intent":retry_intent,
                             **({"_saved_editor_version": expected_draft_version} if carry_saved_editor else {})},
                            aad=f"ai_turns:{seat_id}:{ai_req_key}:meta",
                        ),
                        now2,
                    ),
                )
                conn.execute(
                    """UPDATE wish_drafts SET followup_count=%s, slots_encrypted=%s, updated_at=%s,
                       mode=CASE WHEN %s THEN 'AI_GUIDED' ELSE mode END WHERE id=%s""",
                    (new_followups, self.cipher.encrypt_json(new_slots, aad=_draft_aad(seat_id, "slots")),
                     now2, answer_revision is not None, draft_id),
                )
                return response_obj

            # res_type == 'draft'
            analysis = payload["analysis"]
            candidate = payload["candidate_wish"]
            cited_ids = payload["cited_turn_ids"]
            revisit_tid = payload["revisit_question_turn_id"]
            if revisit_tid is not None and revisit_tid != draft["revisit_question_turn_id"]:
                previous_draft = conn.execute(
                    """SELECT COALESCE(MAX(step_no), 0) AS step FROM ai_turns
                       WHERE seat_id = %s AND role IN ('AI_DRAFT', 'AI_TONE_REWRITE')""", (seat_id,),
                ).fetchone()["step"]
                answer_step = next((t["step_no"] for t in plain_turns if t["id"] == revisit_tid), 0)
                if answer_step <= previous_draft:
                    # A superseded topic can't recover an old reference on a
                    # later pass. A previously chosen, still-valid one or a
                    # newly answered question may survive.
                    revisit_tid = None

            prev_wish = self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
            wish_changed = candidate != prev_wish
            new_draft_version = int(draft["draft_version"]) + (1 if wish_changed else 0)

            response_obj = {
                "type": "draft",
                "guide_step": ai_step,
                "guide_exhausted": not guide_available,
                "guide_available": guide_available,
                "analysis": analysis,
                "candidate_wish": candidate,
                "original_input": orig_plain,
                "cited_turn_ids": cited_ids,
                "revisit_question_turn_id": revisit_tid,
                "followup_count": int(draft["followup_count"]),
                "draft_version": new_draft_version,
                "can_switch_tone": not bool(draft["tone_switch_used"]),
                "ai_assisted_label": True,
                "idempotent": False,
            }
            conn.execute(
                """
                INSERT INTO ai_turns (
                    seat_id, draft_id, step_no, request_id, role,
                    followup_index, content_encrypted, metadata_encrypted, created_at
                )
                VALUES (%s, %s, %s, %s, 'AI_DRAFT', %s, %s, %s, %s)
                """,
                (
                    seat_id,
                    draft_id,
                    ai_step,
                    ai_req_key,
                    draft["followup_count"],
                    self.cipher.encrypt_text(candidate, aad=f"ai_turns:{seat_id}:{ai_step}:content"),
                    self.cipher.encrypt_json({**response_obj,"_request_intent":retry_intent}, aad=f"ai_turns:{seat_id}:{ai_req_key}:meta"),
                    now2,
                ),
            )
            conn.execute(
                """
                UPDATE wish_drafts
                SET draft_version = %s,
                    ai_analysis_encrypted = %s,
                    ai_candidate_encrypted = %s,
                    current_wish_encrypted = %s,
                    ai_cited_turn_ids = %s::jsonb,
                    revisit_question_turn_id = %s,
                    slots_encrypted = %s,
                    ai_finished = FALSE,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    new_draft_version,
                    self.cipher.encrypt_text(analysis, aad=_draft_aad(seat_id, "ai_analysis")),
                    self.cipher.encrypt_text(candidate, aad=_draft_aad(seat_id, "ai_candidate")),
                    self.cipher.encrypt_text(candidate, aad=_draft_aad(seat_id, "current_wish")),
                    json.dumps(cited_ids),
                    revisit_tid,
                    self.cipher.encrypt_json(new_slots, aad=_draft_aad(seat_id, "slots")),
                    now2,
                    draft_id,
                ),
            )
            return response_obj

    def switch_tone_once(
        self,
        *,
        user_id: int,
        seat_id: int,
        target_tone: str,
        request_id: str,
        observed_draft_version: int | None = None,
        allow_model_call: bool = True,
    ) -> dict[str, Any]:
        """Prepare one versioned tone proposal, leaving adoption to the writer."""
        if target_tone not in ("gentle", "firm", "concise"):
            raise HTTPException(400, "语气选项仅支持 gentle / firm / concise")
        request_id = request_id.strip()[:64]
        if not request_id:
            raise HTTPException(400, "缺少请求幂等号 request_id")
        now = self.clock.now_utc()
        tone_req_key = f"tone:{request_id}"

        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id or seat["status"]!="CLAIMED" or seat["mode"]!="SELF_WRITE":
                raise HTTPException(403, "无权操作该席位")
            exp = _require_seat_experience(conn, seat)
            now = self.clock.now_utc()
            if not is_within_write_window(exp["paid_at"], now, exp["write_deadline_at"]):
                raise HTTPException(403, "填写期已结束")

            _require_joint_wish_possible(conn,seat_id,user_id)
            draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
            if draft is None or draft["status"] != "EDITING":
                raise HTTPException(409, "愿望已封存或未开始填写")
            retry_intent={"tone":target_tone,"observed_version":observed_draft_version}
            replay=self._replay_completed_result(conn,seat_id=seat_id,draft=draft,request_key=tone_req_key,intent=retry_intent)
            if replay is not None:
                return replay
            if observed_draft_version is not None and int(draft["draft_version"]) != observed_draft_version:
                raise HTTPException(409, "草稿已更新，请重新查看最新内容后换语气")
            if draft["tone_switch_used"]:
                raise HTTPException(409, "换语气仅支持使用一次，你可以直接手动修改愿望")
            current_wish = self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
            if not current_wish:
                raise HTTPException(400, "当前愿望为空，无法换语气")
            exp_id = int(exp["id"])
            draft_id = int(draft["id"])
            expected_draft_version = int(draft["draft_version"])
            expected_step = conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"]

        if not allow_model_call or not self._sem.acquire(timeout=2.0):
            self._ensure_tone_failure_is_editable(seat_id,user_id,exp_id,draft_id,expected_draft_version)
            raise HTTPException(503, "AI 服务繁忙，已保留原愿望，你可直接手改", headers={"X-Hope-Error":"TONE_NOT_STARTED"})
        token = secrets.token_hex(16)
        try:
            return self._complete_tone(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_draft_version=expected_draft_version,
                expected_step=expected_step, exp_id=exp_id, request_id=request_id, tone_req_key=tone_req_key,
                current_wish=current_wish, target_tone=target_tone, token=token, retry_intent=retry_intent,
            )
        finally:
            self._sem.release()
            self._release_lease(seat_id, token)

    def _ensure_tone_failure_is_editable(self,seat_id,user_id,exp_id,draft_id,expected_draft_version):
        # The result may truthfully describe provider failure, but never invite
        # writes on a joint invitation whose sender has completed deletion.
        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat=conn.execute("SELECT holder_user_id,status,mode,experience_id,write_deadline_at FROM seats WHERE id=%s FOR UPDATE",(seat_id,)).fetchone()
            if not seat or seat["holder_user_id"]!=user_id or seat["status"]!="CLAIMED" or seat["mode"]!="SELF_WRITE" or seat["experience_id"]!=exp_id:
                raise HTTPException(403,"无权操作该席位")
            _require_joint_wish_possible(conn,seat_id,user_id)
            draft=conn.execute("SELECT status,draft_version FROM wish_drafts WHERE id=%s FOR UPDATE",(draft_id,)).fetchone()
            exp=_require_seat_experience(conn, seat)
            if not draft or draft["status"]!="EDITING" or draft["draft_version"]!=expected_draft_version or not is_within_write_window(exp["paid_at"],self.clock.now_utc(),exp["write_deadline_at"]):
                raise HTTPException(409,"愿望已变化，请重新打开核对")

    def _complete_tone(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_draft_version: int,
        expected_step: int, exp_id: int, request_id: str, tone_req_key: str,
        current_wish: str, target_tone: str, token: str, retry_intent: dict,
    ) -> dict[str, Any]:
        unavailable = self._reserve_attempt(
            seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_version=expected_draft_version,
            expected_step=expected_step, operation="tone", token=token,
        )
        if unavailable:
            self._ensure_tone_failure_is_editable(seat_id,user_id,exp_id,draft_id,expected_draft_version)
            raise HTTPException(503, "暂不能换语气，已保留原愿望，你可继续手改", headers={"X-Hope-Error":"TONE_NOT_STARTED"})
        try:
            res = self.provider.rewrite_tone(wish_text=strip_pii(current_wish), target_tone=target_tone)
            try:
                if not isinstance(res.payload, dict):
                    raise ValueError("invalid model payload")
                rewritten = model_text(res.payload.get("candidate_wish"), 500)
            except (ValueError, TypeError) as err:
                raise AIProviderError(
                    "MODEL_BAD_OUTPUT", "AI 返回格式异常", retryable=False,
                    prompt_tokens=res.prompt_tokens, completion_tokens=res.completion_tokens, latency_ms=res.latency_ms,
                ) from err
            self._record_usage(
                experience_id=exp_id,
                seat_id=seat_id,
                request_id=request_id,
                provider=res.provider,
                model_name=res.model_name,
                attempt_no=1,
                success=True,
                prompt_tokens=res.prompt_tokens,
                completion_tokens=res.completion_tokens,
                latency_ms=res.latency_ms,
            )
        except AIProviderError as exc:
            if exc.code == "MODEL_HTTP_429":
                self.pacer.throttle(exc.retry_after)
            self._record_usage(
                experience_id=exp_id,
                seat_id=seat_id,
                request_id=request_id,
                provider=self._failure_provider(),
                model_name=self.cfg.deepseek_model,
                attempt_no=1,
                success=False,
                prompt_tokens=exc.prompt_tokens,
                completion_tokens=exc.completion_tokens,
                latency_ms=exc.latency_ms,
                error_code=exc.code,
            )
            self._ensure_tone_failure_is_editable(seat_id,user_id,exp_id,draft_id,expected_draft_version)
            raise HTTPException(502, "换语气暂时不可用，已保留原愿望，你可直接手改") from exc
        now2 = self.clock.now_utc()
        with self.pg.transaction("api") as conn:
            _acquire_user_privacy_barrier(conn,user_id)
            seat=conn.execute("SELECT holder_user_id,status,mode,experience_id,write_deadline_at FROM seats WHERE id=%s FOR UPDATE",(seat_id,)).fetchone()
            if not seat or seat["holder_user_id"]!=user_id or seat["status"]!="CLAIMED" or seat["mode"]!="SELF_WRITE" or seat["experience_id"]!=exp_id:
                raise HTTPException(403,"无权操作该席位")
            _require_joint_wish_possible(conn,seat_id,user_id)
            self._require_fencing_token(conn, seat_id, token)
            exp = _require_seat_experience(conn, seat)
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            now2 = self.clock.now_utc()
            # Fix B08: re-check write deadline, EDITING status, AND draft_version AFTER external call!
            if draft is None or draft["status"] != "EDITING" or not is_within_write_window(exp["paid_at"], now2, exp["write_deadline_at"]):
                raise HTTPException(409, "愿望已封存或已超过填写截止，已拒绝晚到的改写结果")
            if int(draft["draft_version"]) != expected_draft_version:
                raise HTTPException(409, "原草稿已被修改，已丢弃过期改写结果，未覆盖你的内容")
            if draft["tone_switch_used"]:
                raise HTTPException(409, "换语气仅支持使用一次")

            # Only explicit adoption changes the saved wish.
            new_version = int(draft["draft_version"])

            next_step = int(conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"]) + 1
            out = {"guide_step": next_step, "candidate_wish": rewritten, "tone_switch_used": True, "draft_version": new_version, "idempotent": False}
            conn.execute(
                """
                INSERT INTO ai_turns (
                    seat_id, draft_id, step_no, request_id, role,
                    followup_index, content_encrypted, metadata_encrypted, created_at
                )
                VALUES (%s, %s, %s, %s, 'AI_TONE_REWRITE', %s, %s, %s, %s)
                """,
                (
                    seat_id,
                    draft_id,
                    next_step,
                    tone_req_key,
                    draft["followup_count"],
                    self.cipher.encrypt_text(rewritten, aad=f"ai_turns:{seat_id}:{next_step}:content"),
                    self.cipher.encrypt_json({**out,"_request_intent":retry_intent}, aad=f"ai_turns:{seat_id}:{tone_req_key}:meta"),
                    now2,
                ),
            )
            conn.execute("UPDATE wish_drafts SET tone_switch_used=TRUE,updated_at=%s WHERE id=%s",
                         (now2,draft_id))
        return out
