from __future__ import annotations

import hashlib
from pathlib import Path
from functools import lru_cache
import io
import logging
import secrets
import threading
import time
from typing import Any

import httpx
import qrcode
from PIL import Image, ImageDraw, ImageFont

from .config import HopeSettings


class _WeChatCredentialLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # HTTPX logs full URLs at INFO even when our own exception handling is
        # sanitized. These two requests carry credentials in their query string.
        text = record.getMessage()
        if "api.weixin.qq.com" in text and ("secret=" in text or "access_token=" in text):
            record.msg = "WeChat upstream HTTP request (credential-bearing URL omitted)"
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(_WeChatCredentialLogFilter())


@lru_cache(maxsize=24)
def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Match the production image's Chinese face; offline Mac previews use
    # a Simplified Chinese font, never a Latin/default font rendering tofu.
    for path,index in (("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",2),
                       ("/System/Library/Fonts/Hiragino Sans GB.ttc",0),
                       ("/System/Library/Fonts/PingFang.ttc",0),
                       *((str(f),0) for f in Path("/System/Library/AssetsV2/com_apple_MobileAsset_Font8").glob("*.asset/AssetData/PingFang.ttc"))):
        try:
            return ImageFont.truetype(path,size,index=index)
        except OSError:
            continue
    raise RuntimeError("中文卡片字体未安装：请在发布镜像配置 Noto CJK SC")


def render_commemorative_ticket_png(
    *,
    ticket_no: str,
    unlock_date: str,
    remaining_days: int,
    home_url: str,
    generated: bool = False,
) -> bytes:
    """
    Generate a body-free commemorative ticket PNG with fixed /h5 home QR code.
    Contains ONLY ticket_no, unlock_date, remaining_days, and /h5 URL.
    NEVER contains wish text, session tokens, payment params, or OpenID.
    """
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=2)
    qr.add_data(home_url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#18181B", back_color="#FFFFFF").convert("RGB")
    qr_size = 280
    qr_img = qr_img.resize((qr_size, qr_size))

    width, height = 640, 820
    canvas = Image.new("RGB", (width, height), "#FAF8F5")
    draw = ImageDraw.Draw(canvas)

    # Ticket border
    draw.rectangle([(24, 24), (width - 24, height - 24)], outline="#D4A373", width=3)

    f_title, f_sub, f_meta = _load_font(34), _load_font(22), _load_font(20)

    draw.text((56, 56), "时光存折 · 回访凭证", fill="#18181B", font=f_title)
    draw.text((56, 110), f"编号  {ticket_no}", fill="#52525B", font=f_sub)
    draw.text((56, 152), f"开封日  {unlock_date} 00:00（北京时间）", fill="#18181B", font=f_sub)
    draw.text((56, 194), f"{'制卡' if generated else '封存'}时距开封还有 {remaining_days} 天", fill="#B45309", font=f_sub)

    draw.line([(56, 248), (width - 56, 248)], fill="#E4E4E7", width=2)

    qr_x = (width - qr_size) // 2
    qr_y = 285
    canvas.paste(qr_img, (qr_x, qr_y))

    draw.text((56, 600), "开封当天用原微信扫一扫，进入「历史记录」免费开封。", fill="#3F3F46", font=f_meta)
    draw.text((56, 636), "换手机也请登录原微信，从相册选择这张图识别二维码。", fill="#71717A", font=f_meta)
    draw.text((56, 740), "时光存折", fill="#A1A1AA", font=_load_font(16))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def render_invite_qr_png(*, url: str, sender: str, deadline: str, unlock_date: str, claim_write_days: int | None = None) -> bytes:
    """Private invite image: explicitly allowed metadata and an invite QR; no messages or identity keys."""
    from PIL.PngImagePlugin import PngInfo

    font=_load_font

    sender=" ".join(sender.split())[:40] or "朋友"
    rows=[("邀请你一起许愿",font(28)),("这份我已经付好了",font(20)),("发件人："+sender,font(20)),
          (("领取截止：" if claim_write_days else "填写截止：")+deadline+"（北京时间）",font(18)),
          *([(f"领取后 {claim_write_days} 天内写完愿望和回赠。",font(18))] if claim_write_days else []),
          ("开封日："+unlock_date+" 00:00（北京时间）",font(18))]
    qr=qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H,box_size=8,border=4)
    qr.add_data(url); qr.make(fit=True)
    image=Image.new("RGB",(640,620),"#FFFFFF")
    draw=ImageDraw.Draw(image)
    y=30
    for label, face in rows:
        remaining=label
        while remaining:
            pos=len(remaining)
            while pos>1 and draw.textlength(remaining[:pos],font=face)>550:
                pos-=1
            draw.text((36,y),remaining[:pos],font=face,fill="#111827")
            remaining=remaining[pos:]
            y+=32
        y+=5
    square=qr.make_image(fill_color="#111827",back_color="#FFFFFF").convert("RGB").resize((320,320),Image.Resampling.NEAREST)
    # A true invite PNG includes text, unlike the 560px generic card. Preserve
    # its complete, long-pressable image; extra text grows the canvas rather
    # than changing the fixed 90px bottom inset of the 320px QR.
    top = max(210, y + 10)
    if top > 210:
        taller = Image.new("RGB", (640, top + 320 + 90), "#FFFFFF")
        taller.paste(image, (0, 0))
        image = taller
    image.paste(square, (160, top))
    info=PngInfo()
    for key,value in (("Sender",sender),("DeadlineBeijing",deadline),("UnlockDateBeijing",unlock_date)):
        info.add_itxt(key,value)
    buf=io.BytesIO()
    image.save(buf,format="PNG",pnginfo=info)
    return buf.getvalue()


