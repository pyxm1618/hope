from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from .clock import Clock, is_within_write_window
from .config import HopeSettings
from .crypto import FieldCipher
from .pg import PgDatabase

# Centralized prompt templates (easily replaceable once final AI product rules settle)
SYSTEM_PROMPT_GUIDE = (
    "你是 HOPE 跨年愿望的温和陪伴助手。先听用户原话，再决定是否追问。"
    "规则：1) 每次只能返回严格 JSON，type 为 'ask' 或 'draft'；"
    "2) 只跟踪三项可空信息：wanted(想得到什么)、success_signal(怎样算实现)、must_preserve(不愿意失去什么)，不必填满；"
    "3) 最多追问 4 次，通常 2-3 次，每次只问一个能区分两个选择的问题，给 2-3 个简短选项；"
    "4) 若用户已明确给出具体愿望或明确表示就这么写，直接返回 draft 保留原句；"
    "5) 不替用户下结论，不做心理诊断或专业判断；draft 必须只引用实际发生过的问答编号 cited_turn_ids；"
    "6) 返回字段：ask 时 {type:'ask', question, options:[...], slots:{wanted,success_signal,must_preserve}}；"
    "draft 时 {type:'draft', analysis, candidate_wish, cited_turn_ids:[...], revisit_question_turn_id, slots:{...}}。"
)

SYSTEM_PROMPT_TONE = (
    "你是文字润色助手。在不改变用户愿望本意的前提下，将愿望改写为指定语气，返回严格 JSON："
    "{candidate_wish: '改写后的一句愿望'}。不要编造新事实。"
)

MAX_FOLLOWUPS = 4

# Cost parameters from Docs/technical-design.md §6: Kimi k3.1-pro ¥13/1M input, ¥68/1M output
# Expressed in micro-yuan per token (1 yuan = 1_000_000 micro-yuan):
INPUT_MICRO_YUAN_PER_TOKEN = 13
OUTPUT_MICRO_YUAN_PER_TOKEN = 68

PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def strip_pii(text: str) -> str:
    text = PHONE_RE.sub("[手机号已脱敏]", text)
    text = EMAIL_RE.sub("[邮箱已脱敏]", text)
    return text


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
    def __init__(self, code: str, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class AIGuideProvider(Protocol):
    def next_step(
        self,
        *,
        turns: list[dict[str, Any]],
        slots: dict[str, Any],
        followup_count: int,
        force_draft: bool,
    ) -> AIProviderResult: ...

    def rewrite_tone(
        self,
        *,
        wish_text: str,
        target_tone: str,
    ) -> AIProviderResult: ...


class MockAIGuideProvider:
    """Deterministic local/test AI provider matching PRD §3 examples; supports fault injection."""

    def __init__(self, *, fail_mode: str = "") -> None:
        self.fail_mode = fail_mode  # "" | "timeout" | "bad_json" | "always_ask"
        self.call_count = 0

    def next_step(
        self,
        *,
        turns: list[dict[str, Any]],
        slots: dict[str, Any],
        followup_count: int,
        force_draft: bool,
    ) -> AIProviderResult:
        self.call_count += 1
        if self.fail_mode == "timeout":
            raise AIProviderError("MODEL_TIMEOUT", "模型响应超时", retryable=True)
        if self.fail_mode == "bad_json":
            raise AIProviderError("MODEL_BAD_OUTPUT", "模型输出格式无效", retryable=False)

        user_texts = [t["content"] for t in turns if t["role"] in ("USER_INITIAL", "USER_ANSWER")]
        latest = user_texts[-1] if user_texts else ""
        initial = user_texts[0] if user_texts else ""
        answer_turn_ids = [int(t["id"]) for t in turns if t["role"] == "USER_ANSWER"]

        if self.fail_mode == "always_ask":
            return AIProviderResult(
                payload={
                    "type": "ask",
                    "question": "你还有什么别的想法吗？",
                    "options": ["继续想想", "就先这样"],
                    "slots": slots,
                },
                provider="mock",
                model_name="mock-kimi-k3.1-pro",
                prompt_tokens=600,
                completion_tokens=120,
                latency_ms=15,
            )

        # Direct wish / explicit confirmation -> immediate draft preserving original words
        explicit_keep = any(kw in latest for kw in ("就这么写", "直接确认", "已经想清楚"))
        if force_draft or explicit_keep or followup_count >= MAX_FOLLOWUPS or followup_count >= 2:
            if explicit_keep and not answer_turn_ids:
                clean_wish = re.sub(r"[，,。]?就这么写.*", "", initial).strip() or initial
                return AIProviderResult(
                    payload={
                        "type": "draft",
                        "analysis": "你的想法已经非常明确，我们直接保留你的原话。",
                        "candidate_wish": clean_wish,
                        "cited_turn_ids": [],
                        "revisit_question_turn_id": None,
                        "slots": {"wanted": clean_wish, "success_signal": None, "must_preserve": None},
                    },
                    provider="mock",
                    model_name="mock-kimi-k3.1-pro",
                    prompt_tokens=500,
                    completion_tokens=110,
                    latency_ms=12,
                )

            candidate = f"明年把这件事真正落到实处：{latest[:60]}" if latest else initial[:60]
            if "看海" in "".join(user_texts) and "妈妈" in "".join(user_texts):
                analysis = "你愿意在当下继续努力，前提是能守住和妈妈约好的时间。"
                candidate = "明年和妈妈去看一次海，这次不再因为加班改期"
            elif answer_turn_ids:
                analysis = f"结合你刚才的回答，你最在意的是「{latest[:30]}」。"
            else:
                analysis = "依据目前你写下的原话，先为你整理出一句可修改的愿望。"

            return AIProviderResult(
                payload={
                    "type": "draft",
                    "analysis": analysis,
                    "candidate_wish": candidate,
                    "cited_turn_ids": answer_turn_ids[-2:],
                    "revisit_question_turn_id": answer_turn_ids[-1] if answer_turn_ids else None,
                    "slots": {
                        "wanted": slots.get("wanted") or initial[:60],
                        "success_signal": latest[:60] if answer_turn_ids else None,
                        "must_preserve": "守住重要的人与时间" if "陪" in "".join(user_texts) or "妈妈" in "".join(user_texts) else None,
                    },
                },
                provider="mock",
                model_name="mock-kimi-k3.1-pro",
                prompt_tokens=900,
                completion_tokens=200,
                latency_ms=18,
            )

        # Follow-up question 1 or 2
        if followup_count == 0:
            if "不知道" in initial:
                q = "今年有哪一件事，你不想明年再经历一次？"
                opts = ["一直加班没时间休息", "答应家人的事又推迟了", "总是犹豫没有开始"]
            elif "工作" in initial or "家人" in initial:
                q = "假如现在的工作能保证周末休息，你还想换吗？"
                opts = ["能保住周末就不换了", "还是想换个更有成长的方向", "我想先搞清楚自己要什么"]
            else:
                q = "到了明年今天，发生什么具体的事会让你觉得这个愿望真的实现了？"
                opts = ["完成一个明确的小里程碑", "和在意的人兑现一次约定", "状态比今年更踏实从容"]
            return AIProviderResult(
                payload={
                    "type": "ask",
                    "question": q,
                    "options": opts,
                    "slots": {"wanted": initial[:60], "success_signal": None, "must_preserve": None},
                },
                provider="mock",
                model_name="mock-kimi-k3.1-pro",
                prompt_tokens=650,
                completion_tokens=140,
                latency_ms=14,
            )

        # Follow-up question 2
        return AIProviderResult(
            payload={
                "type": "ask",
                "question": "为了实现这个愿望，有没有哪样东西是你绝对不愿意牺牲的？",
                "options": ["健康和作息", "陪家人朋友的时间", "内心的踏实感"],
                "slots": {"wanted": slots.get("wanted") or initial[:60], "success_signal": latest[:60], "must_preserve": None},
            },
            provider="mock",
            model_name="mock-kimi-k3.1-pro",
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
            model_name="mock-kimi-k3.1-pro",
            prompt_tokens=300,
            completion_tokens=80,
            latency_ms=10,
        )


class KimiAIGuideProvider:
    """Real Kimi OpenAI-compatible provider with strict timeout and JSON parsing."""

    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg

    def _call_chat(self, messages: list[dict[str, str]]) -> AIProviderResult:
        if not self.cfg.kimi_api_key:
            raise AIProviderError("KIMI_NOT_CONFIGURED", "未配置 KIMI_API_KEY", retryable=False)
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=self.cfg.kimi_timeout_seconds) as client:
                resp = client.post(
                    f"{self.cfg.kimi_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.cfg.kimi_api_key}"},
                    json={
                        "model": self.cfg.kimi_model,
                        "messages": messages,
                        "temperature": 0.4,
                        "response_format": {"type": "json_object"},
                    },
                )
        except httpx.TimeoutException as exc:
            raise AIProviderError("MODEL_TIMEOUT", "AI 服务响应超时", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise AIProviderError("MODEL_HTTP_ERROR", "AI 服务连接异常", retryable=True) from exc

        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code != 200:
            raise AIProviderError(
                f"MODEL_HTTP_{resp.status_code}",
                f"AI 服务返回异常状态 {resp.status_code}",
                retryable=(resp.status_code >= 500 or resp.status_code == 429),
            )
        try:
            body = resp.json()
            content = body["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
            usage = body.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens", 0))
            completion_tokens = int(usage.get("completion_tokens", 0))
        except Exception as exc:
            raise AIProviderError("MODEL_BAD_OUTPUT", "AI 返回格式异常", retryable=False) from exc

        return AIProviderResult(
            payload=parsed,
            provider="kimi",
            model_name=self.cfg.kimi_model,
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
    ) -> AIProviderResult:
        history = [
            {"role": "assistant" if t["role"].startswith("AI_") else "user", "content": f"[turn_id={t['id']}] {strip_pii(t['content'])}"}
            for t in turns
        ]
        instruction = (
            f"当前已追问次数={followup_count}（上限={MAX_FOLLOWUPS}）。"
            f"{'本次必须直接返回 draft，禁止再追问。' if (force_draft or followup_count >= MAX_FOLLOWUPS) else ''}"
            f"当前三项记录={json.dumps(slots, ensure_ascii=False)}"
        )
        messages = [{"role": "system", "content": SYSTEM_PROMPT_GUIDE}, *history, {"role": "user", "content": instruction}]
        return self._call_chat(messages)

    def rewrite_tone(self, *, wish_text: str, target_tone: str) -> AIProviderResult:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT_TONE},
            {"role": "user", "content": f"原愿望：{strip_pii(wish_text)}\n目标语气：{target_tone}"},
        ]
        return self._call_chat(messages)


