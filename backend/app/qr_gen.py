from __future__ import annotations

import io
import zipfile
from typing import Iterable

import qrcode
from PIL import Image, ImageDraw, ImageFont


def render_qr_png(url: str, label: str) -> bytes:
    """生成高清晰度二维码 PNG，并在底部附带可读短号 label（如 A0001）。"""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=14,
        border=3,
    )
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="#111111", back_color="#FFFFFF").convert("RGB")

    width, height = qr_img.size
    footer_height = 68
    canvas = Image.new("RGB", (width, height + footer_height), "#FFFFFF")
    canvas.paste(qr_img, (0, 0))

    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=32)
    except TypeError:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), label, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = max((width - text_w) // 2, 10)
    y = height + max((footer_height - text_h) // 2 - 4, 4)
    draw.text((x, y), label, fill="#222222", font=font)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def build_qr_zip(items: Iterable[tuple[str, str, str]]) -> bytes:
    """将一批 (label, code, url) 打包成 ZIP 字节流，附带 CSV 清单。"""
    buf = io.BytesIO()
    csv_lines = ["label,code,url"]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for label, code, url in items:
            safe_label = label or code
            png_bytes = render_qr_png(url=url, label=safe_label)
            zf.writestr(f"{safe_label}.png", png_bytes)
            csv_lines.append(f"{safe_label},{code},{url}")
        zf.writestr("codes_manifest.csv", "\n".join(csv_lines).encode("utf-8-sig"))
    return buf.getvalue()
