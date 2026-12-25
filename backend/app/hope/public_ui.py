"""Snapshot only explicitly allowed, non-personal front-end bytes at startup."""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import posixpath
import re
from pathlib import Path

from fastapi import HTTPException, Request, Response


def _gzip_allowed(request: Request) -> bool:
    for coding in request.headers.get("accept-encoding", "").lower().split(","):
        match = re.fullmatch(r"\s*gzip\s*(?:;\s*q=([01](?:\.\d{0,3})?))?\s*", coding)
        if match and 0 < float(match.group(1) or 1) <= 1:
            return True
    return False


class PublicUi:
    def __init__(self, root: Path, assets: set[str], media_types: dict[str, str], security: dict[str, str],
                 *, pages: dict[str, str]):
        self.media_types = media_types
        self.security = security
        self.public_headers = {k: v for k, v in security.items() if k not in {"Cache-Control", "Pragma"}}
        self.public_headers["Cache-Control"] = "public, max-age=31536000, immutable"
        self.public_headers["Vary"] = "Accept-Encoding"
        raw = {name: (root / name).read_bytes() for name in sorted(assets)}
        # Include transformation revision so the same URL always means the same bytes.
        digest = hashlib.sha256(b"hope-ui-content-v2\0")
        for key, payload in raw.items():
            digest.update(key.encode() + b"\0" + payload)
        self.version = digest.hexdigest()[:24]
        self.stable = {name: hashlib.sha256(payload).hexdigest()[:24] for name, payload in raw.items()
                       if not name.endswith((".js", ".css"))}
        paths = {name: self.path(name) for name in self.stable}

        def css(name: str) -> bytes:
            source = raw[name].decode("utf-8")

            def replace(match):
                url = (match.group(1) or match.group(2) or match.group(3)).strip()
                if url.startswith("/h5/static/"):
                    key = url.removeprefix("/h5/static/")
                elif url.startswith(("/", "#", "data:")) or "://" in url:
                    return match.group()
                else:
                    key = posixpath.normpath(posixpath.join(posixpath.dirname(name), url))
                return f'url("{paths[key]}")' if key in paths else match.group()
            return re.sub(r'url\(\s*(?:"([^"]*)"|\'([^\']*)\'|([^)]*))\s*\)', replace, source).encode("utf-8")

        self.payloads = {name: css(name) if name.endswith(".css") else raw[name] for name in raw}
        # Preserve the exact base-layer ordering while removing the three dependent
        # network discoveries. No unused-style or frozen-style deletion.
        if "j/legacy.css" in self.payloads:
            self.payloads["j/legacy.css"] = b"@layer base {\n" + b"\n".join(
                css(key) for key in ("styles.css", "velvet.css", "velvet-motion.css")) + b"\n}"
        # Include actual transformed CSS in the fingerprint, not only the
        # original files: a future renderer change cannot reuse old URLs.
        for name, payload in self.payloads.items():
            if name.endswith(".css"):
                digest.update(name.encode() + b"\0" + payload)
        self.version = digest.hexdigest()[:24]
        self.compressed = {name: gzip.compress(payload, compresslevel=6, mtime=0)
                           for name, payload in self.payloads.items() if name.endswith((".js", ".css", ".svg", ".txt"))}
        self.pages = {}
        for name, page in pages.items():
            # Different entries use the same allowlist; HTML is always no-store.
            page = page.replace("/h5/cases.js", "/h5/static/cases.js").replace("/h5/admin/bills.js", "/h5/static/bills.js")
            page = re.sub(r"/h5/static/([A-Za-z0-9_./-]+)",
                          lambda m: self.path(m.group(1)) if m.group(1) in raw else m.group(), page)
            # Only the consumer uses the full artwork manifest. Independent
            # operator/case/activation screens need the icon sprite at most.
            page_paths = paths if name == "index.html" else (
                {"j/assets/marks.svg": paths["j/assets/marks.svg"]}
                if "j/assets/marks.svg" in paths and "j/icons.js" in page else {})
            if page_paths:
                asset_meta = '<meta name="hope-asset-map" content="' + html.escape(
                    json.dumps(page_paths, separators=(",", ":")), quote=True) + '">'
                page = page.replace('<meta name="viewport"', asset_meta + '<meta name="viewport"', 1)
            payload = page.encode("utf-8")
            self.pages[name] = (payload, gzip.compress(payload, compresslevel=6, mtime=0))

    def path(self, name: str) -> str:
        return f"/h5/static/v/{self.stable.get(name, self.version)}/{name}"

    def page(self, request: Request, name: str) -> Response:
        raw, compressed = self.pages[name]
        headers = {**self.security, "Vary": "Accept-Encoding"}
        if _gzip_allowed(request):
            return Response(compressed, media_type="text/html", headers={**headers, "Content-Encoding": "gzip"})
        return Response(raw, media_type="text/html", headers=headers)

    def asset(self, request: Request, version: str, name: str) -> Response:
        if name not in self.payloads or version not in {self.version, self.stable.get(name)}:
            raise HTTPException(404, "静态资源不存在")
        headers = dict(self.public_headers)
        payload = self.payloads[name]
        media = self.media_types[name.rsplit(".", 1)[-1]]
        if name.endswith(".mp4"):
            # Honor ordinary byte ranges without serving mutable disk bytes
            # under yesterday's fingerprint. Multi-range requests fall back
            # to a full response, one range is enough for WebView seek/play.
            headers["Accept-Ranges"] = "bytes"
            length = len(payload)
            raw_range = request.headers.get("range", "")
            if raw_range and not request.headers.get("if-range"):
                match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", raw_range)
                if match and (match[1] or match[2]):
                    if match[1]:
                        start = int(match[1])
                        end = min(int(match[2]), length - 1) if match[2] else length - 1
                    else:
                        start, end = max(0, length - int(match[2])), length - 1
                    if 0 <= start <= end < length:
                        headers["Content-Range"] = f"bytes {start}-{end}/{length}"
                        return Response(payload[start:end+1], status_code=206, media_type=media, headers=headers)
                    return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{length}"})
        compressed = self.compressed.get(name)
        if compressed and len(compressed) < len(payload) and _gzip_allowed(request):
            payload = compressed
            headers["Content-Encoding"] = "gzip"
        return Response(payload, media_type=media, headers=headers)
