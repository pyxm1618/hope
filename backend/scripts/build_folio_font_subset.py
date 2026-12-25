"""Offline reproducible build from verified OFL font sources; no network or private data.

Usage: python .../build_folio_font_subset.py --sources /path/to/verified/ttfs
Requires fontTools and brotli in an isolated local environment. The exact source
files and SHA256s are listed in SOURCES, so unrelated font versions are refused.
"""
from argparse import ArgumentParser
from pathlib import Path
from hashlib import sha256
import json
from fontTools.ttLib import TTFont
from fontTools import subset

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "backend/app/hope/static"
TARGET = STATIC / "j/assets/folio"
SOURCES = {
    "Noto+Serif+SC-400.ttf": "a513b97fa1503422d78ee1f40415db736926e2d0d8d99701bdcede8cf6f6058e",
    "Noto+Serif+SC-600.ttf": "a296d053443fb478924d9d7ef3b57054ac791acab0b1f48f56e1028478911562",
    "Ma+Shan+Zheng-400.ttf": "7aeadc89ef360fd53085a83a08c0062b08dae43d0b70c367c4170bf1f1f53696",
}
PUNCT = set(range(32, 127)) | set(range(0x3000, 0x3040)) | set(range(0xFF01, 0xFF60)) | {
    0x00A5, 0x2014, 0x2026, 0x2022, 0x2018, 0x2019, 0x201C, 0x201D, 0x2192, 0x2197, 0x2212, 0x00B7, 0x2713,
}


def cjk(text):
    return {ord(c) for c in text if 0x3400 <= ord(c) <= 0x9FFF}


def range_css(chars):
    runs = []
    start = end = None
    for value in sorted(chars):
        if start is None:
            start = end = value
        elif value == end + 1:
            end = value
        else:
            runs.append((start, end))
            start = end = value
    if start is not None:
        runs.append((start, end))
    return ",".join(f"U+{a:X}" + (f"-{b:X}" if a != b else "") for a, b in runs)


def write_subset(src, name, chars, family, style):
    font = TTFont(src)
    options = subset.Options()
    options.flavor = "woff2"
    options.name_IDs = ["*"]
    options.name_legacy = True
    options.name_languages = ["*"]
    options.hinting = False
    cutter = subset.Subsetter(options=options)
    cutter.populate(unicodes=chars)
    cutter.subset(font)
    labels = {1: family, 2: style, 3: family + " " + style + " subset 2026-12-24", 4: family + " " + style,
              6: family.replace(" ", "") + "-" + style, 16: family, 17: style, 21: family, 22: style}
    names = font["name"]
    for record in list(names.names):
        if record.nameID in labels:
            names.setName(labels[record.nameID], record.nameID, record.platformID, record.platEncID, record.langID)
    font.flavor = "woff2"
    path = TARGET / name
    font.save(path)
    actual = set(TTFont(path).getBestCmap())
    return {"file": name, "sha256": sha256(path.read_bytes()).hexdigest(),
            "source_sha256": SOURCES[src.name], "bytes": path.stat().st_size,
            "cmap_count": len(actual), "missing": "".join(chr(c) for c in sorted(chars - actual)),
            "unicode_range": range_css(actual)}


def main(sourcedir):
    for name, digest in SOURCES.items():
        assert sha256((sourcedir / name).read_bytes()).hexdigest() == digest, name
    fixed = cjk((ROOT / "Docs/frozen-folio-font-characters.txt").read_text())
    for p in STATIC.rglob("*"):
        if p.is_file() and p.suffix in {".css", ".html", ".js"}:
            fixed |= cjk(p.read_text(errors="replace"))
    fixed |= PUNCT
    html = (STATIC / "index.html").read_text()
    section = html.split('id="view-checkout"', 1)[1].split('id="view-home"', 1)[0]
    core = cjk(section + (STATIC / "j/checkout.js").read_text() + "时光存折历史记录我的愿望朋友送的我买的明年见今天的我还可以送礼物我的订单重新连接微信") | PUNCT
    hand_core = set(map(ord, "一份留给自己，一份送给惦记的人。时光存折把今天的愿望变成明年的礼物？明年见你想实现什么，写下再打开；过去未未来回想我和家人希望")) | set(range(32,127))
    manifest = []
    for srcname, base, family, style, active_core in [
        ("Noto+Serif+SC-400.ttf","serif-regular","Hope Folio Serif","Regular",core),
        ("Noto+Serif+SC-600.ttf","serif-emphasis","Hope Folio Serif","SemiBold",core),
        ("Ma+Shan+Zheng-400.ttf","handwriting","Hope Folio Hand","Regular",hand_core),
    ]:
        src = sourcedir / srcname
        first = fixed & active_core
        extra = fixed - first
        mainname = base + ("-core" if base == "handwriting" else "") + ".woff2"
        manifest += [write_subset(src, mainname, first, family, style), write_subset(src, base + "-extra.woff2", extra, family, style)]
    print(json.dumps({"fixed_requested":len(fixed), "source_hashes":SOURCES, "files":manifest},ensure_ascii=False,indent=2))


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--sources", type=Path, required=True)
    main(parser.parse_args().sources)