class AIGuideService:
    """
    Stateful AI guidance coordinator with:
    - Bounded concurrency semaphore (never starves payment endpoints)
    - Commit-before-external-call and post-call seal/deadline guard
    - Strict request_id idempotency & hard cap of 4 follow-ups
    - Graceful fallback to handwritten on timeout/bad output
    """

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
            self.provider = KimiAIGuideProvider(cfg)
        self._sem = threading.BoundedSemaphore(cfg.ai_max_concurrency)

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

    def submit_turn(
        self,
        *,
        user_id: int,
        seat_id: int,
        request_id: str,
        user_input: str = "",
        finish_now: bool = False,
    ) -> dict[str, Any]:
        request_id = request_id.strip()[:64]
        if not request_id:
            raise HTTPException(400, "缺少请求幂等号 request_id")
        user_input = user_input.strip()[:1000]
        if not user_input and not finish_now:
            raise HTTPException(400, "请输入你的想法，或点击「已经想清楚了」")

        now = self.clock.now_utc()
        aad_draft = f"draft:{seat_id}"

        # Step 1 (Short TX): validate seat, write window, idempotency, persist user input BEFORE external call
        with self.pg.transaction("api") as conn:
            seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id or seat["mode"] != "SELF_WRITE" or seat["status"] != "CLAIMED":
                raise HTTPException(403, "无权使用该席位的 AI 引导")
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (seat["experience_id"],)).fetchone()
            assert exp is not None
            if not is_within_write_window(exp["paid_at"], now):
                raise HTTPException(403, "24 小时填写期已结束")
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
                    VALUES (%s, %s, %s, 1, 'AI_GUIDED', 'EDITING', %s, %s)
                    RETURNING *
                    """,
                    (seat_id, exp["id"], user_id, now, now),
                ).fetchone()
                assert draft is not None
            elif draft["status"] != "EDITING":
                raise HTTPException(409, "当前草稿已封存或关闭")

            # Idempotency check by (seat_id, request_id) on AI response turn
            ai_req_key = f"ai:{request_id}"
            existing_ai = conn.execute(
                "SELECT metadata_encrypted FROM ai_turns WHERE seat_id = %s AND request_id = %s",
                (seat_id, ai_req_key),
            ).fetchone()
            if existing_ai is not None:
                meta = self.cipher.decrypt_json(
                    existing_ai["metadata_encrypted"],
                    default={},
                    aad=f"aiturn_meta:{seat_id}:{ai_req_key}",
                )
                return {**meta, "idempotent": True}

            # Load existing turns & persist user turn if not already saved for this request_id
            existing_turns = conn.execute(
                "SELECT * FROM ai_turns WHERE seat_id = %s ORDER BY step_no ASC",
                (seat_id,),
            ).fetchall()
            user_req_key = f"u:{request_id}"
            has_user_turn = any(t["request_id"] == user_req_key for t in existing_turns)

            next_step = (int(existing_turns[-1]["step_no"]) + 1) if existing_turns else 1
            if user_input and not has_user_turn:
                is_initial = not any(t["role"] == "USER_INITIAL" for t in existing_turns)
                u_role = "USER_INITIAL" if is_initial else "USER_ANSWER"
                enc_u = self.cipher.encrypt_text(user_input, aad=f"aiturn:{seat_id}:{next_step}")
                conn.execute(
                    """
                    INSERT INTO ai_turns (
                        seat_id, draft_id, step_no, request_id, role,
                        followup_index, content_encrypted, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (seat_id, draft["id"], next_step, user_req_key, u_role, draft["followup_count"], enc_u, now),
                )
                if is_initial and not draft["original_input_encrypted"]:
                    conn.execute(
                        "UPDATE wish_drafts SET mode = 'AI_GUIDED', original_input_encrypted = %s, current_wish_encrypted = COALESCE(NULLIF(current_wish_encrypted, ''), %s), updated_at = %s WHERE id = %s",
                        (self.cipher.encrypt_text(user_input, aad=aad_draft), self.cipher.encrypt_text(user_input[:500], aad=aad_draft), now, draft["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE wish_drafts SET mode = 'AI_GUIDED', updated_at = %s WHERE id = %s",
                        (now, draft["id"]),
                    )
                existing_turns = conn.execute(
                    "SELECT * FROM ai_turns WHERE seat_id = %s ORDER BY step_no ASC",
                    (seat_id,),
                ).fetchall()

            # Build plain turn list for provider (stripped of PII before external call)
            plain_turns = [
                {
                    "id": int(t["id"]),
                    "step_no": int(t["step_no"]),
                    "role": t["role"],
                    "content": strip_pii(self.cipher.decrypt_text(t["content_encrypted"], aad=f"aiturn:{seat_id}:{t['step_no']}")),
                }
                for t in existing_turns
            ]
            slots = self.cipher.decrypt_json(draft["slots_encrypted"], default={}, aad=aad_draft) or {}
            followup_count = int(draft["followup_count"])
            exp_id = int(exp["id"])
            draft_id = int(draft["id"])
            orig_plain = self.cipher.decrypt_text(draft["original_input_encrypted"], aad=aad_draft) or user_input
            force_draft = bool(finish_now or followup_count >= MAX_FOLLOWUPS)

        # Step 2 (External model call OUTSIDE DB lock, guarded by AI semaphore)
        acquired = self._sem.acquire(timeout=2.0)
        if not acquired:
            return {
                "type": "fallback_handwritten",
                "message": "当前使用人数较多，已为你保留已写内容，你可以直接手写愿望或稍后重试。",
                "preserved_input": orig_plain,
                "can_handwrite": True,
                "followup_count": followup_count,
            }

        provider_res: AIProviderResult | None = None
        last_err: AIProviderError | None = None
        try:
            for attempt in range(1, 3):
                try:
                    provider_res = self.provider.next_step(
                        turns=plain_turns,
                        slots=slots,
                        followup_count=followup_count,
                        force_draft=force_draft,
                    )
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
                    last_err = exc
                    self._record_usage(
                        experience_id=exp_id,
                        seat_id=seat_id,
                        request_id=request_id,
                        provider="kimi" if not self.cfg.mock_mode else "mock",
                        model_name=self.cfg.kimi_model,
                        attempt_no=attempt,
                        success=False,
                        error_code=exc.code,
                    )
                    if not exc.retryable:
                        break
        finally:
            self._sem.release()

        if provider_res is None:
            return {
                "type": "fallback_handwritten",
                "error_code": last_err.code if last_err else "AI_UNAVAILABLE",
                "message": "AI 暂时开小差了，已完整保留你的原话。你可以直接手写或稍后重试，不会扣减追问次数。",
                "preserved_input": orig_plain,
                "can_handwrite": True,
                "followup_count": followup_count,
            }

        # Step 3: Validate model output & write back in short TX (REJECT late output if already sealed!)
        payload = provider_res.payload
        res_type = str(payload.get("type", "")).lower()
        # Server hard guard: if force_draft or already at MAX_FOLLOWUPS, forbid 'ask'!
        if res_type == "ask" and (force_draft or followup_count >= MAX_FOLLOWUPS):
            # Model violated hard cap -> degrade gracefully to draft preserving user's own words
            res_type = "draft"
            payload = {
                "type": "draft",
                "analysis": "已达到本轮梳理上限，为你保留最贴近你原话的表达，可自由修改。",
                "candidate_wish": orig_plain[:200],
                "cited_turn_ids": [],
                "revisit_question_turn_id": None,
                "slots": slots,
            }

        if res_type not in ("ask", "draft"):
            return {
                "type": "fallback_handwritten",
                "error_code": "MODEL_INVALID_TYPE",
                "message": "AI 返回格式异常，已保留你的原话，可直接手写完成。",
                "preserved_input": orig_plain,
                "can_handwrite": True,
                "followup_count": followup_count,
            }

        now2 = self.clock.now_utc()
        valid_answer_ids = {t["id"] for t in plain_turns if t["role"] == "USER_ANSWER"}

        with self.pg.transaction("api") as conn:
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (exp_id,)).fetchone()
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            assert exp is not None and draft is not None
            if draft["status"] != "EDITING" or not is_within_write_window(exp["paid_at"], now2):
                raise HTTPException(409, "愿望已封存或超过填写期限，已拒绝晚到的 AI 结果")

            # Re-check idempotency in case concurrent duplicate arrived
            existing_ai = conn.execute(
                "SELECT metadata_encrypted FROM ai_turns WHERE seat_id = %s AND request_id = %s",
                (seat_id, ai_req_key),
            ).fetchone()
            if existing_ai is not None:
                meta = self.cipher.decrypt_json(
                    existing_ai["metadata_encrypted"],
                    default={},
                    aad=f"aiturn_meta:{seat_id}:{ai_req_key}",
                )
                return {**meta, "idempotent": True}

            max_step_row = conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()
            ai_step = int(max_step_row["m"]) + 1
            new_slots = payload.get("slots") if isinstance(payload.get("slots"), dict) else slots

            if res_type == "ask":
                question = str(payload.get("question", "")).strip()[:300]
                if not question:
                    return {
                        "type": "fallback_handwritten",
                        "error_code": "EMPTY_QUESTION",
                        "message": "AI 未生成有效问题，已保留你的原话，可直接手写。",
                        "preserved_input": orig_plain,
                        "can_handwrite": True,
                        "followup_count": int(draft["followup_count"]),
                    }
                options = [str(o).strip()[:60] for o in (payload.get("options") or []) if str(o).strip()][:4]
                new_followups = int(draft["followup_count"]) + 1
                response_obj = {
                    "type": "ask",
                    "question": question,
                    "options": options,
                    "followup_count": new_followups,
                    "max_followups": MAX_FOLLOWUPS,
                    "can_finish_now": True,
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
                        self.cipher.encrypt_text(question, aad=f"aiturn:{seat_id}:{ai_step}"),
                        self.cipher.encrypt_json(options, aad=f"aiturn_opt:{seat_id}:{ai_step}"),
                        self.cipher.encrypt_json(response_obj, aad=f"aiturn_meta:{seat_id}:{ai_req_key}"),
                        now2,
                    ),
                )
                conn.execute(
                    """
                    UPDATE wish_drafts
                    SET followup_count = %s, slots_encrypted = %s, updated_at = %s
                    WHERE id = %s
                    """,
                    (new_followups, self.cipher.encrypt_json(new_slots, aad=aad_draft), now2, draft_id),
                )
                return response_obj

            # res_type == 'draft'
            analysis = str(payload.get("analysis", "")).strip()[:400]
            candidate = str(payload.get("candidate_wish", "")).strip()[:500] or orig_plain[:500]
            raw_cited = payload.get("cited_turn_ids") or []
            cited_ids = [int(x) for x in raw_cited if isinstance(x, int) and x in valid_answer_ids]
            revisit_tid = payload.get("revisit_question_turn_id")
            if not (isinstance(revisit_tid, int) and revisit_tid in valid_answer_ids):
                revisit_tid = max(valid_answer_ids) if valid_answer_ids else None
            if not valid_answer_ids:
                # No Q&A turns happened -> never fabricate citations or revisit question!
                cited_ids = []
                revisit_tid = None

            response_obj = {
                "type": "draft",
                "analysis": analysis,
                "candidate_wish": candidate,
                "original_input": orig_plain,
                "cited_turn_ids": cited_ids,
                "revisit_question_turn_id": revisit_tid,
                "followup_count": int(draft["followup_count"]),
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
                    self.cipher.encrypt_text(candidate, aad=f"aiturn:{seat_id}:{ai_step}"),
                    self.cipher.encrypt_json(response_obj, aad=f"aiturn_meta:{seat_id}:{ai_req_key}"),
                    now2,
                ),
            )
            conn.execute(
                """
                UPDATE wish_drafts
                SET ai_analysis_encrypted = %s,
                    ai_candidate_encrypted = %s,
                    current_wish_encrypted = %s,
                    ai_cited_turn_ids = %s::jsonb,
                    revisit_question_turn_id = %s,
                    slots_encrypted = %s,
                    ai_finished = TRUE,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    self.cipher.encrypt_text(analysis, aad=aad_draft),
                    self.cipher.encrypt_text(candidate, aad=aad_draft),
                    self.cipher.encrypt_text(candidate, aad=aad_draft),
                    json.dumps(cited_ids),
                    revisit_tid,
                    self.cipher.encrypt_json(new_slots, aad=aad_draft),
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
    ) -> dict[str, Any]:
        """PRD §3: optional single tone rewrite without overwriting original input."""
        if target_tone not in ("gentle", "firm", "concise"):
            raise HTTPException(400, "语气选项仅支持 gentle / firm / concise")
        now = self.clock.now_utc()
        aad_draft = f"draft:{seat_id}"

        with self.pg.transaction("api") as conn:
            seat = conn.execute("SELECT * FROM seats WHERE id = %s", (seat_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id:
                raise HTTPException(403, "无权操作该席位")
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (seat["experience_id"],)).fetchone()
            assert exp is not None
            if not is_within_write_window(exp["paid_at"], now):
                raise HTTPException(403, "24 小时填写期已结束")
            draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
            if draft is None or draft["status"] != "EDITING":
                raise HTTPException(409, "愿望已封存或未开始填写")
            if draft["tone_switch_used"]:
                raise HTTPException(409, "换语气仅支持使用一次，你可以直接手动修改愿望")
            current_wish = self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=aad_draft).strip()
            if not current_wish:
                raise HTTPException(400, "当前愿望为空，无法换语气")
            exp_id = int(exp["id"])
            draft_id = int(draft["id"])

        try:
            res = self.provider.rewrite_tone(wish_text=strip_pii(current_wish), target_tone=target_tone)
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
            self._record_usage(
                experience_id=exp_id,
                seat_id=seat_id,
                request_id=request_id,
                provider="kimi" if not self.cfg.mock_mode else "mock",
                model_name=self.cfg.kimi_model,
                attempt_no=1,
                success=False,
                error_code=exc.code,
            )
            raise HTTPException(502, "换语气暂时不可用，已保留原愿望，你可直接手改") from exc

        rewritten = str(res.payload.get("candidate_wish", "")).strip()[:500] or current_wish
        now2 = self.clock.now_utc()
        with self.pg.transaction("api") as conn:
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            if draft is None or draft["status"] != "EDITING":
                raise HTTPException(409, "愿望已封存，已拒绝晚到的改写结果")
            if draft["tone_switch_used"]:
                raise HTTPException(409, "换语气仅支持使用一次")
            conn.execute(
                """
                UPDATE wish_drafts
                SET ai_candidate_encrypted = %s,
                    current_wish_encrypted = %s,
                    tone_switch_used = TRUE,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    self.cipher.encrypt_text(rewritten, aad=aad_draft),
                    self.cipher.encrypt_text(rewritten, aad=aad_draft),
                    now2,
                    draft_id,
                ),
            )
        return {"candidate_wish": rewritten, "tone_switch_used": True}
