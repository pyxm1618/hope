from __future__ import annotations

import csv
import io
import re
import unicodedata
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


def _sheet_cell(value: str) -> str:
    # CSV quoting preserves commas and newlines; neutralize leading formula operators.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t","\r","\n")) else value


def build_qr_zip(items: Iterable[tuple[str, str, str]]) -> bytes:
    buf = io.BytesIO()
    manifest=io.StringIO(newline="")
    rows=csv.writer(manifest)
    rows.writerow(("label","code","url"))
    used=set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for label, code, url in items:
            label=label or code
            name=re.sub(r"[^A-Za-z0-9_-]+","_",unicodedata.normalize("NFKC",label)).strip("_-")[:80]
            name = name or re.sub(r"[^A-Za-z0-9_-]+","_",code)[:80] or "qr"
            member=name+".png"
            while member.casefold() in used:
                member=name+"_"+str(len(used)+1)+".png"
                if member.casefold() in used:
                    name+="_"
            used.add(member.casefold())
            zf.writestr(member,render_qr_png(url=url,label=label))
            rows.writerow(tuple(map(_sheet_cell,(label,code,url))))
        zf.writestr("codes_manifest.csv",manifest.getvalue().encode("utf-8-sig"))
    return buf.getvalue()
