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
from .config import KIMI_CN_BASE, HopeSettings
from .crypto import FieldCipher
from .experiences import _draft_aad, invalidate_active_shares_in_tx
from .pg import PgDatabase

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
# Spend caps, not a directive to finish the customer's wish.
MAX_GUIDE_ATTEMPTS = 10
MAX_TONE_ATTEMPTS = 2
MAX_COMPLETION_TOKENS = 1024
MAX_HISTORY_TURNS = 8
MAX_HISTORY_TURN_CHARS = 600
ALLOWED_SLOT_KEYS = ("wanted", "success_signal", "must_preserve")

INPUT_MICRO_YUAN_PER_TOKEN = 13
OUTPUT_MICRO_YUAN_PER_TOKEN = 68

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
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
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
    ) -> AIProviderResult:
        self.call_count += 1
        if self.fail_mode == "timeout":
            raise AIProviderError("MODEL_TIMEOUT", "模型响应超时", retryable=True)
        if self.fail_mode == "bad_json":
            raise AIProviderError("MODEL_BAD_OUTPUT", "模型输出格式无效", retryable=False, prompt_tokens=400, completion_tokens=50)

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
    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg

    def _call_chat(self, messages: list[dict[str, str]]) -> AIProviderResult:
        if self.cfg.mock_mode or self.cfg.kimi_base_url != KIMI_CN_BASE:
            raise AIProviderError("MODEL_DESTINATION_BLOCKED", "AI 服务连接配置待核实", retryable=False)
        if not self.cfg.kimi_api_key:
            raise AIProviderError("KIMI_NOT_CONFIGURED", "未配置 KIMI_API_KEY", retryable=False)
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=self.cfg.kimi_timeout_seconds, follow_redirects=False, trust_env=False) as client:
                resp = client.post(
                    f"{self.cfg.kimi_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.cfg.kimi_api_key}"},
                    json={
                        "model": self.cfg.kimi_model,
                        "messages": messages,
                        # Current Kimi Chat Completions contract (max_tokens is deprecated).
                        "max_completion_tokens": MAX_COMPLETION_TOKENS,
                        **({"reasoning_effort": "low"} if self.cfg.kimi_model.startswith("kimi-k3") else
                           {"temperature": 0.4}),
                        "response_format": {"type": "json_object"},
                    },
                )
        except httpx.TimeoutException as exc:
            raise AIProviderError("MODEL_TIMEOUT", "AI 服务响应超时", retryable=True, latency_ms=int((time.monotonic() - t0) * 1000)) from exc
        except httpx.HTTPError as exc:
            raise AIProviderError("MODEL_HTTP_ERROR", "AI 服务连接异常", retryable=True, latency_ms=int((time.monotonic() - t0) * 1000)) from exc

        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code != 200:
            raise AIProviderError(
                f"MODEL_HTTP_{resp.status_code}",
                f"AI 服务返回异常状态 {resp.status_code}",
                retryable=(resp.status_code >= 500 or resp.status_code == 429),
                latency_ms=latency_ms,
            )

        # Fix I07: extract billable usage tokens BEFORE parsing JSON content so malformed JSON still logs actual usage!
        prompt_tokens = 0
        completion_tokens = 0
        try:
            body = resp.json()
            usage = body.get("usage") or {}
            prompt_tokens = int(usage.get("prompt_tokens", 0))
            completion_tokens = int(usage.get("completion_tokens", 0))
            choice = body["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise ValueError("incomplete completion")
            content = choice["message"]["content"]
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise ValueError("not dict")
        except Exception as exc:
            raise AIProviderError(
                "MODEL_BAD_OUTPUT",
                "AI 返回格式异常",
                retryable=False,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
            ) from exc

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
            {"role": "assistant" if t["role"].startswith("AI_") else "user", "content": f"[turn_id={t['id']}] {strip_pii(t['content'])[:MAX_HISTORY_TURN_CHARS]}"}
            for t in turns
        ]
        safe_slots = sanitize_slots(slots)
        instruction = (
            f"中间较早的对话可能已省略，只引用你看得到的回答编号。当前已追问次数={followup_count}（上限={MAX_FOLLOWUPS}）。"
            f"{'本次必须直接返回 draft，禁止再追问。' if (force_draft or followup_count >= MAX_FOLLOWUPS) else ''}"
            f"当前三项记录={json.dumps(safe_slots, ensure_ascii=False)}"
        )
        messages = [{"role": "system", "content": SYSTEM_PROMPT_GUIDE}, *history, {"role": "user", "content": instruction}]
        return self._call_chat(messages)

    def rewrite_tone(self, *, wish_text: str, target_tone: str) -> AIProviderResult:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT_TONE},
            {"role": "user", "content": f"原愿望：{strip_pii(wish_text)}\n目标语气：{target_tone}"},
        ]
        return self._call_chat(messages)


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
            if v is not None:
                model_text(v, 160)
    if payload["type"] == "ask":
        result["question"] = model_text(payload.get("question"), 300)
        options = payload.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 3:
            raise ValueError("invalid model options")
        result["options"] = [model_text(option, 60) for option in options]
    else:
        result["analysis"] = model_text(payload["analysis"], 400) if payload.get("analysis") is not None else ""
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
    """
    Fixes B08, B09, I02, I07:
    - Captures expected_draft_version & step_no BEFORE calling provider; rejects stale late writes!
    - Changing wish text via AI draft or tone rewrite bumps draft_version AND invalidates active shares/responses!
    - Enforces ai_finished budget cap so completed seats can't repeatedly call the LLM!
    - Every fallback exit re-checks DB seal status so sealed text is NEVER returned on error!
    - Tone rewrite enforces write-window AFTER call, uses shared semaphore, and supports request_id idempotency!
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

    def _reserve_attempt(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_version: int,
        expected_step: int, operation: str, token: str, retry: bool = False,
    ) -> str | None:
        """Lock order is seat -> draft -> seat budget -> day budget; no network inside the transaction."""
        with self.pg.transaction("api") as conn:
            seat = conn.execute("SELECT * FROM seats WHERE id = %s FOR UPDATE", (seat_id,)).fetchone()
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id or seat["status"] != "CLAIMED" or seat["mode"] != "SELF_WRITE":
                raise HTTPException(403, "无权操作该席位")
            exp = conn.execute("SELECT paid_at FROM experiences WHERE id = %s", (seat["experience_id"],)).fetchone()
            step = conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"]
            now = self.clock.now_utc()
            if (
                draft is None or draft["status"] != "EDITING" or draft["draft_version"] != expected_version
                or step != expected_step or not exp or not is_within_write_window(exp["paid_at"], now)
                or (operation == "guide" and draft["ai_finished"])
                or (operation == "tone" and draft["tone_switch_used"])
            ):
                raise HTTPException(409, "草稿已更新、封存或过期，未调用 AI")
            conn.execute("INSERT INTO ai_seat_budgets (seat_id) VALUES (%s) ON CONFLICT DO NOTHING", (seat_id,))
            budget = conn.execute("SELECT * FROM ai_seat_budgets WHERE seat_id = %s FOR UPDATE", (seat_id,)).fetchone()
            if retry:
                if budget["lease_token"] != token or budget["lease_until"] is None or budget["lease_until"] <= now:
                    return "AI_BUSY"
            elif budget["lease_until"] is not None and budget["lease_until"] > now:
                return "AI_BUSY"
            per_seat_limit = MAX_GUIDE_ATTEMPTS if operation == "guide" else MAX_TONE_ATTEMPTS
            if budget[f"{operation}_attempts"] >= per_seat_limit:
                return "AI_SEAT_BUDGET"
            day_limit = self.cfg.ai_day_attempt_budget
            if day_limit <= 0:
                return "AI_DAILY_BUDGET"
            reserved = conn.execute(
                """
                INSERT INTO ai_daily_budgets (budget_date, attempts) VALUES (%s, 1)
                ON CONFLICT (budget_date) DO UPDATE SET attempts = ai_daily_budgets.attempts + 1
                WHERE ai_daily_budgets.attempts < %s
                RETURNING attempts
                """,
                (now.astimezone(BJ_TZ).date(), day_limit),
            ).fetchone()
            if reserved is None:
                return "AI_DAILY_BUDGET"
            conn.execute(
                """
                UPDATE ai_seat_budgets
                SET guide_attempts = guide_attempts + %s, tone_attempts = tone_attempts + %s,
                    lease_token = %s, lease_until = %s
                WHERE seat_id = %s
                """,
                (int(operation == "guide"), int(operation == "tone"), token,
                 now + timedelta(seconds=4 * self.cfg.kimi_timeout_seconds + 15), seat_id),
            )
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

    def _safe_fallback_response(
        self,
        *,
        seat_id: int,
        orig_plain: str,
        followup_count: int,
        expected_draft_version: int,
        error_code: str,
        message: str,
        conn: Any = None,
    ) -> dict[str, Any]:
        """
        Fixes B09, I04 & I06:
        - Reuses active DB connection if provided (zero nested pool checkout!).
        - Re-verifies BOTH not sealed AND still within 24h write window before returning preserved_input!
        """
        now_chk = self.clock.now_utc()

        def _check(c: Any) -> str:
            if c.execute("SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone():
                raise HTTPException(409, "愿望已封存，不可再查看原稿或继续 AI 引导")
            dr = c.execute("SELECT status, experience_id, draft_version, current_wish_encrypted FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
            if dr is not None:
                if dr["status"] != "EDITING" or int(dr["draft_version"]) != expected_draft_version:
                    raise HTTPException(409, "愿望草稿已封存或过期")
                exp_row = c.execute("SELECT paid_at FROM experiences WHERE id = %s", (dr["experience_id"],)).fetchone()
                if exp_row is None or not is_within_write_window(exp_row["paid_at"], now_chk):
                    raise HTTPException(403, "24 小时填写期已结束，无法继续查看或编辑草稿")
            else:
                seat_row = c.execute("SELECT experience_id FROM seats WHERE id = %s", (seat_id,)).fetchone()
                if seat_row:
                    exp_row = c.execute("SELECT paid_at FROM experiences WHERE id = %s", (seat_row["experience_id"],)).fetchone()
                    if exp_row is None or not is_within_write_window(exp_row["paid_at"], now_chk):
                        raise HTTPException(403, "24 小时填写期已结束")

            if dr is None:
                raise HTTPException(409, "草稿已变更，请重新打开")
            return self.cipher.decrypt_text(dr["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish"))

        if conn is not None:
            current_wish = _check(conn)
        else:
            with self.pg.transaction("api") as c:
                current_wish = _check(c)

        return {
            "type": "fallback_handwritten",
            "error_code": error_code,
            "message": message,
            "preserved_input": orig_plain,
            "current_wish": current_wish,
            "draft_version": expected_draft_version,
            "can_handwrite": True,
            "followup_count": followup_count,
        }

    def submit_turn(
        self,
        *,
        user_id: int,
        seat_id: int,
        request_id: str,
        user_input: str = "",
        finish_now: bool = False,
        observed_draft_version: int | None = None,
    ) -> dict[str, Any]:
        request_id = request_id.strip()[:64]
        if not request_id:
            raise HTTPException(400, "缺少请求幂等号 request_id")
        user_input = user_input.strip()[:1000]
        if not user_input and not finish_now:
            raise HTTPException(400, "请输入你的想法，或点击「已经想清楚了」")

        now = self.clock.now_utc()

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

            ai_req_key = f"ai:{request_id}"
            existing_ai = conn.execute(
                "SELECT metadata_encrypted FROM ai_turns WHERE seat_id = %s AND request_id = %s",
                (seat_id, ai_req_key),
            ).fetchone()
            if existing_ai is not None:
                meta = self.cipher.decrypt_json(
                    existing_ai["metadata_encrypted"],
                    default={},
                    aad=f"ai_turns:{seat_id}:{ai_req_key}:meta",
                )
                return {**meta, "idempotent": True}

            if observed_draft_version is not None and int(draft["draft_version"]) != observed_draft_version:
                raise HTTPException(409, "草稿已更新，请重新查看最新内容后使用 AI")

            # Fix I07: bounded per-seat AI budget — once draft is generated, disallow further submit_turn billing!
            if draft["ai_finished"]:
                raise HTTPException(409, "本席位 AI 梳理已完成，你可以直接手改愿望、使用一次换语气或确认封存")

            pending = conn.execute("SELECT lease_until FROM ai_seat_budgets WHERE seat_id = %s", (seat_id,)).fetchone()
            if pending is not None and pending["lease_until"] is not None and pending["lease_until"] > self.clock.now_utc():
                # A different arrival cannot invalidate the first request simply by inserting a new turn.
                # Retry the same input after the in-flight turn without silently saving it as a new answer.
                raise HTTPException(409, "上一次 AI 梳理还在进行，请稍后重试，或直接手写")
            initial_turn = conn.execute(
                "SELECT * FROM ai_turns WHERE seat_id = %s AND role = 'USER_INITIAL' ORDER BY step_no LIMIT 1",
                (seat_id,),
            ).fetchone()
            user_req_key = f"u:{request_id}"
            has_user_turn = conn.execute(
                "SELECT 1 FROM ai_turns WHERE seat_id = %s AND request_id = %s", (seat_id, user_req_key),
            ).fetchone() is not None
            latest = conn.execute(
                "SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,),
            ).fetchone()["m"]

            if user_input and not has_user_turn:
                next_step = latest + 1
                latest = next_step
                is_initial = initial_turn is None
                u_role = "USER_INITIAL" if is_initial else "USER_ANSWER"
                enc_u = self.cipher.encrypt_text(user_input, aad=f"ai_turns:{seat_id}:{next_step}:content")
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
            recent = conn.execute(
                """
                SELECT * FROM ai_turns WHERE seat_id = %s AND step_no <> %s
                ORDER BY step_no DESC LIMIT %s
                """,
                (seat_id, initial_turn["step_no"] if initial_turn else 0, MAX_HISTORY_TURNS - int(initial_turn is not None)),
            ).fetchall()
            existing_turns = ([initial_turn] if initial_turn else []) + list(reversed(recent))
            plain_turns = [
                {
                    "id": int(t["id"]),
                    "step_no": int(t["step_no"]),
                    "role": t["role"],
                    "content": strip_pii(self.cipher.decrypt_text(t["content_encrypted"], aad=f"ai_turns:{seat_id}:{t['step_no']}:content"))[:MAX_HISTORY_TURN_CHARS],
                }
                for t in existing_turns
            ]
            slots = sanitize_slots(self.cipher.decrypt_json(draft["slots_encrypted"], default={}, aad=_draft_aad(seat_id, "slots")))
            followup_count = int(draft["followup_count"])
            expected_draft_version = int(draft["draft_version"])
            expected_max_step = latest
            exp_id = int(exp["id"])
            draft_id = int(draft["id"])
            orig_plain = self.cipher.decrypt_text(draft["original_input_encrypted"], aad=_draft_aad(seat_id, "original_input")) or user_input
            force_draft = bool(finish_now or followup_count >= MAX_FOLLOWUPS)

        acquired = self._sem.acquire(timeout=2.0)
        if not acquired:
            return self._safe_fallback_response(
                seat_id=seat_id,
                orig_plain=orig_plain,
                followup_count=followup_count,
                expected_draft_version=expected_draft_version,
                error_code="AI_BUSY",
                message="当前使用人数较多，已为你保留已写内容，你可以直接手写愿望或稍后重试。",
            )

        token = secrets.token_hex(16)
        try:
            return self._complete_guide(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_draft_version=expected_draft_version,
                expected_max_step=expected_max_step, exp_id=exp_id, request_id=request_id, ai_req_key=ai_req_key,
                plain_turns=plain_turns, slots=slots, followup_count=followup_count, orig_plain=orig_plain,
                force_draft=force_draft, token=token,
            )
        finally:
            self._sem.release()
            self._release_lease(seat_id, token)

    def _complete_guide(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_draft_version: int,
        expected_max_step: int, exp_id: int, request_id: str, ai_req_key: str, plain_turns: list[dict[str, Any]],
        slots: dict[str, Any], followup_count: int, orig_plain: str, force_draft: bool, token: str,
    ) -> dict[str, Any]:
        provider_res: AIProviderResult | None = None
        last_err: AIProviderError | None = None
        valid_answer_ids = {t["id"] for t in plain_turns if t["role"] == "USER_ANSWER"}
        for attempt in range(1, 3):
            unavailable = self._reserve_attempt(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_version=expected_draft_version,
                expected_step=expected_max_step, operation="guide", token=token, retry=(attempt > 1),
            )
            if unavailable:
                last_err = AIProviderError(unavailable, "暂不能继续 AI 梳理", retryable=False)
                break
            try:
                provider_res = self.provider.next_step(
                    turns=plain_turns,
                    slots=slots,
                    followup_count=followup_count,
                    force_draft=force_draft,
                )
                try:
                    provider_res.payload = validate_guide_payload(provider_res.payload, valid_answer_ids)
                except (ValueError, TypeError) as err:
                    raise AIProviderError(
                        "MODEL_BAD_OUTPUT", "AI 返回格式异常", retryable=False,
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
                self._record_usage(
                    experience_id=exp_id,
                    seat_id=seat_id,
                    request_id=request_id,
                    provider="kimi" if not self.cfg.mock_mode else "mock",
                    model_name=self.cfg.kimi_model,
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
                seat_id=seat_id,
                orig_plain=orig_plain,
                followup_count=followup_count,
                expected_draft_version=expected_draft_version,
                error_code=last_err.code if last_err else "AI_UNAVAILABLE",
                message=(
                    "暂不能继续 AI 梳理，你已写下的内容仍在，可以按自己的想法继续手写，不会自动封存。"
                    if last_err and last_err.code.startswith("AI_") else
                    "AI 暂时无法整理这次回答，你已写下的内容仍在，可以继续手写或稍后再试。"
                ),
            )

        payload = provider_res.payload
        res_type = payload["type"]
        if res_type == "ask" and (force_draft or followup_count >= MAX_FOLLOWUPS):
            res_type = "draft"
            payload = {
                "type": "draft",
                "analysis": "已达到本轮梳理上限，为你保留最贴近你原话的表达，可自由修改。",
                "candidate_wish": orig_plain[:200],
                "cited_turn_ids": [],
                "revisit_question_turn_id": None,
                "slots": slots,
            }

        now2 = self.clock.now_utc()

        with self.pg.transaction("api") as conn:
            conn.execute("SELECT id FROM seats WHERE id = %s FOR UPDATE", (seat_id,))
            self._require_fencing_token(conn, seat_id, token)
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (exp_id,)).fetchone()
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            assert exp is not None and draft is not None
            if draft["status"] != "EDITING" or not is_within_write_window(exp["paid_at"], now2):
                raise HTTPException(409, "愿望已封存或超过填写期限，已拒绝晚到的 AI 结果")

            existing_ai = conn.execute(
                "SELECT metadata_encrypted FROM ai_turns WHERE seat_id = %s AND request_id = %s",
                (seat_id, ai_req_key),
            ).fetchone()
            if existing_ai is not None:
                meta = self.cipher.decrypt_json(
                    existing_ai["metadata_encrypted"],
                    default={},
                    aad=f"ai_turns:{seat_id}:{ai_req_key}:meta",
                )
                return {**meta, "idempotent": True}

            # Fix B08: Reject stale late AI result if draft was modified or another step completed concurrently!
            cur_max_step = int(conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"])
            if int(draft["draft_version"]) != expected_draft_version or cur_max_step != expected_max_step or draft["ai_finished"]:
                raise HTTPException(409, "草稿已更新或有更新的对话步骤，已丢弃过期 AI 结果，未覆盖你的内容")

            ai_step = cur_max_step + 1
            new_slots = sanitize_slots(payload.get("slots")) if isinstance(payload.get("slots"), dict) else slots

            if res_type == "ask":
                question = payload["question"]
                options = payload["options"]
                new_followups = int(draft["followup_count"]) + 1
                response_obj = {
                    "type": "ask",
                    "question": question,
                    "draft_version": expected_draft_version,
                    "current_wish": self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")),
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
                        self.cipher.encrypt_text(question, aad=f"ai_turns:{seat_id}:{ai_step}:content"),
                        self.cipher.encrypt_json(options, aad=f"ai_turns:{seat_id}:{ai_step}:options"),
                        self.cipher.encrypt_json(response_obj, aad=f"ai_turns:{seat_id}:{ai_req_key}:meta"),
                        now2,
                    ),
                )
                conn.execute(
                    "UPDATE wish_drafts SET followup_count = %s, slots_encrypted = %s, updated_at = %s WHERE id = %s",
                    (new_followups, self.cipher.encrypt_json(new_slots, aad=_draft_aad(seat_id, "slots")), now2, draft_id),
                )
                return response_obj

            # res_type == 'draft'
            analysis = payload["analysis"]
            candidate = payload["candidate_wish"]
            cited_ids = payload["cited_turn_ids"]
            revisit_tid = payload["revisit_question_turn_id"]

            # Fix B08: if candidate changes current_wish, bump draft_version & invalidate active shares/responses!
            prev_wish = self.cipher.decrypt_text(draft["current_wish_encrypted"], aad=_draft_aad(seat_id, "current_wish")).strip()
            wish_changed = candidate != prev_wish
            new_draft_version = int(draft["draft_version"]) + (1 if wish_changed else 0)
            if wish_changed:
                invalidate_active_shares_in_tx(conn, seat_id=seat_id, reason="AI_DRAFT_UPDATED", now=now2)

            response_obj = {
                "type": "draft",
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
                    self.cipher.encrypt_json(response_obj, aad=f"ai_turns:{seat_id}:{ai_req_key}:meta"),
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
                    ai_finished = TRUE,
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
    ) -> dict[str, Any]:
        """
        Fixes B08 & I07:
        - Enforces request_id idempotency, shared AI concurrency semaphore,
          expected_draft_version check, post-call write-window check, AND invalidates active shares when text changes!
        """
        if target_tone not in ("gentle", "firm", "concise"):
            raise HTTPException(400, "语气选项仅支持 gentle / firm / concise")
        request_id = request_id.strip()[:64]
        if not request_id:
            raise HTTPException(400, "缺少请求幂等号 request_id")
        now = self.clock.now_utc()
        tone_req_key = f"tone:{request_id}"

        with self.pg.transaction("api") as conn:
            seat = conn.execute("SELECT * FROM seats WHERE id = %s", (seat_id,)).fetchone()
            if seat is None or seat["holder_user_id"] != user_id:
                raise HTTPException(403, "无权操作该席位")
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (seat["experience_id"],)).fetchone()
            assert exp is not None
            if not is_within_write_window(exp["paid_at"], now):
                raise HTTPException(403, "24 小时填写期已结束")

            existing_tone = conn.execute(
                "SELECT metadata_encrypted FROM ai_turns WHERE seat_id = %s AND request_id = %s",
                (seat_id, tone_req_key),
            ).fetchone()
            if existing_tone is not None:
                if conn.execute("SELECT 1 FROM sealed_wishes WHERE seat_id = %s", (seat_id,)).fetchone():
                    raise HTTPException(409, "愿望已封存")
                meta = self.cipher.decrypt_json(existing_tone["metadata_encrypted"], default={}, aad=f"ai_turns:{seat_id}:{tone_req_key}:meta")
                return {**meta, "idempotent": True}

            draft = conn.execute("SELECT * FROM wish_drafts WHERE seat_id = %s", (seat_id,)).fetchone()
            if draft is None or draft["status"] != "EDITING":
                raise HTTPException(409, "愿望已封存或未开始填写")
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

        if not self._sem.acquire(timeout=2.0):
            raise HTTPException(503, "AI 服务繁忙，已保留原愿望，你可直接手改")
        token = secrets.token_hex(16)
        try:
            return self._complete_tone(
                seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_draft_version=expected_draft_version,
                expected_step=expected_step, exp_id=exp_id, request_id=request_id, tone_req_key=tone_req_key,
                current_wish=current_wish, target_tone=target_tone, token=token,
            )
        finally:
            self._sem.release()
            self._release_lease(seat_id, token)

    def _complete_tone(
        self, *, seat_id: int, user_id: int, draft_id: int, expected_draft_version: int,
        expected_step: int, exp_id: int, request_id: str, tone_req_key: str,
        current_wish: str, target_tone: str, token: str,
    ) -> dict[str, Any]:
        unavailable = self._reserve_attempt(
            seat_id=seat_id, user_id=user_id, draft_id=draft_id, expected_version=expected_draft_version,
            expected_step=expected_step, operation="tone", token=token,
        )
        if unavailable:
            raise HTTPException(503, "暂不能换语气，已保留原愿望，你可继续手改")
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
            self._record_usage(
                experience_id=exp_id,
                seat_id=seat_id,
                request_id=request_id,
                provider="kimi" if not self.cfg.mock_mode else "mock",
                model_name=self.cfg.kimi_model,
                attempt_no=1,
                success=False,
                prompt_tokens=exc.prompt_tokens,
                completion_tokens=exc.completion_tokens,
                latency_ms=exc.latency_ms,
                error_code=exc.code,
            )
            raise HTTPException(502, "换语气暂时不可用，已保留原愿望，你可直接手改") from exc
        now2 = self.clock.now_utc()
        with self.pg.transaction("api") as conn:
            conn.execute("SELECT id FROM seats WHERE id = %s FOR UPDATE", (seat_id,))
            self._require_fencing_token(conn, seat_id, token)
            exp = conn.execute("SELECT * FROM experiences WHERE id = %s", (exp_id,)).fetchone()
            draft = conn.execute("SELECT * FROM wish_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
            assert exp is not None
            # Fix B08: re-check write deadline, EDITING status, AND draft_version AFTER external call!
            if draft is None or draft["status"] != "EDITING" or not is_within_write_window(exp["paid_at"], now2):
                raise HTTPException(409, "愿望已封存或已超过 24 小时填写截止，已拒绝晚到的改写结果")
            if int(draft["draft_version"]) != expected_draft_version:
                raise HTTPException(409, "原草稿已被修改，已丢弃过期改写结果，未覆盖你的内容")
            if draft["tone_switch_used"]:
                raise HTTPException(409, "换语气仅支持使用一次")

            changed = rewritten != current_wish
            new_version = int(draft["draft_version"]) + (1 if changed else 0)
            if changed:
                invalidate_active_shares_in_tx(conn, seat_id=seat_id, reason="TONE_REWRITTEN", now=now2)

            next_step = int(conn.execute("SELECT COALESCE(MAX(step_no), 0) AS m FROM ai_turns WHERE seat_id = %s", (seat_id,)).fetchone()["m"]) + 1
            out = {"candidate_wish": rewritten, "tone_switch_used": True, "draft_version": new_version, "idempotent": False}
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
                    self.cipher.encrypt_json(out, aad=f"ai_turns:{seat_id}:{tone_req_key}:meta"),
                    now2,
                ),
            )
            conn.execute(
                """
                UPDATE wish_drafts
                SET draft_version = %s,
                    ai_candidate_encrypted = %s,
                    current_wish_encrypted = %s,
                    tone_switch_used = TRUE,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    new_version,
                    self.cipher.encrypt_text(rewritten, aad=_draft_aad(seat_id, "ai_candidate")),
                    self.cipher.encrypt_text(rewritten, aad=_draft_aad(seat_id, "current_wish")),
                    now2,
                    draft_id,
                ),
            )
        return out
