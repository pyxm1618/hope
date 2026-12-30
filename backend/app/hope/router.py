from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
import hmac
import hashlib
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal
from urllib.parse import parse_qsl, quote, urlsplit

import anyio
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import Field
from .request_text import DatabaseTextModel as BaseModel

from ..wechat_auth import AuthError, verify_token
from ..wechat_pay import WeChatPayError, WeChatPayGateway
from .admin import (
    create_promo_batch,
    disable_promo_code,
    export_promo_batch_zip,
    get_daily_reconciliation,
    get_cash_flow,
    get_financial_review_queue,
    get_funnel_metrics,
    get_vendor_dashboard,
)
from .ai_capacity import CapacityChange, capacity_report
from .admin_session import ADMIN_API, AdminSessions
from .ai_dispatch import AIDispatch
from .ai_guide import AIGuideProvider, AIGuideService, DeepSeekAIGuideProvider
from .wechat_reminder import WechatReminders
from . import wechat_once, codes_ops
from .codes_router import activation_return, remember_activation, register_codes
from .auth import (
    h5_oauth_cookie_name,
    H5_SESSION_COOKIE,
    SECURITY_HEADERS,
    activate_vendor_code,
    build_oauth_redirect,
    exchange_wechat_oauth_code,
    issue_h5_session_cookie,
    h5_session_cookie_name,
    issue_promo_entitlement_for_scan,
    require_h5_user,
    resolve_or_create_user,
    set_secure_cookie,
    stall_scan_destination,
    validate_return_path,
)
from .cards import JsapiTicketCache, JsapiTicketError, build_jssdk_signature, render_commemorative_ticket_png, render_compact_qr_png, render_return_qr_png, render_share_card_qr_png
from .clock import Clock, claim_write_days, is_within_write_window
from .code_inventory_facts import sellable_code_sql
from .config import HopeSettings, load_hope_settings, validate_hope_settings
from .experiences import (
    confirm_claim_invite,
    confirm_seal_wish,
    create_self_write_invite,
    delete_own_private_content,
    get_or_init_draft,
    list_my_wishes,
    list_sent_seats,
    open_experience_items,
    read_letter,
    open_my_wish,
    preview_self_write_invite,
    restart_wish_topic,
    previous_question,
    save_wish_draft,
    save_unsent_input,
    edit_invitation_draft,
    save_reply,
    submit_content_report,
)
from . import agreements
from .http_privacy import WECHAT_SDK, browser_policy, request_finished
from .orders import purchase_history, buyer_checkout_view, prepare_existing_order, verify_legacy_paid_order, retry_failed_close_review, confirm_payment_from_wx_payload, create_order, get_checkout_quote, recover_checkout_intent, sync_order_with_wechat
from .pg import PgDatabase
from .profit_sharing import (
    complete_manual_offline_refund, authorize_closed_refund_followup, recheck_original_split,
    handle_refund_notify_resource,
    reconcile_refund_now,
    resume_original_refund,
    recheck_exhausted_residual_unfreeze,
    review_appeal_and_decide,
    submit_after_sales_appeal,
)
from .sms import SmsProvider, SmsReminderService

logger = logging.getLogger("hope.router")
STATIC_DIR = Path(__file__).resolve().parent / "static"
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,96}$")
MAX_WEBHOOK_BODY_BYTES = 256 * 1024


# ---------------- Pydantic Request Models ----------------

class ActivationHandoffReq(BaseModel):
    terms_version: str = ""
    agreed: bool = Field(default=False, strict=True)
    token: str = Field(min_length=8, max_length=96)



class WechatReminderChoice(BaseModel):
    once_on_unlock_day: bool = Field(strict=True)


class CreateOrderReq(BaseModel):
    quote_day: str = ""
    terms_version: str | None = None
    displayed_terms_version: str | None = None
    seat_count: int = Field(ge=1, le=501, strict=True)
    gift_only: bool = Field(default=False, strict=True)
    unlock_date: str
    checkout_intent: str = Field(min_length=4, max_length=64)
    return_entry_saved: bool = Field(default=False, strict=True)
    agreed_after_sales: bool = Field(default=False, strict=True)
    confirm_duplicate_purchase: bool = False


class SubmitAppealReq(BaseModel):
    reason_code: str = "OTHER"
    reason_detail: str = Field(min_length=1, max_length=1000)
    evidence: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=8)


class ReviewAppealReq(BaseModel, extra="forbid"):
    decision: Literal["APPROVE_REFUND", "REJECT", "FULFILL_ORIGINAL"]
    approved_refund_fen: int | None = Field(default=None, strict=True, gt=0, le=100000000)
    refund_basis: str = Field(default="", max_length=32)
    reason: str = Field(default="", max_length=300)
    split_state: str | None = Field(default=None, max_length=64)
    remaining_fen: int | None = Field(default=None, strict=True, gt=0)
    resolution_note: str = Field(default="", max_length=1000)


class OriginalReviewFollowupReq(BaseModel):
    kind: Literal["ORDER_CLOSE", "SHORT_REFUND", "RESIDUAL_UNFREEZE"]
    state: Literal["TAKEN", "EVIDENCE_RECORDED", "ESCALATED", "REOPENED"]
    original_ref: str = Field(min_length=1,max_length=96,pattern=r"^[a-zA-Z0-9_-]+$")
    evidence_ref: str = Field(min_length=3,max_length=64,pattern=r"^[a-zA-Z0-9_.:-]+$")
    next_check_at: datetime


class ManualRefundCompleteReq(BaseModel):
    actual_refund_fen: int = Field(gt=0)
    manual_voucher: str = Field(min_length=1, max_length=500)


class CreateInviteReq(BaseModel):
    draft_revision: int | None = Field(default=None,ge=0)
    expected_seat_version: int | None = None
    confirmed_explicitly: bool = False
    sender_display_name: str = ""
    recipient_label: str = ""
    buyer_private_memo: str = ""
    attached_note_body: str = ""


class ClaimInviteReq(BaseModel):
    terms_version: str = ""
    claimer_display_name: str = ""


class UnsentInput(BaseModel):
    stage: Literal["opening", "questioning", "feedback"]
    text: str = Field(max_length=500)


class UnsentInputReq(UnsentInput):
    previous: UnsentInput | None = None
    expected_draft_version: int = Field(ge=1)
    expected_step: int = Field(ge=0)
    revision: int = Field(ge=0)


class InvitationFields(BaseModel):
    body: str
    recipient: str = Field(max_length=12)
    sender: str = Field(max_length=12)


class InvitationDraftReq(InvitationFields):
    previous: InvitationFields | None = None
    version: int = Field(ge=0)
    revision: int = Field(ge=0)


class SaveDraftReq(BaseModel):
    previous_text: str | None = Field(default=None, max_length=500)
    expected_draft_version: int = Field(ge=1)
    adopt_tone_step: int | None = Field(default=None,ge=1)
    wish_text: str = Field(max_length=500)
    original_input: str | None = None
    mode: str | None = None


class PreviousQuestionReq(BaseModel):
    expected_draft_version: int = Field(ge=1)
    expected_step: int = Field(ge=1)
    revision: int = Field(ge=0)


class RestartTopicReq(BaseModel):
    expected_draft_version: int = Field(ge=1)
    expected_step: int = Field(ge=0)
    confirmed_explicitly: bool = Field(strict=True)


class AITurnReq(BaseModel):
    processing_provider: Literal["deepseek"]
    processing_consent: bool = Field(default=False, strict=True)
    expected_step: int | None = Field(default=None, ge=0)
    expected_draft_version: int = Field(ge=1)
    request_id: str = Field(min_length=2, max_length=64)
    user_input: str = ""
    finish_now: bool = False
    question_only: bool = Field(default=False, strict=True)
    editor_text: str | None = Field(default=None, max_length=500)
    editor_feedback: bool = False


class AIToneReq(BaseModel):
    processing_provider: Literal["deepseek"]
    expected_draft_version: int = Field(ge=1)
    request_id: str = Field(min_length=2, max_length=64)
    target_tone: str


class ReplyFields(BaseModel):
    body: str = Field(max_length=120)
    signature: str = Field(max_length=12)


class ReplyReq(ReplyFields):
    previous: ReplyFields | None = None
    partial: bool = Field(default=False,strict=True)
    invite_id: int = Field(gt=0)
    expected_draft_version: int = Field(gt=0)
    expected_reply_version: int = Field(ge=0)


class ConfirmSealReq(BaseModel):
    expected_reply_version: int | None = None
    expected_invite_id: int | None = None
    confirmed_explicitly: bool = False
    expected_draft_version: int = Field(ge=1)


class OpenWishReq(BaseModel, extra="forbid"):
    """Opening reveals the sealed text. No answers or edits are accepted."""


class SmsCodeReq(BaseModel):
    phone: str
    experience_id: int | None = Field(default=None, gt=0, le=2**63-1)


class SmsSubscribeReq(BaseModel):
    phone: str
    code: str


class ReportReq(BaseModel):
    context_token: str | None = Field(default=None,max_length=160)
    target_type: str
    target_id: int
    reason: str = Field(min_length=1, max_length=500)


class DeleteMineReq(BaseModel):
    experience_id: int = Field(gt=0)
    impact_acknowledged: bool = False


class VendorActivateReq(BaseModel):
    activation_token: str
    display_name: str
    phone: str = ""
    real_name: str = ""


class VendorAttestationReq(BaseModel):
    evidence_ref: str = Field(min_length=3, max_length=120)


class PromoBatchReq(BaseModel):
    batch_name: str = "DEFAULT"
    prefix: str = "HP"
    count: int = Field(ge=1, le=100)
    expires_in_days: int | None = None


class DisablePromoReq(BaseModel):
    reason: str = ""


class JssdkReq(BaseModel):
    page_url: str = Field(min_length=1, max_length=2048)


def _public_share_page_url(value: str, public_base: str) -> str:
    """Validate share scope without normalizing the URL sent to WeChat."""
    try:
        if "#" in value or "\\" in value or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
            raise ValueError
        page, configured = urlsplit(value), urlsplit(public_base)
        def origin(parts):
            if (parts.scheme not in {"http", "https"} or not parts.hostname
                    or parts.username is not None or parts.password is not None):
                raise ValueError
            port = parts.port
            if port == 0:
                raise ValueError
            return parts.scheme, parts.hostname, port if port is not None else (443 if parts.scheme == "https" else 80)

        if origin(page) != origin(configured) or page.path != "/h5/app":
            raise ValueError
        if page.query and parse_qsl(page.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2) not in (
            [("view", "home")], [("view", "checkout")],
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "只可为本站公开入口生成微信分享配置") from None
    return value


def _json_no_store(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content=data, status_code=status_code, headers=SECURITY_HEADERS)


