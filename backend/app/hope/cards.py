from __future__ import annotations

import hashlib
import io
import secrets
import threading
import time
from typing import Any

import httpx
import qrcode
from PIL import Image, ImageDraw, ImageFont

from .config import HopeSettings


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def render_commemorative_ticket_png(
    *,
    ticket_no: str,
    unlock_date: str,
    remaining_days: int,
    home_url: str,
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
    f_title = _load_font(34)
    f_sub = _load_font(22)
    f_meta = _load_font(20)

    draw.text((56, 56), "HOPE NEW YEAR WISH", fill="#18181B", font=f_title)
    draw.text((56, 110), f"TICKET NO: {ticket_no}", fill="#52525B", font=f_sub)
    draw.text((56, 152), f"UNLOCK DATE: {unlock_date} 00:00 (Beijing)", fill="#18181B", font=f_sub)
    draw.text((56, 194), f"DAYS REMAINING AT SEAL: {remaining_days} DAYS", fill="#B45309", font=f_sub)

    draw.line([(56, 248), (width - 56, 248)], fill="#E4E4E7", width=2)

    qr_x = (width - qr_size) // 2
    qr_y = 285
    canvas.paste(qr_img, (qr_x, qr_y))

    draw.text((56, 600), "Scan in WeChat to open My Wishes on unlock day.", fill="#3F3F46", font=f_meta)
    draw.text((56, 636), "Free to open. Private to your original WeChat.", fill="#71717A", font=f_meta)
    draw.text((56, 740), f"HOME: {home_url}", fill="#A1A1AA", font=_load_font(16))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def render_share_card_qr_png(*, url: str, header: str, subtitle: str) -> bytes:
    """Render a long-press-saveable QR PNG for invite / gift / blessing / reminder cards (zero body text)."""
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#111827", back_color="#FFFFFF").convert("RGB").resize((300, 300))

    width, height = 560, 560
    canvas = Image.new("RGB", (width, height), "#FFFFFF")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([(16, 16), (width - 16, height - 16)], outline="#E5E7EB", width=2)
    draw.text((40, 36), header[:40], fill="#111827", font=_load_font(26))
    draw.text((40, 76), subtitle[:60], fill="#6B7280", font=_load_font(18))
    canvas.paste(qr_img, ((width - 300) // 2, 130))
    draw.text((40, 468), "Long-press or scan in WeChat", fill="#4B5563", font=_load_font(18))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


class JsapiTicketCache:
    """Fix I02: Fetches and caches Official Account jsapi_ticket in memory for production JS-SDK signing."""

    def __init__(self, cfg: HopeSettings) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._ticket = ""
        self._expires_at = 0.0

    def get_ticket(self) -> str:
        if self.cfg.mock_mode:
            return "mock_jsapi_ticket"
        now = time.monotonic()
        with self._lock:
            if self._ticket and now < self._expires_at - 120:
                return self._ticket

        # External WeChat API call OUTSIDE lock
        with httpx.Client(timeout=6.0) as client:
            tok_resp = client.get(
                "https://api.weixin.qq.com/cgi-bin/token",
                params={"grant_type": "client_credential", "appid": self.cfg.wx_appid, "secret": self.cfg.base.wx_appsecret},
            )
            tok_resp.raise_for_status()
            tok_data = tok_resp.json()
            access_token = str(tok_data.get("access_token") or "")
            if not access_token:
                raise RuntimeError("获取微信 access_token 失败")

            t_resp = client.get(
                "https://api.weixin.qq.com/cgi-bin/ticket/getticket",
                params={"access_token": access_token, "type": "jsapi"},
            )
            t_resp.raise_for_status()
            t_data = t_resp.json()
            ticket = str(t_data.get("ticket") or "")
            ttl = int(t_data.get("expires_in") or 7200)
            if not ticket:
                raise RuntimeError("获取微信 jsapi_ticket 失败")

        with self._lock:
            self._ticket = ticket
            self._expires_at = time.monotonic() + ttl
            return self._ticket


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