def render_return_qr_png(*, url: str) -> bytes:
    """Keep a four-module quiet zone even when the return code is on artwork."""
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=12, border=4)
    qr.add_data(url)
    buf = io.BytesIO()
    qr.make_image(fill_color="black", back_color="#fcf3ea").save(buf, format="PNG")
    return buf.getvalue()


def render_compact_qr_png(*, url: str) -> bytes:
    """Render a screen-sized preview without resampling a printed card."""
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=2, border=4)
    qr.add_data(url)
    square = qr.make_image(fill_color="#111827", back_color="#FFFFFF").convert("RGB")
    size = max(82, square.width)
    canvas = Image.new("RGB", (size, size), "#FFFFFF")
    inset = (size - square.width) // 2
    canvas.paste(square, (inset, inset))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


@lru_cache(maxsize=1)
def _invite_paper() -> Image.Image:
    # Only this blank template (built by scripts/build_invite_paper.cjs) is shared.
    with Image.open(Path(__file__).with_name("invite-paper.webp")) as paper:
        return paper.convert("RGBA")


@lru_cache(maxsize=16)
def _invite_font(size: int, bold: bool = False):
    style = "Bold" if bold else "Regular"
    for path, index in ((f"/usr/share/fonts/opentype/noto/NotoSerifCJK-{style}.ttc", 2),
                        ("/System/Library/Fonts/Supplemental/Songti.ttc", 1 if bold else 6)):
        if Path(path).is_file():
            return ImageFont.truetype(path, size, index=index)
    return _load_font(size)