class _BodyTooLargeError(Exception):
    pass


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Fix I05: Pre-check Content-Length AND stream-cap body reads so huge payloads abort early before buffering in RAM!"""
    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            if int(cl) > max_bytes:
                raise _BodyTooLargeError()
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise _BodyTooLargeError()
        chunks.append(chunk)
    return b"".join(chunks)


def create_hope_app(
    settings: HopeSettings | None = None,
    *,
    clock: Clock | None = None,
    pay_gateway: WeChatPayGateway | None = None,
    ai_provider: AIGuideProvider | None = None,
    sms_provider: SmsProvider | None = None,
    run_migrations: bool = True,
) -> FastAPI:
    cfg = settings or load_hope_settings()
    validate_hope_settings(cfg)
    app_clock = clock or Clock()
    if not cfg.mock_mode and app_clock.is_fixed:
        raise ValueError("生产模式禁止注入测试时钟")

    pg = PgDatabase(cfg,clock=app_clock,run_migrations=run_migrations,role="both" if cfg.mock_mode else "api")
    cipher = cfg.build_cipher()
    pay_gw = pay_gateway or WeChatPayGateway(cfg.base)
    ai_svc = AIGuideService(pg, cipher, cfg, app_clock, provider=ai_provider)
    ai_dispatch = AIDispatch(cfg.ai_max_concurrency, ai_svc.pacer)
    sms_svc = SmsReminderService(pg, cipher, cfg, app_clock, provider=sms_provider)
    ticket_cache = JsapiTicketCache(cfg)
    admin_sessions = AdminSessions(pg, cfg, app_clock)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            try:
                if isinstance(ai_svc.provider, DeepSeekAIGuideProvider):
                    ai_svc.provider.close()
            finally:
                pg.close()

    app = FastAPI(title="时光存折", docs_url="/docs" if cfg.mock_mode else None,
                  redoc_url="/redoc" if cfg.mock_mode else None,
                  openapi_url="/openapi.json" if cfg.mock_mode else None, lifespan=_lifespan)
    app.state.hope_cfg = cfg
    app.state.hope_pg = pg
    app.state.hope_clock = app_clock
    app.state.hope_cipher = cipher
    app.state.hope_pay_gw = pay_gw
    app.state.hope_ai = ai_svc
    app.state.hope_sms = sms_svc
    app.state.wechat_reminders = WechatReminders(pg, cfg, app_clock)
    app.state.hope_ticket_cache = ticket_cache

    def _current_user(request: Request) -> dict[str, Any]:
        return require_h5_user(request, cfg, pg=pg, check_csrf=True)

    def _checkout_user(user: dict[str, Any] = Depends(_current_user)) -> dict[str, Any]:
        # A binding can finish after OAuth, including while the browser is offline.
        # Keep the signed scan for bind/status retries. Only its verified owner
        # gets the same checkout as /vendor. All other scans retain their gates.
        if user["entry"] != "DIRECT_SCAN" or user.get("promo_entitlement") or not user.get("promo"):
            return user
        with pg.transaction("api") as conn:
            own_code = conn.execute(
                """SELECT 1 FROM promo_codes p JOIN distributors d ON d.id=p.distributor_id
                   WHERE p.code=%(code)s AND p.distributor_openid=%(openid)s
                     AND d.openid=p.distributor_openid AND d.user_id=%(uid)s AND """ + sellable_code_sql(),
                {"code": user["promo"], "openid": user["openid"], "uid": user["uid"], "now": app_clock.now_utc()},
            ).fetchone()
        if not own_code:
            return user
        return {**user, "entry": "ORGANIC", "promo": "", "promo_error": ""}

    def _customer_history(conn, user_id: int) -> dict[str, bool]:
        # Use the same ownership and product boundaries as the wish list.
        return conn.execute(
            """WITH purchases AS (
                   SELECT pay_status FROM orders WHERE buyer_user_id=%(uid)s AND product_version=2
               ), gifts AS (
                   SELECT experience_id FROM seats WHERE holder_user_id=%(uid)s
                   UNION ALL
                   SELECT experience_id FROM sealed_notes
                   WHERE status='BOUND' AND attached_invite_id IS NOT NULL
                     AND (recipient_user_id=%(uid)s OR sender_user_id=%(uid)s)
               )
               SELECT EXISTS (SELECT 1 FROM purchases WHERE pay_status IN ('UNPAID','ANOMALY_REVIEW')) AS has_pending_order,
                   EXISTS (SELECT 1 FROM purchases WHERE pay_status IN ('PAID','UNPAID','ANOMALY_REVIEW','REFUNDED'))
                   OR EXISTS (
                       SELECT 1 FROM gifts g JOIN experiences e ON e.id=g.experience_id
                       JOIN orders o ON o.id=e.order_id WHERE o.product_version=2
                   ) AS has_records""",
            {"uid": user_id},
        ).fetchone()

    def _budget_read(user_id, operation, maximum):
        now = app_clock.now_utc()
        minute=now.replace(second=0,microsecond=0)
        with pg.transaction("api") as c:
            ticket = c.execute("""INSERT INTO hope_high_cost_windows(user_id, operation, starts_at, used)
              VALUES(%s,%s,%s,1) ON CONFLICT(user_id,operation) DO UPDATE
              SET starts_at=GREATEST(hope_high_cost_windows.starts_at, EXCLUDED.starts_at),
                  used=CASE WHEN hope_high_cost_windows.starts_at < EXCLUDED.starts_at THEN 1
                           ELSE hope_high_cost_windows.used+1 END
              WHERE hope_high_cost_windows.starts_at<EXCLUDED.starts_at OR hope_high_cost_windows.used<%s
              RETURNING used""",(user_id,operation,minute,maximum)).fetchone()
        if not ticket:
            raise HTTPException(429,"请求过于频繁，请稍后重试",headers={"Retry-After":"60"})

    def _require_admin(request: Request) -> dict[str, Any]:
        return admin_sessions.require(request)

    def _strict_transport(request: Request) -> dict[str, str]:
        # release.py only trusts proxy headers from the designated loopback TLS proxy.
        # Use the ASGI scheme; do not read untrusted forwarded headers here.
        return ({"Strict-Transport-Security": "max-age=31536000"}
                if not cfg.mock_mode and request.url.scheme == "https" else {})

    @app.middleware("http")
    async def protect_http(request: Request, call_next):
        started = time.monotonic()
        path = request.url.path
        sensitive = path.startswith(("/api/hope/", "/api/pay/")) or path in {"/h5","/admin","/vendor"} or path.startswith("/q/") or (
            path.startswith("/h5/") and not path.startswith("/h5/static/"))
        if sensitive and not cfg.mock_mode and request.url.scheme != "https":
            response = JSONResponse({"detail":"只能通过 HTTPS 使用此入口"},status_code=403,headers=SECURITY_HEADERS)
        else:
            response = await call_next(request)
        if sensitive:
            response.headers.update(SECURITY_HEADERS)
        # Local-only developer documentation uses its own renderer; there is none in live mode.
        if not cfg.mock_mode or path not in {"/docs", "/docs/oauth2-redirect", "/redoc"}:
            route = request.scope.get("route")
            customer_page = response.status_code == 200 and getattr(route, "name", None) == "h5_app_page"
            response.headers["Content-Security-Policy"] = browser_policy(
                sdk=customer_page and not cfg.mock_mode, invitation_images=customer_page,
            )
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.update(_strict_transport(request))
        if not cfg.mock_mode:
            request_finished(path, response.status_code, started)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        # Framework error details can contain arbitrary submitted secrets or
        # values that JSON/UTF-8 cannot represent. Never reflect them.
        return JSONResponse({"detail":"输入格式不正确，请检查后重试"},status_code=422)

    @app.exception_handler(500)
    async def internal_error(_request: Request, _error: Exception):
        # Starlette's outer error handler bypasses response middleware.
        return JSONResponse({"detail": "服务暂时不可用"}, status_code=500,
                            headers={**SECURITY_HEADERS, **_strict_transport(_request),
                                     "Content-Security-Policy": browser_policy(sdk=False)})

    from .bill_router import create_bill_router



    # ---------------- Health ----------------

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        with pg.transaction("api") as conn:
            conn.execute("SELECT 1")
        return {"ok": True, "channel": cfg.wx_channel, "app_env": cfg.app_env}

    # ---------------- Isolated Entry Routes & OAuth ----------------

    def _oauth_entry(entry: str, *, promo_code: str = "", return_to: str = "/h5/app", mock_openid: str = "") -> RedirectResponse:
        redirect_url, flow_cookie = build_oauth_redirect(
            cfg, entry=entry, promo_code=promo_code, return_to=return_to, mock_openid=mock_openid
        )
        resp = RedirectResponse(redirect_url, status_code=303, headers=SECURITY_HEADERS)
        set_secure_cookie(resp, h5_oauth_cookie_name(cfg), flow_cookie, max_age=300, cfg=cfg)
        return resp

    @app.get("/q/{code}")
    def entry_qr(code: str, mock_openid: str = Query(default="")) -> RedirectResponse:
        return _oauth_entry("DIRECT_SCAN", promo_code=code, return_to="/h5/app?view=checkout", mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/h5")
    def entry_home(buy: bool = False, privacy: bool = False, mock_openid: str = Query(default="")) -> RedirectResponse:
        # Fresh, explicit organic checkout, without rewriting the existing scan or order.
        return _oauth_entry("ORGANIC", return_to="/h5/app?view=privacy" if privacy else "/h5/app?view=checkout" if buy else "/h5/app?view=home",
                            mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/vendor")
    def entry_vendor(mock_openid: str = Query(default="")) -> RedirectResponse:
        return _oauth_entry("ORGANIC", return_to="/h5/app?view=vendor", mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/h5/share")
    def entry_share(mock_openid: str = Query(default="")) -> RedirectResponse:
        return _oauth_entry("SHARE", return_to="/h5/app?view=checkout", mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/h5/renew")
    def entry_renew(mock_openid: str = Query(default="")) -> RedirectResponse:
        return _oauth_entry("RENEWAL", return_to="/h5/app?view=checkout", mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/h5/c/{token}")
    def entry_invite(request: Request, token: str, mock_openid: str = Query(default="")) -> RedirectResponse:
        if not SAFE_TOKEN_RE.fullmatch(token):
            raise HTTPException(400, "邀请卡参数无效")
        if not (cfg.mock_mode and mock_openid) and "micromessenger" not in request.headers.get("user-agent", "").lower():
            try:
                _current_user(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
                # Keep the private link out of the recovery page and clipboard.
                return RedirectResponse("/h5/app#view=invite", status_code=303, headers=SECURITY_HEADERS)
            return RedirectResponse(f"/h5/app#view=invite&token={token}", status_code=303, headers=SECURITY_HEADERS)
        return _oauth_entry("INVITE", return_to=f"/h5/app?view=invite&token={token}", mock_openid=mock_openid if cfg.mock_mode else "")

    @app.get("/h5/bind")
    def stall_binding_page(request: Request) -> Response:
        return public_ui.page(request, "stall_bind.html")

    @app.get("/h5/activate")
    def code_activation_page(request: Request) -> Response:
        return public_ui.page(request, "code_activation.html")

    @app.get("/h5/activate/login")
    def code_activation_login(mock_openid: str = Query(default="")):
        return _oauth_entry("ORGANIC", return_to="/h5/activate?resume=1", mock_openid=mock_openid if cfg.mock_mode else "")

    def check_activation_origin(request: Request, req: ActivationHandoffReq):
        configured = urlsplit(cfg.public_base_url)
        if request.headers.get("origin") != f"{configured.scheme}://{configured.netloc}":
            raise HTTPException(403, "请从私密邀请页面发起微信授权")
        if not SAFE_TOKEN_RE.fullmatch(req.token):
            raise HTTPException(400, "邀请参数无效")

    @app.post("/h5/activate")
    def activation_summary(request: Request, req: ActivationHandoffReq):
        check_activation_origin(request, req)
        info = codes_ops.preview(pg, app_clock, token=req.token)
        # An unauthenticated holder may see only the stall number and deadline.
        return _json_no_store({"label": info["label"], "expires_at": info["expires_at"].isoformat(),
                               "server_now": info["server_now"].isoformat()})

    @app.post("/h5/activate/login")
    def code_activation_handoff(request: Request, req: ActivationHandoffReq):
        check_activation_origin(request, req)
        target = f"/h5/activate?token={req.token}"
        if req.agreed:
            if req.terms_version != agreements.VENDOR_VERSION:
                raise HTTPException(409, "协议已更新，请重新核对后登记")
            codes_ops.preview(pg, app_clock, token=req.token)
            target += "&agreed=1"
        redirect, flow_cookie = build_oauth_redirect(
            cfg, entry="ORGANIC", return_to=target,
            activation_terms_version=req.terms_version if req.agreed else "",
        )
        response = _json_no_store({"authorization_url": redirect})
        set_secure_cookie(response, h5_oauth_cookie_name(cfg), flow_cookie, max_age=300, cfg=cfg)
        return response

    @app.get("/h5/vendor/activate/{activation_token}")
    def entry_vendor_activate(activation_token: str, mock_openid: str = Query(default="")) -> RedirectResponse:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用新版私密邀请")
        if not SAFE_TOKEN_RE.fullmatch(activation_token):
            raise HTTPException(400, "摊主激活参数无效")
        return _oauth_entry(
            "VENDOR_ACTIVATE",
            return_to=f"/h5/app?view=vendor_activate&token={activation_token}",
            mock_openid=mock_openid if cfg.mock_mode else "",
        )

    @app.get("/h5/oauth/callback")
    async def oauth_callback(request: Request, state: str = "", code: str = "") -> RedirectResponse:
        try:
            flow = verify_token(request.cookies.get(h5_oauth_cookie_name(cfg), ""), cfg.app_secret, "hope_oauth")
        except AuthError as exc:
            # A WebView may revisit its completed callback. Never exchange the code twice,
            # reissue a session, or resume another user's invitation.
            if (not request.cookies.get(h5_oauth_cookie_name(cfg)) and state and code
                    and state.isascii() and code.isascii() and ":" not in state and ":" not in code):
                try:
                    user = await anyio.to_thread.run_sync(_current_user, request)
                except HTTPException as failure:
                    if failure.status_code != 401:
                        raise
                else:
                    previous = activation_return(request, cfg, user)
                    fingerprint = hashlib.sha256((state + ":" + code).encode()).hexdigest()
                    if hmac.compare_digest(previous.get("callback", ""), fingerprint):
                        return RedirectResponse("/h5/activate#" + previous["token"], status_code=303,
                                                headers=SECURITY_HEADERS)
            raise HTTPException(400, "网页授权已过期，请重新扫码或重新打开链接") from exc
        if (
            not code
            or not state or not state.isascii() or not code.isascii()
            or not hmac.compare_digest(str(flow.get("state", "")), state)
            or flow.get("appid") != cfg.wx_appid
        ):
            raise HTTPException(400, "微信授权校验失败，请重新进入")

        if cfg.mock_mode:
            openid = str(flow.get("mock_openid", "")).strip()
            if not openid:
                try:
                    prev = verify_token(request.cookies.get(H5_SESSION_COOKIE, ""), cfg.app_secret, "hope_h5_user")
                    if prev.get("appid") == cfg.wx_appid and prev.get("realm") == cfg.realm_key:
                        openid = str(prev.get("openid", "")).strip()
                except AuthError:
                    pass
            if not openid:
                import secrets as _sec
                openid = "mock_h5_" + _sec.token_hex(8)
        else:
            openid = await exchange_wechat_oauth_code(cfg, code)

        entry = str(flow["entry"])
        promo_code = str(flow.get("promo", ""))
        nonce_str = str(flow["state"])

        def _complete_oauth_in_db() -> tuple[int, str, str, str | None]:
            now = app_clock.now_utc()
            with pg.transaction("api") as conn:
                user = resolve_or_create_user(conn, cfg, openid=openid, now=now)
                uid = int(user["id"])
                destination = (stall_scan_destination(conn, promo_code, openid, now)
                               if entry == "DIRECT_SCAN" else None)

                # Fix I01: Atomic server-side one-time OAuth nonce consumption!
                inserted = conn.execute(
                    """
                    INSERT INTO oauth_nonces (nonce, entry, promo_code, user_id, entitlement_token, promo_error, consumed_at, expires_at)
                    VALUES (%s, %s, %s, %s, '', '', %s, %s)
                    ON CONFLICT (nonce) DO NOTHING
                    RETURNING nonce
                    """,
                    (nonce_str, entry, promo_code, uid, now, now + timedelta(minutes=10)),
                ).fetchone()
                if inserted is None:
                    # Replay of same OAuth callback: return prior result WITHOUT issuing a second promo entitlement!
                    prior = conn.execute("SELECT user_id, entitlement_token, promo_error FROM oauth_nonces WHERE nonce = %s", (nonce_str,)).fetchone()
                    if prior is not None and int(prior["user_id"] or 0) == uid:
                        return uid, str(prior["entitlement_token"]), str(prior["promo_error"]), destination
                    raise HTTPException(400, "授权链接已使用，请重新扫码或重新进入")

                ent_token = ""
                promo_err = ""
                if destination:
                    # No entitlement or visit for setup, retries or a seller viewing their own dashboard.
                    return uid, "", "尚未绑定应用" if destination == "/h5/bind" else "", destination
                if entry == "DIRECT_SCAN":
                    issued_tok, _err_code, err_msg = issue_promo_entitlement_for_scan(
                        conn,
                        buyer_user_id=uid,
                        buyer_openid=openid,
                        promo_code=promo_code,
                        now=now,
                    )
                    ent_token = issued_tok or ""
                    promo_err = err_msg or ""
                    conn.execute(
                        "UPDATE oauth_nonces SET entitlement_token = %s, promo_error = %s WHERE nonce = %s",
                        (ent_token, promo_err, nonce_str),
                    )
                return uid, ent_token, promo_err, None

        # Fix I03: Run blocking PostgreSQL work in threadpool so async event loop is never blocked!
        uid, ent_token, promo_err, destination = await anyio.to_thread.run_sync(_complete_oauth_in_db)

        sid = secrets.token_urlsafe(24)
        def register_session() -> bool:
            # Session lifetime is infrastructure time, not the business/rehearsal clock.
            now=datetime.now(timezone.utc)
            with pg.transaction("api") as c:
                c.execute("INSERT INTO hope_h5_sessions(session_ref,user_id,expires_at) VALUES(%s,%s,%s)",
                     (sid,uid,now+timedelta(minutes=30)))
            # The OAuth code is single use. Commit the session before the
            # optional history read so a timeout can retry in the archive.
            if entry != "DIRECT_SCAN" or not ent_token or destination:
                return False
            try:
                with pg.transaction("api") as c:
                    history = _customer_history(c, uid)
                    if not history["has_records"] or history["has_pending_order"]:
                        return history["has_records"]
                    # Only a fresh direct scan can open the cashier over test history.
                    # Keep all receipts, wishes and gifts visible in the ordinary book.
                    purchases = purchase_history(c, uid)
                    return purchases["purchased"] or not purchases["retired_test"]
            except psycopg.OperationalError:
                logger.warning("Scan history unavailable, opening the archive for a fresh read")
                return True
        show_wishes = await anyio.to_thread.run_sync(register_session)
        cookie_val, _ = issue_h5_session_cookie(
            cfg,
            user_id=uid,
            openid=openid,
            entry=entry,
            promo_code=promo_code,
            promo_entitlement_token=ent_token,
            promo_error=promo_err,
            session_ref=sid,
        )
        target = destination or validate_return_path(str(flow.get("return_to", "/h5/app")))
        if show_wishes:
            target = "/h5/app?view=home"
        # Keep the credential in the signed OAuth flow until the callback. The
        # final browser handoff uses a fragment, not an HTTP query parameter.
        private_target = re.fullmatch(r"/h5/app\?view=(invite|vendor_activate)&token=([A-Za-z0-9_-]{8,96})", target)
        if private_target:
            view, token = private_target.groups()
            target = f"/h5/app#view={view}&token={token}"
        activation_target = re.fullmatch(r"/h5/activate\?token=([A-Za-z0-9_-]{8,96})(&agreed=1)?", target)
        if activation_target:
            target = f"/h5/activate#{activation_target.group(1)}"
        resp = RedirectResponse(target, status_code=303, headers=SECURITY_HEADERS)
        if activation_target and activation_target.group(2):
            # An older flow can still return to the invitation, but never inherit new terms.
            remember_activation(resp, cfg, sid=sid, token=activation_target.group(1), state=state, code=code,
                                terms_version=flow.get("activation_terms_version"))
        resp.delete_cookie(h5_oauth_cookie_name(cfg), path="/", secure=not cfg.mock_mode or cfg.public_base_url.startswith("https://"), httponly=True, samesite="lax")
        set_secure_cookie(resp, h5_session_cookie_name(cfg), cookie_val, max_age=1800, cfg=cfg)
        return resp

    # Content-address the *public UI bundle only*. Keep unversioned resources, HTML,
    # return credentials, user-specific QR images and every API response uncached.
    j_public = {
            "controls.js", "controls.css", "gift-review.css", "assets/reminder-art.webp", "assets/entry-art.webp", "hope-type.css", "typography.css", "typography.js", "type-pages.css",
            *(f"assets/type/{face}-{page:02}.woff2"
              for face, count in (("regular", 40), ("emphasis", 40), ("signature", 8))
              for page in range(count)),
            "hope-recovery.css",
            "hope-parcel.css",
            "hope-studio.css",
            "hope-gifts.css",
            "hope-purchase.css",
            "hope-album.css",
            "viewport.css",
            "hope-parcel.js",
            "hope-studio.js",
            "hope-gifts.js",
            "assets/winter-wish.webp", "assets/wish-book.webp",
            "assets/folio/couple.webp", "assets/folio/friends.webp",
            "assets/giving/silk.webp",
            *(f"assets/giving/tie{frame:02d}.webp" for frame in range(1, 22)),
            *(f"assets/studio/ribbon-{frame:02d}.webp" for frame in range(1, 25)),
            "assets/velvet/back.webp",
            *(f"assets/velvet/box-{frame:02d}.webp" for frame in range(0, 40)),
            "assets/velvet/brush.woff2",
            "assets/velvet/front.webp",
            "assets/velvet/grain.png",
            "assets/velvet/loop.webp",
            "assets/velvet/paper.webp",
            "assets/velvet/pen.webp",
            "folio.css",
            "folio-album.js",
            "assets/visual-c/gift-closed.webp", "assets/visual-c/gift-closed-right.webp",
            "assets/folio/film-paper.webp",
            "assets/folio/film-corner.webp",
            "assets/folio/film-corner-right.webp",
            "assets/folio/film-corner-bottom-left.webp",
            "assets/folio/film-corner-bottom-right.webp",
            "assets/folio/pair-small.webp",
            "assets/folio/recovery-top.webp",
            "assets/folio/recovery-paper.webp",
            "assets/folio/recovery-bottom.webp",
            "assets/folio/serif-regular.woff2",
            "assets/folio/serif-regular-extra.woff2",
            "assets/folio/serif-emphasis.woff2",
            "assets/folio/serif-emphasis-extra.woff2",
            "assets/folio/handwriting-core.woff2",
            "assets/folio/handwriting-extra.woff2",
            "assets/folio/film-scene.webp",
            "assets/folio/folio-edge-ribbon.webp",
            "folio-b.css",
            "folio-b.js",
            "assets/folio-b/arrival.webp",
            "assets/folio-b/gold-bow.webp",
            "assets/folio-b/corner-fold.webp",
            "assets/folio-b/arrival-silk.webp",
            "assets/folio-b/card-frame.webp",
            "assets/folio-b/corner-present.webp",
            "assets/folio-b/envelopes.webp",
            "assets/folio-b/expired.webp",
            "assets/folio-b/intro.webp",
            "assets/folio-b/open-lid.webp",
            "assets/folio-b/paper.webp",
            "assets/folio-b/present-mini.webp",
            "assets/folio-b/private-present.webp",
            "assets/folio-b/quill.webp",
            "assets/folio-b/claimed-slip.webp",
            "assets/folio-b/sprig.webp",
            "assets/folio-b/floret.webp",
            "assets/folio-b/mini-lock.webp",
            "assets/folio-b/pending-slip.webp",
            "assets/folio-b/ribbon-edge.webp",
            "assets/folio-b/ribbon-loop.webp",
            "assets/folio-b/velvet.webp",
            "assets/folio-b/write-frame.webp",
            "visual-c.css",
            "assets/visual-c/arrival-curl.webp",
            "assets/visual-c/arrival-trail.webp",
            "assets/visual-c/cream-grain.webp",
            "assets/visual-c/envelope.webp",
            "assets/visual-c/gift-open.webp",
            "assets/visual-c/journal.webp",
            "assets/visual-c/letter-paper.webp",
            "assets/visual-c/notebook-bottom.webp",
            "assets/visual-c/notebook-top.webp",
            "assets/visual-c/ribbon.webp",
            "assets/visual-c/ribbon-loop.webp",
            "assets/visual-c/signature-core.woff2",
            "assets/visual-c/signature-extra.woff2",
            "assets/visual-c/LongCang-OFL.txt",
            "assets/visual-c/letter-underlay.webp",
            "assets/visual-c/slip-binding.webp",
            "assets/visual-c/slip-box.webp",
            "assets/visual-c/wax.webp",
            "assets/visual-c/wish-sheet.webp",
            "assets/folio/folio-letter-ribbon.webp", "assets/folio/folio-lifted-page.webp", "assets/folio/anniversary.webp", "assets/folio/history-lock.webp", "assets/folio/intro-art.webp", "assets/folio/family.webp", "assets/folio/lock-top.webp", "assets/folio/lock-bottom.webp", "assets/folio/lock-left.webp", "assets/folio/lock-right.webp", "folio.js", "assets/folio/pen.webp", "assets/folio/gift-corner.webp", "assets/folio/gift-single.webp", "assets/folio/gift-arrival.webp", "assets/folio/envelopes.webp", "assets/folio/closed-envelope.webp", "assets/folio/ribbon.webp", "assets/folio/seal.webp", "assets/folio/small-box.webp", "assets/folio/envelope-tab.webp", "folio-studio.js", "assets/folio/open-box.webp", "assets/folio/mark.webp", "assets/folio/pair.webp", "assets/folio/friend.webp",
            "assets/folio/parents.webp", "assets/folio/custom.webp",
            "velvet-j.css", "suite.css", "shell.css", "shared.css", "icons.js", "load.js", "native-share.js", "autosave.js", "checkout.js", "motion.js", "motion.css", "sound.js", "assets/hope.mp3",
            "assets/marks.svg", "assets/grain.svg", "assets/sash.webp", "assets/OFL.txt",
            "assets/brand.woff2", "assets/body.woff2", "assets/date.woff2", "assets/hand.woff2",
            "assets/song.woff2", "assets/letter.woff2",
        }
    static_public = {"legal.css", "legal.js", "styles.css", "velvet.css", "velvet-motion.css", "velvet-motion.js", "velvet-gift.webp", "j-mine.js", "j-mine.css", "j-friends.js", "j-friends.css", "j-operator.js", "j-operator.css", "app.js", "admin.js", "code_activation.js", "codes_ops.js", "reports.js", "vendor-live.js", "mobile.js", "text-limit.js", "support-receipt.js"}
    all_ui = static_public | {"j/" + k for k in j_public} | {
        "j/asset-map.js", "ops-dialog.js", "j/assets/daylight.mp4", "j/assets/daylight.jpg", "cases.js", "bills.js",
        "stall_bind.css", "stall_bind.js", "desk.css", "desk.js", "desk-orders.js", "desk-stalls.js"
    }
    media_types = {"mp3": "audio/mpeg", "svg": "image/svg+xml", "woff2": "font/woff2", "css": "text/css",
                   "js": "application/javascript", "webp": "image/webp", "png": "image/png", "txt": "text/plain",
                   "mp4": "video/mp4", "jpg": "image/jpeg"}
    from .public_ui import PublicUi
    from .config import price_fen_for_seats
    sdk = "" if cfg.mock_mode else f'<meta name="hope-wechat-sdk" content="{WECHAT_SDK}">'
    pages = {name: (STATIC_DIR / name).read_text(encoding="utf-8") for name in
             ("index.html", "admin.html", "bills.html", "cases.html", "code_activation.html", "stall_bind.html")}
    pages["index.html"] = pages["index.html"].replace("<!-- HOPE_WECHAT_SDK -->", sdk).replace(
        "{{PUBLIC_BASE_PRICE_FEN}}", str(price_fen_for_seats(2)))
    agreements.attach_to_pages(pages)
    agreements.register_pages(app)
    public_ui = PublicUi(STATIC_DIR, all_ui, media_types, SECURITY_HEADERS, pages=pages)
    app.include_router(create_bill_router(pg, cfg, app_clock, _require_admin, ui_page=public_ui.page))

    @app.get("/h5/static/v/{version}/{asset:path}")
    async def versioned_ui(request: Request, version: str, asset: str) -> Response:
        return public_ui.asset(request, version, asset)

    @app.get("/h5/media/daylight.mp4")
    def intro_film() -> FileResponse:
        return FileResponse(STATIC_DIR / "j/assets/daylight.mp4", media_type="video/mp4", headers=SECURITY_HEADERS)

    @app.get("/h5/media/daylight.jpg")
    def intro_cover() -> FileResponse:
        return FileResponse(STATIC_DIR / "j/assets/daylight.jpg", media_type="image/jpeg", headers=SECURITY_HEADERS)

    @app.get("/h5/app")
    async def h5_app_page(request: Request) -> Response:
        return public_ui.page(request, "index.html")

    @app.get("/admin")
    @app.get("/h5/admin")
    def h5_admin(request: Request) -> Response:
        admin_sessions.check_transport(request)
        return public_ui.page(request, "admin.html")

    # Exact assets only: no arbitrary paths, private files, design fixture or sample QR.
    @app.get("/h5/static/j/{asset:path}")
    def j_asset(asset: str) -> FileResponse:
        if asset not in j_public:
            raise HTTPException(404, "静态资源不存在")
        return FileResponse(STATIC_DIR / "j" / asset, media_type=media_types[asset.rsplit(".", 1)[-1]], headers=SECURITY_HEADERS)

    @app.get("/h5/static/{filename}")
    def h5_static(filename: str) -> FileResponse:
        if filename not in static_public:
            raise HTTPException(404, "静态资源不存在")
        media = {"css": "text/css", "webp": "image/webp", "js": "application/javascript"}[filename.rsplit(".", 1)[-1]]
        return FileResponse(STATIC_DIR / filename, media_type=media, headers=SECURITY_HEADERS)

    @app.post("/api/hope/session/logout")
    def api_user_logout(user:dict[str,Any]=Depends(_current_user))->JSONResponse:
        with pg.transaction("api") as c:
            c.execute("DELETE FROM hope_h5_sessions WHERE session_ref=%s AND user_id=%s",(user.get("sid",""),user["uid"]))
        response=_json_no_store({"logged_out":True})
        response.delete_cookie(h5_session_cookie_name(cfg),path="/",secure=not cfg.mock_mode,httponly=True,samesite="lax")
        return response

    @app.get("/api/hope/session")
    def api_session(user: dict[str, Any] = Depends(_checkout_user)) -> JSONResponse:
        with pg.transaction("api") as conn:
            is_vendor = (
                conn.execute("SELECT 1 FROM distributors WHERE openid = %s", (user["openid"],)).fetchone() is not None
            )
        return _json_no_store(
            {
                "user_id": int(user["uid"]),
                "entry": user["entry"],
                "csrf": user["csrf"],
                "appid": cfg.wx_appid,
                "mock": cfg.mock_mode,
                "wx_reminder_configured": app.state.wechat_reminders.provider is not None,
                "wx_reminder_once": app.state.wechat_reminders.one_time,
                "has_promo_entitlement": bool(user.get("promo_entitlement")),
                "promo_error": user.get("promo_error", ""),
                "is_vendor": is_vendor,
            }
        )

    @app.post("/api/hope/jssdk-config")
    def api_jssdk(req: JssdkReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        _budget_read(user["uid"],"jssdk",30)
        page_url = _public_share_page_url(req.page_url, cfg.public_base_url)
        # Fix R01 & I05: sanitized upstream errors ONLY (NEVER expose AppSecret/access_token/URLs to client or logs!)
        try:
            ticket = ticket_cache.get_ticket()
            sig = build_jssdk_signature(cfg, page_url=page_url, jsapi_ticket=ticket)
        except JsapiTicketError as exc:
            logger.warning("JS-SDK ticket refresh failed: code=%s", str(exc))
            raise HTTPException(502, "获取微信分享配置失败，请稍后重试") from None
        except Exception:
            logger.warning("JS-SDK config generation failed unexpectedly")
            raise HTTPException(502, "获取微信分享配置失败，请稍后重试") from None
        return _json_no_store(sig)

    # ---------------- Checkout, Orders, Pay Notify & Appeals ----------------

    @app.get("/api/hope/checkout/quote")
    def api_quote(user: dict[str, Any] = Depends(_checkout_user)) -> JSONResponse:
        entry_source = user["entry"] if user["entry"] in ("DIRECT_SCAN", "ORGANIC", "SHARE", "RENEWAL") else "ORGANIC"
        data = get_checkout_quote(
            pg,
            cfg,
            app_clock,
            buyer_user_id=int(user["uid"]),
            buyer_openid=str(user["openid"]),
            entry_source=entry_source,
            promo_entitlement_token=str(user.get("promo_entitlement", "")),
        )
        with pg.transaction("api") as conn:
            history = _customer_history(conn, int(user["uid"]))
            first_scan = entry_source == "DIRECT_SCAN" and conn.execute(
                "SELECT first_scan_intro_at IS NULL AS unseen FROM users WHERE id=%s",
                (int(user["uid"]),),
            ).fetchone()["unseen"]
        return _json_no_store({**data, **history, "first_scan": first_scan, "has_paid_order": data["gift_only"]})

    @app.post("/api/hope/checkout/intro")
    def api_begin_intro(user: dict[str, Any] = Depends(_checkout_user)) -> JSONResponse:
        if user["entry"] != "DIRECT_SCAN":
            raise HTTPException(403, "请从有效摊位码进入")
        quote = get_checkout_quote(pg, cfg, app_clock, buyer_user_id=int(user["uid"]),
                                   buyer_openid=str(user["openid"]), entry_source="DIRECT_SCAN",
                                   promo_entitlement_token=str(user.get("promo_entitlement", "")))
        if quote["promo_status"] not in {"VALID", "SELF_PURCHASE"}:
            return _json_no_store({"play": False})
        with pg.transaction("api") as conn:
            first = conn.execute("""UPDATE users SET first_scan_intro_at=%s
                WHERE id=%s AND first_scan_intro_at IS NULL RETURNING id""",
                (app_clock.now_utc(),int(user["uid"]))).fetchone()
        return _json_no_store({"play": bool(first)})

    def _with_cashier_window(order: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        # All customer responses recheck the original order before exposing
        # cached cashier parameters. Already recorded payment is not undone.
        if order["pay_status"] == "UNPAID":
            order = buyer_checkout_view(pg,pay_gw,cfg,app_clock,out_trade_no=order["out_trade_no"],
                buyer_user_id=int(user["uid"]),buyer_openid=str(user["openid"]))
        seen = app_clock.now_utc()
        expiry = order.get("order_expires_at")
        ms = max(0, int((datetime.fromisoformat(expiry) - seen).total_seconds() * 1000)) if expiry else 0
        eligible = order["pay_status"] == "UNPAID" and bool(order.get("pay_params")) and ms > 0
        if order["pay_status"] == "UNPAID":
            from .clock import anniversary
            order["cashier_unlock_date"] = anniversary(seen).isoformat()
        return {**order, "cashier_evaluated_at": seen.isoformat(), "cashier_eligible": eligible,
                "cashier_ttl_ms": ms if eligible else 0,
                "prepay_retry_available": ms>0 and order.get("prepay_stage") in {"PREPARING","CHECK_ORIGINAL"}}

    def _prepay_response(order,user):
        instrumented=_with_cashier_window(order,user)
        return _json_no_store(instrumented, status_code=202 if instrumented["prepay_retry_available"] else 200)

    @app.post("/api/hope/orders")
    def api_create_order(req: CreateOrderReq, user: dict[str, Any] = Depends(_checkout_user)) -> JSONResponse:
        if not req.return_entry_saved:
            raise HTTPException(400, "请先保存回访二维码并勾选已保存")
        entry_source = user["entry"] if user["entry"] in ("DIRECT_SCAN", "ORGANIC", "SHARE", "RENEWAL") else "ORGANIC"
        data = create_order(
            pg,
            pay_gw,
            cfg,
            app_clock,
            buyer_user_id=int(user["uid"]),
            buyer_openid=str(user["openid"]),
            seat_count=req.seat_count,
            gift_only=req.gift_only,
            unlock_date_str=req.unlock_date,
            checkout_intent=req.checkout_intent,
            agreed_after_sales=req.agreed_after_sales,
            return_entry_saved=req.return_entry_saved,
            entry_source=entry_source,
            promo_entitlement_token=str(user.get("promo_entitlement", "")),
            confirm_duplicate_purchase=req.confirm_duplicate_purchase,
            quote_day=req.quote_day,
            terms_version=req.terms_version or "",
            displayed_terms_version=req.displayed_terms_version or "",
        )
        return _prepay_response(data,user)

    @app.post("/api/hope/orders/{out_trade_no}/prepare")
    def api_prepare_original(out_trade_no: str, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        _budget_read(user["uid"],"order-status",60)
        return _prepay_response(prepare_existing_order(pg,pay_gw,cfg,app_clock,out_trade_no=out_trade_no,
            buyer_user_id=int(user["uid"]),buyer_openid=str(user["openid"])),user)

    @app.get("/api/hope/checkout/intents/{checkout_intent}")
    def api_recover_checkout(checkout_intent: str, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        result = recover_checkout_intent(pg, cfg, buyer_user_id=int(user["uid"]), checkout_intent=checkout_intent)
        if result["order"] is not None:
            result["order"] = _with_cashier_window(result["order"],user)
        return _json_no_store(result)

    @app.get("/api/hope/orders/mine")
    def api_my_orders(
        before: str | None = Query(default=None,min_length=1,max_length=64),
        order_no: str | None = Query(default=None,min_length=1,max_length=64),
        user: dict[str, Any] = Depends(_current_user),
    ) -> JSONResponse:
        if before is not None and order_no is not None:
            raise HTTPException(422,"订单分页和指定原单不能同时使用")
        buyer = int(user["uid"])
        page_size = 50
        with pg.transaction("api") as conn:
            # The cursor uses an already visible order number, is anchored to
            # this buyer, and is immutable even if newer orders are inserted.
            conditions = ["o.buyer_user_id = %s", "o.product_version=2"]
            params: list[Any] = [buyer]
            if before is not None:
                anchor = conn.execute("""SELECT created_at,id FROM orders
                    WHERE buyer_user_id=%s AND out_trade_no=%s""",(buyer,before)).fetchone()
                if not anchor:
                    raise HTTPException(404,"未找到分页对应的订单")
                conditions.append("(o.created_at,o.id) < (%s,%s)")
                params.extend((anchor["created_at"],anchor["id"]))
            if order_no is not None:
                conditions.append("o.out_trade_no=%s")
                params.append(order_no)
            params.append(1 if order_no is not None else page_size+1)
            rows = conn.execute(
                """
                SELECT o.id, o.product_version, o.after_sales_terms_version, o.out_trade_no, o.seat_count, o.gift_only, o.amount_fen, o.pay_status,
                       o.payer_total_fen,
                       (o.pay_status='ANOMALY_REVIEW' AND o.channel_payment_verified
                        AND o.anomaly_reason='PAYMENT_AFTER_LOCAL_CLOSE' AND NOT o.profit_sharing_enabled)
                          AS may_request_late_fulfillment,
                       o.unlock_date, o.paid_at, o.write_deadline_at, o.created_at,
                       EXISTS(SELECT 1 FROM support_cases c WHERE c.order_id=o.id
                              AND c.author_role='BUYER' AND c.author_user_id=o.buyer_user_id) AS has_buyer_case,
                       EXISTS(SELECT 1 FROM seats gift WHERE gift.experience_id=e.id AND gift.role='COMPANION'
                              AND (gift.status='AVAILABLE' OR (gift.status='INVITED' AND EXISTS(
                                  SELECT 1 FROM seat_invites inv WHERE inv.seat_id=gift.id AND inv.status='ACTIVE'
                                  AND inv.experience_id=e.id AND inv.seat_version=gift.version)))) AS gift_available,
                       e.id AS experience_id
                FROM orders o
                LEFT JOIN experiences e ON e.order_id = o.id
                WHERE """+" AND ".join(conditions)+"""
                ORDER BY o.created_at DESC,o.id DESC
                LIMIT %s
                """,tuple(params),
            ).fetchall()
            if order_no is not None and not rows:
                raise HTTPException(404,"未找到此订单")
            next_before=rows[page_size-1]["out_trade_no"] if len(rows)>page_size else None
            rows=rows[:page_size]
            refunds_by_order=merchant_refunds(conn,[r["id"] for r in rows],buyer) if rows else {}
            consultation_replies = {}
            appeals_by_order: dict[int, list[dict[str, Any]]] = {}
            if rows:
                if refunds_by_order:
                    # A consultation has no financial appeal number. Only show
                    # a public reply from its current round, under its own label.
                    consultation_replies = {r["order_id"]:r["body"] for r in conn.execute("""
                        SELECT DISTINCT ON (c.order_id) c.order_id,e.body
                        FROM support_cases c JOIN support_case_entries e ON e.case_id=c.id
                        WHERE c.order_id=ANY(%s) AND c.author_user_id=%s AND c.author_role='BUYER'
                          AND c.appeal_no IS NULL AND e.visibility='PUBLIC'
                          AND e.kind='MESSAGE' AND e.actor_role='ADMIN'
                          AND NOT EXISTS (SELECT 1 FROM support_case_entries m WHERE m.case_id=c.id
                              AND m.id>e.id AND m.kind='STATUS' AND m.body='REOPENED')
                        ORDER BY c.order_id,e.id DESC""", (list(refunds_by_order), buyer)).fetchall()}
                linked = conn.execute(
                    """SELECT a.order_id,a.appeal_no,a.status,a.reason_code,a.resolution_note,a.created_at,
                        (SELECT sum(coalesce(r.channel_customer_refund_fen,r.actual_refund_fen)) FROM refunds r
                          WHERE r.appeal_id=a.id AND r.order_id=a.order_id AND r.status IN ('SUCCESS','MANUAL_COMPLETED'))
                           AS customer_refund_fen,
                        (SELECT e.body FROM support_cases c JOIN support_case_entries e ON e.case_id=c.id
                         WHERE c.order_id=a.order_id AND c.author_role='BUYER'
                           AND c.author_user_id=a.appellant_user_id AND e.visibility='PUBLIC'
                           AND e.kind='MESSAGE' AND e.actor_role='ADMIN'
                           -- A rejected appeal keeps its messages even if the same
                           -- thread was reopened several times at the same timestamp.
                           AND coalesce((SELECT CASE WHEN m.body='PRIOR_CONSULTATION' THEN ''
                                  ELSE substr(m.body,length('PRIOR_REVIEW: ')+1) END
                              FROM support_case_entries m WHERE m.case_id=c.id AND m.id>e.id
                              AND m.kind='STATUS' AND m.actor_role='BUYER'
                              AND (m.body='PRIOR_CONSULTATION' OR starts_with(m.body,'PRIOR_REVIEW: '))
                              ORDER BY m.id LIMIT 1),
                              c.appeal_no)=a.appeal_no
                           ORDER BY e.id DESC LIMIT 1) AS reply
                       FROM after_sales_appeals a WHERE order_id=ANY(%s) AND appellant_user_id=%s
                         AND a.reason_code<>'OPERATOR_REFUND'
                       ORDER BY order_id,created_at DESC,id DESC""",
                    ([r["id"] for r in rows], int(user["uid"])),
                ).fetchall()
                for appeal in linked:
                    appeals_by_order.setdefault(appeal["order_id"], []).append(appeal)
            evaluated = app_clock.now_utc()
            recent_since = evaluated - timedelta(minutes=30)
            items = []
            for r in rows:
                appeals = appeals_by_order.get(r["id"], [])
                items.append(
                    {
                        "out_trade_no": r["out_trade_no"],
                        "product_version": r["product_version"],
                        "claim_write_days": claim_write_days(r),
                        "purchase_edition": agreements.PURCHASE_EDITION.get(r["after_sales_terms_version"]),
                        "seat_count": int(r["seat_count"]),
                        "gift_only": r["gift_only"],
                        "amount_fen": int(r["amount_fen"]),
                        "pay_status": r["pay_status"],
                        "payer_total_fen": (int(r["payer_total_fen"])
                                            if r["pay_status"] in ("PAID", "REFUNDED")
                                            and r["payer_total_fen"] is not None else None),
                        # Conservative for an anomalous future timestamp: let the buyer
                        # resolve the original rather than encouraging a second charge.
                        "has_buyer_case": r["has_buyer_case"],
                        "can_gift": bool(r["pay_status"]=="PAID" and r["gift_available"] and r["paid_at"]
                                         and is_within_write_window(r["paid_at"], evaluated, r["write_deadline_at"])),
                        "created_at": r["created_at"].isoformat(),
                        "recent_checkout": (r["paid_at"] or r["created_at"]) >= recent_since,
                        "unlock_date": r["unlock_date"].isoformat(),
                        "paid_at": r["paid_at"].isoformat() if r["paid_at"] else None,
                        "write_deadline_at": r["write_deadline_at"].isoformat() if r["write_deadline_at"] else None,
                        "experience_id": int(r["experience_id"]) if r["experience_id"] else None,
                        "may_request_late_fulfillment": bool(r["may_request_late_fulfillment"]),
                        "merchant_refunds": refunds_by_order.get(r["id"],[]),
                        "consultation_reply": consultation_replies.get(r["id"]),
                        "appeals": [
                            {
                                "appeal_no": a["appeal_no"],
                                "status": a["status"],
                                "reason_code": a["reason_code"],
                                "resolution_note": a["resolution_note"],
                                "latest_reply": a["reply"],
                                **({"customer_refund_fen":int(a["customer_refund_fen"])}
                                   if a["customer_refund_fen"] is not None else {}),
                                "created_at": a["created_at"].isoformat(),
                            }
                            for a in appeals
                        ],
                    }
                )
        return _json_no_store({"items": items, "next_before":next_before,"recovery_evaluated_at": evaluated.isoformat()})

    @app.get("/api/hope/orders/{out_trade_no}")
    def api_get_order(out_trade_no: str, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        with pg.transaction("api") as conn:
            row = conn.execute("SELECT buyer_user_id,pay_status FROM orders WHERE out_trade_no = %s AND product_version=2", (out_trade_no,)).fetchone()
            if row is None:
                raise HTTPException(404, "订单不存在")
            if int(row["buyer_user_id"]) != int(user["uid"]):
                raise HTTPException(403, "无权查看该订单")
        if row["pay_status"] in {"UNPAID","CLOSED","ANOMALY_REVIEW"}:
            _budget_read(user["uid"],"order-status",60)
        try:
            data = sync_order_with_wechat(
                pg, pay_gw, cfg, app_clock, out_trade_no=out_trade_no, check_quarantined_payment=True,
            )
        except WeChatPayError:
            raise HTTPException(502, "付款结果还在确认中，请稍后查询") from None
        receipt = _with_cashier_window(data, user)
        # Re-project ownership and time windows before checking the channel
        # verdict. A notification may have settled the order while we waited.
        if receipt["pay_status"] == "UNPAID":
            receipt["unpaid_confirmed"] = data.get("unpaid_confirmed") is True
            if not receipt["unpaid_confirmed"]:
                receipt.update(pay_params=None, cashier_eligible=False, cashier_ttl_ms=0)
        return _json_no_store(receipt)

    @app.post("/api/pay/notify")
    async def api_pay_notify(request: Request) -> JSONResponse:
        try:
            raw_body = await _read_limited_body(request, MAX_WEBHOOK_BODY_BYTES)
        except _BodyTooLargeError:
            return JSONResponse({"code": "FAIL", "message": "Payload too large"}, status_code=413)
        hdrs = dict(request.headers)

        def _process() -> tuple[int, dict[str, Any]]:
            try:
                event = pay_gw.verify_and_decrypt_notify(hdrs, raw_body)
            except WeChatPayError as exc:
                return exc.status_code, {"code": "FAIL", "message": "Invalid notification"}
            resource = event.get("resource") if isinstance(event, dict) else None
            if (
                not isinstance(resource, dict)
                or event.get("event_type") != "TRANSACTION.SUCCESS"
                or resource.get("trade_state") != "SUCCESS"
            ):
                return 400, {"code": "FAIL", "message": "Invalid notify payload"}
            confirm_payment_from_wx_payload(pg, cfg, app_clock, resource=resource, source="NOTIFY", pool_name="notify")
            return 200, {"code": "SUCCESS", "message": "成功"}

        status_code, payload = await anyio.to_thread.run_sync(_process)
        return JSONResponse(payload, status_code=status_code)

    @app.post("/api/pay/refund-notify")
    async def api_refund_notify(request: Request) -> JSONResponse:
        try:
            raw_body = await _read_limited_body(request, MAX_WEBHOOK_BODY_BYTES)
        except _BodyTooLargeError:
            return JSONResponse({"code": "FAIL", "message": "Payload too large"}, status_code=413)
        hdrs = dict(request.headers)

        def _process() -> tuple[int, dict[str, Any]]:
            try:
                event = pay_gw.verify_and_decrypt_notify(hdrs, raw_body)
            except WeChatPayError as exc:
                return exc.status_code, {"code": "FAIL", "message": "Invalid notification"}
            resource = event.get("resource") if isinstance(event, dict) else None
            refund_status = resource.get("refund_status") if isinstance(resource, dict) else None
            if (
                not isinstance(resource, dict)
                or not resource.get("out_refund_no")
                or refund_status not in ("SUCCESS", "CLOSED", "ABNORMAL")
                or event.get("event_type") != f"REFUND.{refund_status}"
            ):
                return 400, {"code": "FAIL", "message": "Invalid refund notify"}
            # Fixes C01, C02, C03: use shared transactional refund fact processor!
            handle_refund_notify_resource(pg, cfg, app_clock, resource=resource)
            return 200, {"code": "SUCCESS", "message": "成功"}

        status_code, payload = await anyio.to_thread.run_sync(_process)
        return JSONResponse(payload, status_code=status_code)

    if cfg.mock_mode and not cfg.is_production:
        @app.post("/api/hope/mock/pay-success/{out_trade_no}")
        def api_mock_pay_success(out_trade_no: str, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
            with pg.transaction("api") as conn:
                order = conn.execute("SELECT * FROM orders WHERE out_trade_no = %s", (out_trade_no,)).fetchone()
                if order is None:
                    raise HTTPException(404, "订单不存在")
                if int(order["buyer_user_id"]) != int(user["uid"]):
                    raise HTTPException(403, "无权操作他人订单")
                payload = {
                    "appid": cfg.wx_appid,
                    "mchid": cfg.wxpay_mchid,
                    "out_trade_no": out_trade_no,
                    "transaction_id": f"MOCK_TX_{out_trade_no}",
                    "trade_state": "SUCCESS",
                    "payer": {"openid": order["buyer_openid"]},
                    "amount": {"total": int(order["amount_fen"]), "payer_total": int(order["amount_fen"]), "currency": "CNY"},
                    "success_time": app_clock.now_bj().replace(microsecond=0).isoformat(),
                }
            res = confirm_payment_from_wx_payload(pg, cfg, app_clock, resource=payload, source="MOCK_PAY", pool_name="api")
            return _json_no_store(res)

    @app.post("/api/hope/orders/{out_trade_no}/appeals")
    def api_submit_appeal(out_trade_no: str, req: SubmitAppealReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        if req.reason_code.strip()[:40]=="OPERATOR_REFUND":
            raise HTTPException(422,"请使用顾客售后原因")
        res = submit_after_sales_appeal(
            pg,
            app_clock,
            order_out_trade_no=out_trade_no,
            appellant_user_id=int(user["uid"]),
            reason_code=req.reason_code,
            reason_detail=req.reason_detail,
            evidence=req.evidence,
        )
        return _json_no_store(res)

    # ---------------- Experiences, Invites, Notes, Gifts, Studio, Opening ----------------

    @app.get("/api/hope/wishes/mine")
    def api_my_wishes(experience_id:int|None=Query(None,ge=1),offset:int=Query(0,ge=0,le=100000),
                      purchase:Literal["all","own","gift"]|None=Query(None),
                      user:dict[str,Any]=Depends(_current_user))->JSONResponse:
        uid = int(user["uid"])
        result = list_my_wishes(pg, app_clock, user_id=uid, experience_id=experience_id,
                                offset=offset, purchase=purchase)
        if purchase and experience_id is None:
            # A filtered page must not offer a new purchase while an original
            # payment is pending, or show that order in the gifts tab.
            if purchase == "all" and offset == 0:
                result["has_pending_order"] = bool(result["pending_orders"])
                result["has_records"] = bool(result["items"] or result["pending_orders"])
            else:
                with pg.transaction("api") as conn:
                    history = _customer_history(conn, uid)
                result["has_records"] = history["has_records"]
                result["has_pending_order"] = history["has_pending_order"]
        return _json_no_store(result)

    @app.get("/api/hope/experiences/{experience_id}/sent")
    def api_sent_seats(experience_id: int, all_gifts: bool = False, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        result = list_sent_seats(pg, app_clock, buyer_user_id=int(user["uid"]), experience_id=experience_id,
                                 all_gifts=all_gifts, cipher=cipher)
        return _json_no_store(result)

    @app.post("/api/hope/seats/{seat_id}/invite")
    def api_create_invite(seat_id: int, req: CreateInviteReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        res = create_self_write_invite(
            pg,
            cipher,
            app_clock,
            buyer_user_id=int(user["uid"]),
            seat_id=seat_id,
            sender_display_name=req.sender_display_name,
            recipient_label=req.recipient_label,
            buyer_private_memo=req.buyer_private_memo,
            attached_note_body=req.attached_note_body,
            confirmed_explicitly=req.confirmed_explicitly,
            expected_seat_version=req.expected_seat_version,
            draft_revision=req.draft_revision,
        )
        res["share_url"] = f"{cfg.public_base_url.rstrip('/')}/h5/c/{res['token']}"
        res["qr_png_url"] = f"/api/hope/cards/invite/{res['invite_id']}/qr.png"
        return _json_no_store(res)

    @app.get("/api/hope/invites/{token}")
    def api_preview_invite(token: str, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(preview_self_write_invite(pg, app_clock, token=token, viewer_user_id=int(user["uid"])))

    @app.post("/api/hope/invites/{token}/claim")
    def api_claim_invite(token: str, req: ClaimInviteReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        if req.terms_version != agreements.AFTER_SALES_TERMS_VERSION:
            raise HTTPException(409, "领取规则已更新，请重新打开邀请并核对")
        return _json_no_store(
            confirm_claim_invite(
                pg,
                cipher,
                app_clock,
                token=token,
                claimer_user_id=int(user["uid"]),
                claimer_display_name=req.claimer_display_name,
                accepted_terms=req.terms_version,
            )
        )

    @app.get("/api/hope/seats/{seat_id}/draft")
    def api_get_draft(seat_id: int, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(get_or_init_draft(
            pg, cipher, app_clock, user_id=int(user["uid"]), seat_id=seat_id,
            guide_day_budget=cfg.ai_day_attempt_budget,
        ))

    @app.put("/api/hope/seats/{seat_id}/unsent")
    def api_unsent(seat_id: int, req: UnsentInputReq, user: dict[str, Any] = Depends(_current_user)):
        return _json_no_store(save_unsent_input(pg, cipher, app_clock, seat_id, int(user["uid"]), req))

    @app.get("/api/hope/seats/{seat_id}/invitation-draft")
    def api_read_invitation(seat_id: int, user: dict[str, Any] = Depends(_current_user)):
        return _json_no_store(edit_invitation_draft(pg, cipher, app_clock, seat_id, int(user["uid"])))

    @app.put("/api/hope/seats/{seat_id}/invitation-draft")
    def api_save_invitation(seat_id: int, req: InvitationDraftReq, user: dict[str, Any] = Depends(_current_user)):
        return _json_no_store(edit_invitation_draft(pg, cipher, app_clock, seat_id, int(user["uid"]), req))

    @app.put("/api/hope/seats/{seat_id}/draft")
    def api_save_draft(seat_id: int, req: SaveDraftReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(
            save_wish_draft(
                pg,
                cipher,
                app_clock,
                user_id=int(user["uid"]),
                seat_id=seat_id,
                expected_draft_version=req.expected_draft_version,
                wish_text=req.wish_text,
                previous_text=req.previous_text,
                original_input=req.original_input,
                mode=req.mode,
                adopt_tone_step=req.adopt_tone_step,
            )
        )

    @app.put("/api/hope/seats/{seat_id}/reply")
    def api_reply(seat_id: int, req: ReplyReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(save_reply(pg, cipher, app_clock, seat_id=seat_id, user_id=int(user["uid"]),
                                         **req.model_dump()))

    @app.post("/api/hope/seats/{seat_id}/ai/previous")
    def api_previous_question(seat_id: int, req: PreviousQuestionReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(previous_question(pg, cipher, app_clock, seat_id=seat_id, user_id=int(user["uid"]),
                                               **req.model_dump()))

    @app.post("/api/hope/seats/{seat_id}/ai/restart")
    def api_restart_topic(seat_id: int, req: RestartTopicReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(restart_wish_topic(
            pg, app_clock, user_id=int(user["uid"]), seat_id=seat_id,
            expected_draft_version=req.expected_draft_version, expected_step=req.expected_step, guide_day_budget=cfg.ai_day_attempt_budget,
            confirmed_explicitly=req.confirmed_explicitly,
        ))

    @app.post("/api/hope/seats/{seat_id}/ai/turn")
    async def api_ai_turn(seat_id: int, req: AITurnReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return await ai_dispatch.run(lambda allowed: _ai_turn(seat_id, req, user, allowed))

    def _ai_turn(seat_id: int, req: AITurnReq, user: dict[str, Any], allow_model_call: bool) -> JSONResponse:
        if not req.processing_consent:
            with pg.transaction("api") as conn:
                if conn.execute("""SELECT 1 FROM seats s JOIN experiences e ON e.id=s.experience_id
                    JOIN orders o ON o.id=e.order_id WHERE s.id=%s AND s.holder_user_id=%s
                    AND o.product_version=2""",(seat_id,int(user["uid"]))).fetchone():
                    raise HTTPException(400, "请先确认 AI 处理范围")
        return _json_no_store(
            ai_svc.submit_turn(
                allow_model_call=allow_model_call,
                user_id=int(user["uid"]),
                seat_id=seat_id,
                request_id=req.request_id,
                user_input=req.user_input,
                finish_now=req.finish_now,
                question_only=req.question_only,
                editor_text=req.editor_text,
                editor_feedback=req.editor_feedback,
                observed_step=req.expected_step,
                observed_draft_version=req.expected_draft_version,
            )
        )

    @app.post("/api/hope/seats/{seat_id}/ai/tone")
    async def api_ai_tone(seat_id: int, req: AIToneReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return await ai_dispatch.run(lambda allowed: _ai_tone(seat_id, req, user, allowed))

    def _ai_tone(seat_id: int, req: AIToneReq, user: dict[str, Any], allow_model_call: bool) -> JSONResponse:
        with pg.transaction("api") as conn:
            held = conn.execute("""SELECT o.product_version,EXISTS(
                    SELECT 1 FROM ai_turns t WHERE t.seat_id=s.id AND t.role IN ('AI_ASK','AI_DRAFT')
                ) AS guided FROM seats s JOIN experiences e ON e.id=s.experience_id
                JOIN orders o ON o.id=e.order_id WHERE s.id=%s AND s.holder_user_id=%s""",
                (seat_id,int(user["uid"]))).fetchone()
            if held and held["product_version"] == 2:
                if req.target_tone not in ("gentle", "firm"):
                    raise HTTPException(400, "请明确选择温柔或坚定")
                if not held["guided"]:
                    raise HTTPException(409, "请先完成当前愿望的 AI 梳理")
        return _json_no_store(
            ai_svc.switch_tone_once(
                allow_model_call=allow_model_call,
                user_id=int(user["uid"]),
                seat_id=seat_id,
                target_tone=req.target_tone,
                observed_draft_version=req.expected_draft_version,
                request_id=req.request_id,
            )
        )

    @app.post("/api/hope/seats/{seat_id}/seal")
    def api_confirm_seal(seat_id: int, req: ConfirmSealReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        res = confirm_seal_wish(
            pg,
            cipher,
            app_clock,
            user_id=int(user["uid"]),
            seat_id=seat_id,
            confirmed_explicitly=req.confirmed_explicitly,
            expected_reply_version=req.expected_reply_version,
            expected_invite_id=req.expected_invite_id,
            expected_draft_version=req.expected_draft_version,
        )
        res["ticket_png_url"] = f"/api/hope/tickets/{res['sealed_wish_id']}/png"
        return _json_no_store(res)

    @app.post("/api/hope/wishes/{sealed_wish_id}/open")
    def api_open_wish(sealed_wish_id: int, req: OpenWishReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(
            open_my_wish(
                pg,
                cipher,
                app_clock,
                user_id=int(user["uid"]),
                sealed_wish_id=sealed_wish_id,
            )
        )

    @app.post("/api/hope/experiences/{experience_id}/letters/{note_id}/read")
    def api_read_letter(experience_id: int, note_id: int, user: dict[str, Any] = Depends(_current_user)):
        return _json_no_store(read_letter(pg, cipher, app_clock, experience_id=experience_id,
                                           user_id=int(user["uid"]), note_id=note_id))

    @app.get("/api/hope/experiences/{experience_id}/open-items")
    def api_open_items(experience_id:int,
                       user:dict[str,Any]=Depends(_current_user))->JSONResponse:
        return _json_no_store(
            open_experience_items(pg,cipher,app_clock,user_id=int(user["uid"]),experience_id=experience_id)
        )

    @app.get("/api/hope/experiences/{experience_id}/return-card.png")
    def api_return_card(experience_id: int, reminder: bool = False, user: dict[str, Any] = Depends(_current_user)) -> Response:
        from .clock import remaining_days_to_unlock
        from .experiences import can_save_return_card

        _budget_read(user["uid"],"card-render",45)
        with pg.transaction("api") as conn:
            if not can_save_return_card(conn,experience_id,int(user["uid"]),app_clock.now_utc(),reminder=reminder):
                raise HTTPException(404,"该微信没有可回访的凭证")
            row=conn.execute("SELECT experience_no,unlock_date FROM experiences WHERE id=%s",(experience_id,)).fetchone()
        home = f"{cfg.public_base_url.rstrip('/')}/h5"
        if reminder:
            return Response(render_share_card_qr_png(url=home,header="时光存折 · 开封提醒",
                subtitle=f"开封日：{row['unlock_date'].isoformat()} 00:00（北京时间）"),media_type="image/png",headers=SECURITY_HEADERS)
        return Response(render_commemorative_ticket_png(ticket_no=row["experience_no"],unlock_date=row["unlock_date"].isoformat(),
            remaining_days=max(0,remaining_days_to_unlock(row["unlock_date"],app_clock.now_utc())),
            generated=True, home_url=f"{cfg.public_base_url.rstrip('/')}/h5"),media_type="image/png",headers=SECURITY_HEADERS)

    @app.get("/api/hope/tickets/{sealed_wish_id}/png")
    def api_ticket_png(sealed_wish_id: int, user: dict[str, Any] = Depends(_current_user)) -> Response:
        _budget_read(user["uid"],"card-render",45)
        with pg.transaction("api") as conn:
            sw = conn.execute(
                "SELECT w.owner_user_id,w.ticket_no,w.unlock_date,w.remaining_days_at_seal,w.deleted_by_owner FROM sealed_wishes w JOIN experiences e ON e.id=w.experience_id JOIN orders o ON o.id=e.order_id WHERE w.id=%s AND o.product_version=2",
                (sealed_wish_id,),
            ).fetchone()
            if sw is None or sw["deleted_by_owner"]:
                raise HTTPException(404, "纪念票不存在")
            if int(sw["owner_user_id"]) != int(user["uid"]):
                raise HTTPException(403, "无权下载他人纪念票")
        png = render_commemorative_ticket_png(
            ticket_no=sw["ticket_no"],
            unlock_date=sw["unlock_date"].isoformat(),
            remaining_days=int(sw["remaining_days_at_seal"]),
            home_url=f"{cfg.public_base_url.rstrip('/')}/h5",
        )
        return Response(content=png, media_type="image/png", headers=SECURITY_HEADERS)

    @app.get("/api/hope/cards/qr.png")
    def api_card_qr_png(
        kind: str = Query(...),
        token: str = Query(default=""),
        user: dict[str, Any] = Depends(_current_user),
    ) -> Response:
        _budget_read(user["uid"],"card-render",45)
        base = cfg.public_base_url.rstrip("/")
        if kind == "invite":
            # Never issue a private image from a URL that carries a claim token.
            raise HTTPException(404, "请从原记录重新打开卡片")
        if token:
            raise HTTPException(400, "公开卡片不含私人标识")
        if kind == "product_intro":
            png = render_compact_qr_png(url=f"{base}/h5/share")
        elif kind == "return_entry":
            png = render_return_qr_png(url=f"{base}/h5")
        elif kind == "home_reminder":
            png = render_share_card_qr_png(url=f"{base}/h5", header="时光存折 开封提醒卡",
                                          subtitle="微信扫码进入「历史记录」")
        else:
            raise HTTPException(400, "不支持的卡片类型")
        return Response(png, media_type="image/png", headers=SECURITY_HEADERS)

    @app.get("/api/hope/cards/invite/{resource_id}/qr.png")
    def api_private_card_qr_png(
        resource_id: int,
        compact: bool = Query(default=False),
        card: bool = Query(default=False),
        user: dict[str, Any] = Depends(_current_user),
    ) -> Response:
        _budget_read(user["uid"], "card-render", 45)
        base, uid = cfg.public_base_url.rstrip("/"), int(user["uid"])
        if not 0 < resource_id <= 2**63 - 1:
            raise HTTPException(404, "这张卡不可导出")
        with pg.transaction("api") as conn:
            row = conn.execute("SELECT token FROM seat_invites WHERE id=%s AND sender_user_id=%s",
                                   (resource_id, uid)).fetchone()
            token = row["token"] if row else None
        if not token or not SAFE_TOKEN_RE.fullmatch(token):
            raise HTTPException(404, "这张卡不可导出")
        from .cards import render_invite_card_png, render_invite_qr_png
        from .clock import BJ_TZ
        invite = preview_self_write_invite(pg, app_clock, token=token, viewer_user_id=uid)
        if invite["status"] != "SELF_SENDER":
            raise HTTPException(404, "这张邀请卡不可导出")
        url = f"{base}/h5/c/{token}"
        if card:
            due = datetime.fromisoformat(invite["write_deadline_at"]).astimezone(BJ_TZ)
            opening = date.fromisoformat(invite["unlock_date"])
            png = render_invite_card_png(
                url=url, sender=invite["sender_display_name"], recipient=invite["recipient_label"],
                deadline=f"{due.month} 月 {due.day} 日 {due:%H:%M}" + (" 前领取" if invite["claim_write_days"] else " 前锁上礼盒"),
                opening=f"{opening.year} 年 {opening.month} 月 {opening.day} 日 拆礼物",
            )
        elif compact:
            png = render_compact_qr_png(url=url)
        else:
            deadline = datetime.fromisoformat(invite["write_deadline_at"]).astimezone(BJ_TZ).strftime("%Y-%m-%d %H:%M")
            png = render_invite_qr_png(url=url, sender=invite["sender_display_name"], deadline=deadline,
                                      unlock_date=invite["unlock_date"], claim_write_days=invite["claim_write_days"])
        return Response(png, media_type="image/png", headers=SECURITY_HEADERS)

    # ---------------- SMS Reminders, Reports & Privacy Deletion ----------------

    @app.get("/api/hope/experiences/{experience_id}/wechat-reminder")
    def wechat_reminder_state(experience_id: int, user=Depends(_current_user)):
        _budget_read(user["uid"], "wechat-reminder", 12)
        return _json_no_store(app.state.wechat_reminders.inspect(int(user["uid"]), experience_id, user["openid"]))

    @app.post("/api/hope/experiences/{experience_id}/wechat-reminder")
    def enable_wechat_reminder(experience_id: int, choice: WechatReminderChoice, user=Depends(_current_user)):
        if not choice.once_on_unlock_day:
            raise HTTPException(422, "请本人明确选择开封当日一次微信提醒")
        _budget_read(user["uid"], "wechat-reminder", 12)
        service = app.state.wechat_reminders
        if service.one_time:
            state = service.inspect(int(user["uid"]), experience_id, user["openid"])
            if not state["available"]:
                raise HTTPException(503, "微信提醒暂未开放")
            return _json_no_store(wechat_once.start(service, user, experience_id))
        return _json_no_store(service.enable(int(user["uid"]), experience_id, user["openid"]))

    @app.get(wechat_once.CALLBACK)
    @app.get(wechat_once.CALLBACK + "/", include_in_schema=False)
    def wechat_once_callback(request: Request):
        try:
            user = _current_user(request)
        except HTTPException:
            return RedirectResponse("/h5/app?view=home#reminder=unknown", status_code=303, headers=SECURITY_HEADERS)
        receipt = wechat_once.finish(app.state.wechat_reminders, user, request.query_params)
        return RedirectResponse("/h5/app?view=home#reminder=" + (receipt or "unknown"),
                                status_code=303, headers=SECURITY_HEADERS)

    @app.post("/api/hope/wechat-reminder/result")
    def wechat_once_result(body: dict[str, str], user=Depends(_current_user)):
        return _json_no_store(wechat_once.result(app.state.wechat_reminders, user, body.get("receipt", "")))

    @app.delete("/api/hope/experiences/{experience_id}/wechat-reminder")
    def cancel_wechat_reminder(experience_id: int, user=Depends(_current_user)):
        return _json_no_store(app.state.wechat_reminders.cancel(int(user["uid"]), experience_id))

    @app.post("/api/hope/sms/verify-code")
    def api_sms_code(req: SmsCodeReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(sms_svc.request_verification_code(user_id=int(user["uid"]), phone=req.phone, experience_id=req.experience_id))

    @app.post("/api/hope/experiences/{experience_id}/sms-reminder")
    def api_sms_subscribe(experience_id: int, req: SmsSubscribeReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(
            sms_svc.subscribe_unlock_reminder(
                user_id=int(user["uid"]),
                experience_id=experience_id,
                phone=req.phone,
                code=req.code,
            )
        )

    @app.delete("/api/hope/experiences/{experience_id}/sms-reminder")
    def api_sms_cancel(experience_id: int, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(sms_svc.cancel_unlock_reminder(user_id=int(user["uid"]), experience_id=experience_id))

    @app.post("/api/hope/reports")
    def api_report(req: ReportReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        return _json_no_store(
            submit_content_report(
                pg,
                app_clock,
                reporter_user_id=int(user["uid"]),
                context_token=req.context_token,
                target_type=req.target_type,
                target_id=req.target_id,
                reason=req.reason,
            )
        )

    @app.post("/api/hope/privacy/delete-mine")
    def api_delete_mine(req: DeleteMineReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        response = _json_no_store(
            delete_own_private_content(
                pg,
                app_clock,
                user_id=int(user["uid"]),
                impact_acknowledged=req.impact_acknowledged, experience_id=req.experience_id,
            )
        )
        return response

    # ---------------- Vendor & Admin Operations ----------------

    @app.post("/api/hope/vendor/activate")
    def api_vendor_activate(req: VendorActivateReq, user: dict[str, Any] = Depends(_current_user)) -> JSONResponse:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用新版私密邀请")
        return _json_no_store(
            activate_vendor_code(
                pg,
                pay_gw,
                cipher,
                app_clock,
                activation_token=req.activation_token,
                user_id=int(user["uid"]),
                openid=str(user["openid"]),
                display_name=req.display_name,
                phone=req.phone,
                real_name=req.real_name,
            )
        )

    @app.post("/api/hope/admin/promo-codes/{code}/attest")
    def api_admin_attest_vendor(code: str, req: VendorAttestationReq, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用运营后台的推广码交付流程")
        ref = req.evidence_ref.strip()
        if len(ref) < 3:
            raise HTTPException(400, "请填写线下核验凭证编号，不填个人证件信息")
        with pg.transaction("api") as conn:
            row = conn.execute("SELECT distributor_id FROM promo_codes WHERE code=%s AND status='BOUND' FOR UPDATE", (code,)).fetchone()
            if not row:
                raise HTTPException(404, "该码未绑定摊主")
            now = app_clock.now_utc()
            conn.execute("UPDATE distributors SET identity_verified=TRUE, updated_at=%s WHERE id=%s", (now, row["distributor_id"]))
            conn.execute("""INSERT INTO audit_events (actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                VALUES ('ADMIN',%s,'VENDOR_IDENTITY_ATTESTED','DISTRIBUTOR',%s,%s,%s)""",
                (str(admin.get("sub","admin")), str(row["distributor_id"]), ref, now))
        return _json_no_store({"code":code,"identity_verified":True})

    @app.get("/api/hope/vendor/promotion/{code}/qr.png")
    def api_vendor_qr(code: str, user: dict[str, Any] = Depends(_current_user)) -> Response:
        with pg.transaction("api") as conn:
            item = conn.execute("""SELECT p.code,p.label FROM promo_codes p
                JOIN distributors d ON d.id=p.distributor_id
                WHERE p.code=%(code)s AND d.openid=%(owner)s AND """ + sellable_code_sql(),
                {"code": code, "owner": user["openid"], "now": app_clock.now_utc()}).fetchone()
            if not item:
                raise HTTPException(404,"推广码不可用")
        _budget_read(user["uid"],"card-render",45)
        url = f"{cfg.public_base_url.rstrip('/')}/q/{item['code']}"
        return Response(render_share_card_qr_png(url=url,header="时光存折 · 摊位推广码",subtitle=item["label"]),
                        media_type="image/png",headers=SECURITY_HEADERS)

    @app.get("/api/hope/vendor/dashboard")
    def api_vendor_dashboard(period:Literal["today","yesterday","week","all","custom"]="today",
                             start:date|None=None,end:date|None=None,
                             payout:Literal["PROCESSING","VERIFY","SETTLED","CANCELLED","NONE"]|None=None,
                             offset:int=Query(0,ge=0,le=100000),limit:int=Query(50,ge=1,le=200),
                             user:dict[str,Any]=Depends(_current_user))->JSONResponse:
        data = get_vendor_dashboard(pg,vendor_openid=str(user["openid"]),offset=offset,limit=limit,
                                    clock=app_clock,period=period,start_on=start,end_on=end,payout=payout)
        return _json_no_store({**data, "viewer_user_id": int(user["uid"]), "observed_at": app_clock.now_utc().isoformat()})

    @app.post(ADMIN_API + "/login")
    async def api_admin_login(request: Request) -> JSONResponse:
        admin_sessions.check_mutation_source(request)
        if request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "请提交 JSON 登录请求")
        try:
            payload = json.loads(await _read_limited_body(request, 4096))
        except _BodyTooLargeError as exc:
            raise HTTPException(413, "登录请求太长") from exc
        except ValueError as exc:
            raise HTTPException(400, "登录请求无效") from exc
        password = payload.get("password") if isinstance(payload, dict) else None
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise HTTPException(400, "登录请求无效")
        return await anyio.to_thread.run_sync(admin_sessions.login, request, password)

    @app.get(ADMIN_API + "/session")
    def api_admin_session(admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store({**admin_sessions.public(admin),"mock":cfg.mock_mode})

    @app.post(ADMIN_API + "/logout")
    def api_admin_logout(admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return admin_sessions.logout(admin)

    @app.get(ADMIN_API + "/ai-capacity")
    def api_capacity(_admin: dict = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(capacity_report(pg, cfg, app_clock))

    @app.post(ADMIN_API + "/ai-capacity")
    def api_set_capacity(req: CapacityChange, admin: dict = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(capacity_report(pg, cfg, app_clock, req, admin["sub"]))

    @app.post("/api/hope/admin/promo-batches")
    def api_admin_create_batch(req: PromoBatchReq, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用新版推广码清单")
        items = create_promo_batch(
            pg,
            cfg,
            app_clock,
            batch_name=req.batch_name,
            prefix=req.prefix,
            count=req.count,
            expires_in_days=req.expires_in_days,
            operator_id=str(admin.get("sub", "admin")),
        )
        return _json_no_store({"items": items})

    @app.get("/api/hope/admin/promo-batches/{batch_name}/zip")
    def api_admin_batch_zip(batch_name: str, _admin: dict[str, Any] = Depends(_require_admin)) -> Response:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用运营后台的推广码交付流程")
        raw = export_promo_batch_zip(pg, cfg, batch_name=batch_name)
        # Fix NIT: safe ASCII fallback + RFC 5987 UTF-8 filename* (supports Chinese batch names without 500!)
        ascii_safe = re.sub(r"[^A-Za-z0-9._-]", "_", batch_name).strip("_") or "batch"
        utf8_quoted = quote(f"hope_{batch_name}.zip", safe="")
        disp = f'attachment; filename="hope_{ascii_safe}.zip"; filename*=UTF-8\'\'{utf8_quoted}'
        return Response(
            content=raw,
            media_type="application/zip",
            headers={**SECURITY_HEADERS, "Content-Disposition": disp},
        )

    @app.post("/api/hope/admin/promo/{code}/disable")
    def api_admin_disable_promo(code: str, req: DisablePromoReq, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        if not cfg.mock_mode:
            raise HTTPException(404, "请使用运营后台的推广码交付流程")
        return _json_no_store(
            disable_promo_code(pg, app_clock, code=code, reason=req.reason, operator_id=str(admin.get("sub", "admin")))
        )

    @app.post("/api/hope/admin/appeals/{appeal_no}/review")
    def api_admin_review_appeal(appeal_no: str, req: ReviewAppealReq, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(
            review_appeal_and_decide(
                pg,
                pay_gw,
                cfg,
                app_clock,
                appeal_no=appeal_no,
                reviewer_id=str(admin.get("sub", "admin")),
                decision=req.decision,
                approved_refund_fen=req.approved_refund_fen,
                refund_basis=req.refund_basis,
                reason=req.reason,
                review_snapshot=(req.split_state, req.remaining_fen),
                resolution_note=req.resolution_note,
            )
        )

    @app.post("/api/hope/admin/orders/{out_trade_no}/recheck-original-split")
    def api_recheck_original_split(out_trade_no: str, admin=Depends(_require_admin)):
        return _json_no_store(recheck_original_split(pg,pay_gw,cfg,app_clock,
                out_trade_no=out_trade_no,operator_id=str(admin["sub"])))

    @app.post("/api/hope/admin/refunds/{out_refund_no}/closed-followup")
    def api_closed_followup(out_refund_no: str, admin=Depends(_require_admin)):
        return _json_no_store(authorize_closed_refund_followup(pg,pay_gw,cfg,app_clock,
                out_refund_no=out_refund_no,operator_id=str(admin["sub"])))

    @app.post("/api/hope/admin/refunds/{out_refund_no}/manual-complete")
    def api_admin_manual_refund(out_refund_no: str, req: ManualRefundCompleteReq, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(
            complete_manual_offline_refund(
                pg,
                app_clock,
                out_refund_no=out_refund_no,
                actual_refund_fen=req.actual_refund_fen,
                manual_voucher=req.manual_voucher,
                operator_id=str(admin.get("sub", "admin")),
                cfg=cfg,
            )
        )

    @app.post("/api/hope/admin/orders/{out_trade_no}/recheck-residual")
    def api_admin_recheck_residual(out_trade_no:str,admin:dict[str,Any]=Depends(_require_admin))->JSONResponse:
        return _json_no_store(recheck_exhausted_residual_unfreeze(pg,pay_gw,cfg,app_clock,
            out_trade_no=out_trade_no,operator_id=str(admin.get("sub","admin"))))

    @app.post("/api/hope/admin/refunds/{out_refund_no}/resume-original")
    def api_admin_resume_original_refund(out_refund_no: str, admin: dict[str, Any]=Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(resume_original_refund(pg,pay_gw,cfg,app_clock,
            out_refund_no=out_refund_no,operator_id=str(admin.get("sub","admin"))))

    @app.post("/api/hope/admin/refunds/{out_refund_no}/reconcile")
    def api_admin_reconcile_refund(out_refund_no: str, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(
            reconcile_refund_now(
                pg,
                pay_gw,
                cfg,
                app_clock,
                out_refund_no=out_refund_no,
                operator_id=str(admin.get("sub", "admin")),
            )
        )

    def _channel_check_order(order_no: str):
        with pg.transaction("api") as conn:
            order = conn.execute("""SELECT o.*,s.out_order_no AS split_no,s.receiver_openid,s.amount_fen AS split_fen,
                s.wx_detail_id AS split_detail_id,s.wx_order_id AS split_channel_no,s.channel_event_at AS split_channel_at
                FROM orders o LEFT JOIN profit_sharing_intents s ON s.order_id=o.id
                WHERE (o.out_trade_no=%s OR o.vendor_case_ref::text=%s)
                AND o.payment_mchid=%s AND o.payment_appid=%s""",
                (order_no,order_no,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
        if not order:
            raise HTTPException(404,"找不到当前商户原单")
        return order

    @app.post("/api/hope/admin/orders/{order_no}/channel-check")
    def api_admin_channel_check(order_no: str, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        # Provider query only. Never route data to payment callbacks, enqueue work,
        # change an order, or expose payer/receiver identities or raw payloads.
        from .channel_check import inspect_channels, session_reference

        order = _channel_check_order(order_no)
        payment,split=inspect_channels(pay_gw,order,cfg)
        seen=app_clock.now_utc()
        result={"order_no":order["out_trade_no"],"checked_at":seen.isoformat(),"mock":cfg.mock_mode,
                "payment":payment,"split":split,"operator_session":session_reference(admin["cookie_digest"])}
        with pg.transaction("api") as conn:
            conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
              VALUES ('ADMIN',%s,'ORDER_CHANNEL_CHECK','ORDER',%s,%s::jsonb,%s)""",
              (str(admin["sub"]),order["out_trade_no"],json.dumps(result),seen))
        return _json_no_store(result)

    @app.get("/api/hope/admin/orders/{order_no}/channel-check")
    def api_admin_check_history(order_no: str,admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        order=_channel_check_order(order_no)
        with pg.transaction("api") as conn:
            rows=conn.execute("""SELECT metadata_json,created_at FROM audit_events
               WHERE actor_type='ADMIN' AND event_type='ORDER_CHANNEL_CHECK' AND resource_type='ORDER'
                 AND resource_id=%s ORDER BY id DESC LIMIT 20""",(order["out_trade_no"],)).fetchall()
        return _json_no_store({"items":[dict(row["metadata_json"],checked_at=row["created_at"].isoformat())
                                        for row in rows]})

    @app.post("/api/hope/admin/orders/{out_trade_no}/verify-original-payment")
    def api_admin_verify_original_payment(out_trade_no: str, admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(verify_legacy_paid_order(pg,pay_gw,cfg,app_clock,out_trade_no=out_trade_no,
                              operator_id=str(admin["sub"])))

    @app.get("/api/hope/admin/orders/{out_trade_no}/review-followups")
    def api_admin_review_followups(out_trade_no:str,admin:dict[str,Any]=Depends(_require_admin)):
        with pg.transaction("api") as c:
            row=c.execute("SELECT 1 FROM orders WHERE out_trade_no=%s AND payment_mchid=%s AND payment_appid=%s",
                          (out_trade_no,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
            if not row: raise HTTPException(404,"找不到原单")
            rows=c.execute("""SELECT actor_id,metadata_json,created_at FROM audit_events WHERE
                event_type='ORIGINAL_REVIEW_FOLLOWUP' AND resource_type='ORDER' AND resource_id=%s
                ORDER BY id DESC LIMIT 20""",(out_trade_no,)).fetchall()
        return _json_no_store({"items":[dict(r["metadata_json"],operator=r["actor_id"],
            checked_at=r["created_at"].isoformat()) for r in rows]})

    @app.post("/api/hope/admin/orders/{out_trade_no}/review-followups")
    def api_admin_add_review_followup(out_trade_no:str,req:OriginalReviewFollowupReq,
                                      admin:dict[str,Any]=Depends(_require_admin)):
        now=app_clock.now_utc()
        if not req.next_check_at.tzinfo or not now<req.next_check_at<=now+timedelta(days=31):
            raise HTTPException(422,"复核时间应在未来31天内")
        with pg.transaction("api") as c:
            order=c.execute("""SELECT id,pay_status FROM orders WHERE out_trade_no=%s AND payment_mchid=%s AND payment_appid=%s
                              FOR SHARE""",(out_trade_no,cfg.wxpay_mchid,cfg.wx_appid)).fetchone()
            if not order: raise HTTPException(404,"找不到原单")
            if req.kind=="SHORT_REFUND":
                ok=c.execute("""SELECT 1 FROM refunds WHERE order_id=%s AND out_refund_no=%s
                     AND status='SHORT_REFUND_REVIEW'""",(order["id"],req.original_ref)).fetchone()
            elif req.kind=="RESIDUAL_UNFREEZE":
                ok=c.execute("""SELECT 1 FROM profit_sharing_intents WHERE order_id=%s
                    AND unfreeze_out_order_no IS NOT NULL AND NOT unfreeze_executed
                    AND (unfreeze_channel_closed_at IS NOT NULL OR EXISTS (SELECT 1 FROM background_jobs j
                        WHERE j.dedupe_key='split_unfreeze:'||%s AND j.status='FAILED'))""",
                    (order["id"],out_trade_no)).fetchone() if req.original_ref==out_trade_no else None
            else:
                ok=c.execute("""SELECT 1 FROM background_jobs WHERE status='FAILED'
                    AND job_type='ORDER_EXPIRE_SYNC' AND dedupe_key='order_expire:'||%s""",(out_trade_no,)).fetchone() if (
                    req.original_ref==out_trade_no and order["pay_status"]=="UNPAID") else None
            if not ok: raise HTTPException(409,"原单当前无需这项跟进，请刷新")
            meta={"kind":req.kind,"state":req.state,"original_ref":req.original_ref,
                  "evidence_ref":req.evidence_ref,"next_check_at":req.next_check_at.isoformat()}
            c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,metadata_json,created_at)
                         VALUES('ADMIN',%s,'ORIGINAL_REVIEW_FOLLOWUP','ORDER',%s,%s::jsonb,%s)""",
                      (str(admin["sub"]),out_trade_no,json.dumps(meta),now))
        return _json_no_store({"recorded":True,"financial_state_changed":False})

    @app.post("/api/hope/admin/orders/{out_trade_no}/recheck-close")
    def api_admin_recheck_close(out_trade_no: str, admin: dict[str,Any]=Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(retry_failed_close_review(pg,pay_gw,cfg,app_clock,out_trade_no,str(admin["sub"])))

    @app.get("/api/hope/admin/financial-review-queue")
    def api_admin_financial_queue(start: date | None = None,end: date | None = None,
                                  vendor_id: int | None = Query(None,ge=1),reason: str | None = Query(None,max_length=64),
                                  admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(get_financial_review_queue(pg,cfg,start=start,end=end,vendor_id=vendor_id,reason=reason))

    @app.get("/api/hope/admin/reconciliation")
    def api_admin_reconciliation(day: date | None = None, offset: int = Query(0, ge=0), admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        return _json_no_store(get_daily_reconciliation(pg, operator_id=str(admin.get("sub", "admin")), clock=app_clock, day=day, offset=offset))

    @app.get("/api/hope/admin/cash-flow")
    def api_admin_cash_flow(
        day: date | None = None, offset: int = Query(0, ge=0), undated: bool = False,
        _admin: dict[str, Any] = Depends(_require_admin),
    ) -> JSONResponse:
        return _json_no_store(get_cash_flow(pg, clock=app_clock, day=day, offset=offset, undated=undated))

    @app.get("/api/hope/admin/metrics")
    def api_admin_metrics(batch_id:int|None=Query(None,ge=1), batch:str|None=Query(None,max_length=60),
                          code:str|None=Query(None,max_length=64), vendor_id:int|None=Query(None,ge=1),
                          _admin: dict[str, Any] = Depends(_require_admin)) -> JSONResponse:
        # The toolbar shares these scoped inventory counts with its inventory
        # list; the financial/traffic funnel itself remains global.
        scope = {"batch_id":batch_id,"batch":batch,"code":code,"vendor_id":vendor_id}
        return _json_no_store(get_funnel_metrics(pg,app_clock,inventory_filters=scope))

    from .support_cases import merchant_refunds, register_support_cases

    register_support_cases(app, pg, app_clock, _current_user, _require_admin, _json_no_store, STATIC_DIR, SECURITY_HEADERS, public_ui.page)
    register_codes(app, pg=pg, cfg=cfg, clock=app_clock, gateway=pay_gw,
                   admin_dep=_require_admin, user_dep=_current_user)
    @app.post("/api/hope/admin/experiences/{eid}/retry-expiry-cleanup")
    def retry_expiry_cleanup(eid:int, seat_id:int|None=Query(None,gt=0), operator=Depends(_require_admin)):
        with pg.transaction() as c:
            now=app_clock.now_utc()
            job=c.execute("""SELECT j.id,j.status,COALESCE(s.write_deadline_at,e.write_deadline_at) AS write_deadline_at
                FROM experiences e JOIN background_jobs j ON j.job_type='EXPERIENCE_DEADLINE_CLEANUP'
                LEFT JOIN seats s ON s.experience_id=e.id AND s.write_deadline_at IS NOT NULL
                    AND j.dedupe_key='deadline_cleanup:'||e.id||':seat:'||s.id
                    AND j.payload_json=jsonb_build_object('experience_id',e.id,'seat_id',s.id)
                WHERE e.id=%s AND (%s::bigint IS NULL OR s.id=%s) AND
                  ((j.dedupe_key='deadline_cleanup:'||e.id AND j.payload_json=jsonb_build_object('experience_id',e.id))
                    OR s.id IS NOT NULL)
                ORDER BY (j.status='FAILED' AND COALESCE(s.write_deadline_at,e.write_deadline_at)<=%s) DESC,
                    (j.status='FAILED') DESC, j.id LIMIT 1 FOR UPDATE OF j""",(eid,seat_id,seat_id,now)).fetchone()
            if not job:raise HTTPException(404,"没有原到期清理任务")
            now=app_clock.now_utc()
            if job["status"] in ("PENDING","RUNNING","SUCCEEDED"):return {"status":job["status"],"requeued":False}
            if job["status"]!="FAILED" or job["write_deadline_at"]>now:raise HTTPException(409,"暂不可重试")
            c.execute("""UPDATE background_jobs SET attempts=0,status='PENDING',run_after=%s,updated_at=%s,
                       last_error='',lease_version=lease_version+1,lease_owner='',lease_until=NULL WHERE id=%s""",(now,now,job["id"]))
            c.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                VALUES('ADMIN',%s,'CLEANUP_REQUEUED','EXPERIENCE',%s,'DEADLINE_CLEANUP_ONLY',%s)""",(operator["sub"],str(eid),now))
            return {"status":"PENDING","requeued":True}

    from .privacy_cases import register_privacy_cases
    register_privacy_cases(app,pg,app_clock,_current_user,_require_admin)
    from .reporting import install_reports
    from .desk import register_desk
    register_desk(app, pg, cfg, app_clock, pay_gw, _require_admin)
    install_reports(app, pg, app_clock, _require_admin, _current_user)

    return app