def render_invite_card_png(*, url: str, sender: str, recipient: str, deadline: str, opening: str) -> bytes:
    """The full 3x invitation for native image menus. Never accept a message or memo."""
    canvas = _invite_paper().copy()
    draw = ImageDraw.Draw(canvas)

    def label(text, x, y, size, width, *, bold=False, anchor="mm"):
        text = " ".join(text.split())
        font = _invite_font(size, bold)
        measured = draw.textlength(text, font=font)
        if measured > width:
            font = _invite_font(int(size * width / measured), bold)
        draw.text((x, y), text, font=font, fill="#810e1c" if bold else "#502718", anchor=anchor)

    label(recipient, 525, 153, 105, 795, bold=True)
    label("—  " + sender, 894, 834, 60, 786, anchor="rm")
    label(deadline, 525, 960, 48, 876)
    label(opening, 525, 1038, 48, 876)
    # Keep each module an integer number of pixels and retain the quiet zone.
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=4)
    qr.add_data(url)
    square = qr.make_image(fill_color="#111827", back_color="#ffffff").convert("RGB")
    side = (264 // square.width) * square.width
    canvas.paste(square.resize((side, side), Image.Resampling.NEAREST), (360 - side // 2, 1206 - side // 2))
    buf = io.BytesIO()
    # Reserve one transparent palette entry for the rounded corners. The
    # indexed PNG keeps the full dimensions without a multi-MB mobile fetch.
    indexed = canvas.convert("RGB").quantize(colors=255)
    indexed.putpalette(bytes(indexed.getpalette()).ljust(256 * 3, b"\x00"))
    indexed.paste(255, (0, 0, *canvas.size), canvas.getchannel("A").point(lambda a: 255 if a < 128 else 0))
    indexed.save(buf, format="PNG", transparency=255, compress_level=3)
    return buf.getvalue()


def render_share_card_qr_png(*, url: str, header: str, subtitle: str) -> bytes:
    """Render a long-press-saveable QR PNG for invitation and reminder cards (zero body text)."""
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#111827", back_color="#FFFFFF").convert("RGB").resize((300, 300))

    width, height = 560, 560
    canvas = Image.new("RGB", (width, height), "#FFFFFF")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([(16, 16), (width - 16, height - 16)], outline="#E5E7EB", width=2)
    def fit(text, font):
        text=" ".join(text.split())
        if draw.textlength(text,font=font)<=width-80:
            return text
        lo,hi=0,len(text)
        while lo<hi:
            mid=(lo+hi+1)//2
            if draw.textlength(text[:mid]+"…",font=font)<=width-80:
                lo=mid
            else:
                hi=mid-1
        return text[:lo]+"…"
    draw.text((40, 36), fit(header,_load_font(26)), fill="#111827", font=_load_font(26))
    draw.text((40, 76), fit(subtitle,_load_font(18)), fill="#6B7280", font=_load_font(18))
    canvas.paste(qr_img, ((width - 300) // 2, 130))
    draw.text((40, 468), "长按保存，或在微信中扫码", fill="#4B5563", font=_load_font(18))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


class JsapiTicketError(Exception):
    """Sanitized error raised when fetching Official Account JSAPI ticket fails. NEVER contains secrets/URLs."""


class JsapiTicketCache:
    """
    Fixes R01 & I05:
    - Single-flight refresh lock coalesces concurrent ticket refreshes into ONE upstream call.
    - Sanitizes ALL HTTP/upstream failures so WX_APPSECRET and access_token are NEVER leaked in exceptions or logs!
    """

    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._ticket = ""
        self._expires_at = 0.0
        self._retry_after = 0.0

    def get_ticket(self) -> str:
        if self.cfg.mock_mode:
            return "mock_jsapi_ticket"
        now = time.monotonic()
        with self._lock:
            if self._ticket and now < self._expires_at - 120:
                return self._ticket
            if now < self._retry_after:
                raise JsapiTicketError("WX_UPSTREAM_UNAVAILABLE")

        # Only one upstream refresh at a time; waiting callers have a bounded wait.
        if not self._refresh_lock.acquire(timeout=12.0):
            raise JsapiTicketError("WX_TICKET_REFRESH_BUSY")
        try:
            # Double-check cache after acquiring single-flight refresh lock
            now = time.monotonic()
            with self._lock:
                if self._ticket and now < self._expires_at - 120:
                    return self._ticket
                if now < self._retry_after:
                    raise JsapiTicketError("WX_UPSTREAM_UNAVAILABLE")

            try:
                with httpx.Client(timeout=6.0, trust_env=False, follow_redirects=False) as client:
                    tok_resp = client.post(
                        "https://api.weixin.qq.com/cgi-bin/stable_token",
                        json={"grant_type": "client_credential", "appid": self.cfg.wx_appid,
                              "secret": self.cfg.base.wx_appsecret, "force_refresh": False},
                    )
                    if tok_resp.status_code != 200:
                        raise JsapiTicketError(f"WX_TOKEN_HTTP_{tok_resp.status_code}")
                    tok_data = tok_resp.json()
                    if not isinstance(tok_data, dict) or tok_data.get("errcode"):
                        # Never echo vendor-controlled strings, even an errcode.
                        raise JsapiTicketError("WX_TOKEN_INVALID_RESPONSE")
                    access_token = tok_data.get("access_token")
                    if not isinstance(access_token, str) or not access_token:
                        raise JsapiTicketError("WX_TOKEN_EMPTY")

                    t_resp = client.get(
                        "https://api.weixin.qq.com/cgi-bin/ticket/getticket",
                        params={"access_token": access_token, "type": "jsapi"},
                    )
                    if t_resp.status_code != 200:
                        raise JsapiTicketError(f"WX_TICKET_HTTP_{t_resp.status_code}")
                    t_data = t_resp.json()
                    if not isinstance(t_data, dict) or t_data.get("errcode"):
                        raise JsapiTicketError("WX_TICKET_INVALID_RESPONSE")
                    ticket = t_data.get("ticket")
                    ttl = t_data.get("expires_in")
                    if not isinstance(ticket, str) or not ticket:
                        raise JsapiTicketError("WX_TICKET_EMPTY")
                    if not isinstance(ttl, int) or isinstance(ttl, bool) or not 180 <= ttl <= 7200:
                        raise JsapiTicketError("WX_TICKET_INVALID_TTL")
            except JsapiTicketError:
                with self._lock:
                    self._retry_after = time.monotonic() + 5.0
                raise
            except Exception:
                with self._lock:
                    self._retry_after = time.monotonic() + 5.0
                raise JsapiTicketError("WX_UPSTREAM_UNAVAILABLE") from None

            with self._lock:
                self._ticket = ticket
                self._expires_at = time.monotonic() + ttl
                self._retry_after = 0.0
                return self._ticket
        finally:
            self._refresh_lock.release()


def build_jssdk_signature(cfg: HopeSettings, *, page_url: str, jsapi_ticket: str = "") -> dict[str, Any]:
    """Generate WeChat JS-SDK config payload for top-right share menu."""
    if not cfg.mock_mode and not jsapi_ticket.strip():
        raise ValueError("生产模式生成 JS-SDK 签名必须提供有效的 jsapi_ticket")
    nonce_str = secrets.token_hex(8)
    timestamp = int(time.time())
    clean_url = page_url.split("#", 1)[0]
    ticket = jsapi_ticket.strip() if jsapi_ticket.strip() else "mock_jsapi_ticket"
    raw = f"jsapi_ticket={ticket}&noncestr={nonce_str}&timestamp={timestamp}&url={clean_url}"
    signature = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return {
        "appId": cfg.wx_appid,
        "timestamp": timestamp,
        "nonceStr": nonce_str,
        "signature": signature,
        "mock": cfg.mock_mode,
        "jsApiList": ["updateAppMessageShareData", "updateTimelineShareData"],
    }
