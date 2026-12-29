"""Public font pages, current UI text, and live whole-run fallback."""
from pathlib import Path
import os
import re

import pytest

from tests.test_hope_h5_browser_smoke import local_browser_server

ROOT = Path(__file__).resolve().parents[1] / "app" / "hope"
STATIC = ROOT / "static"
J = STATIC / "j"


def test_font_pages_cover_copy_without_overlapping_or_changing_weight():
    definitions = (J / "hope-type.css").read_text() + (J / "type-pages.css").read_text()
    faces = {}
    files = set()
    for rule in re.findall(r"@font-face\{([^}]+)\}", definitions):
        family = re.search(r"font-family:([\w]+);", rule)[1]
        weight = int(re.search(r"font-weight:(\d+)", rule)[1])
        face = faces.setdefault((family, weight), set())
        filename = re.search(r"url\(([^)]+)\)", rule)[1]
        assert (J / filename).read_bytes()[:4] == b"wOF2", filename
        files.add(filename)
        for span in re.search(r"unicode-range:([^;}]+)", rule)[1].split(","):
            bounds = span.removeprefix("U+").split("-")
            codes = range(int(bounds[0], 16), int(bounds[-1], 16) + 1)
            assert face.isdisjoint(codes), (family, weight, span)
            face.update(codes)
    assert {p.relative_to(J).as_posix() for p in (J / "assets/type").glob("*.woff2")} == {
        name for name in files if name.startswith("assets/type/")
    }
    song = faces["XiSong", 400]
    assert song == faces["XiSong", 600] and len(song) == 30928
    assert len(faces["LongCang", 400]) == len(faces["XiHand", 400]) == 7015
    alphabet = set(map(chr, song))
    for p in STATIC.rglob("*"):
        if p.suffix in {".css", ".html", ".js"}:
            missing = set(re.findall(r"[\u3400-\u9fff\U00020000-\U000323af]", p.read_text())) - alphabet
            assert not missing, (p.name, sorted(missing))
    mini = ROOT.parents[2] / "miniprogram"
    for p in [*STATIC.rglob("*.css"), *mini.rglob("*.wxss"), *mini.rglob("*.wxml"), *ROOT.parent.rglob("*.html")]:
        rules = re.sub(r"@font-face\s*\{[^}]+\}", "", p.read_text())
        weights = re.findall(r"\bfont(?:-weight)?\s*:\s*(\d{3}|bold)\b(?![.])", rules)
        assert set(weights) <= {"400", "600"}, p.name


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_live_font_pages_and_fallback():
    with local_browser_server() as (_, run):
        run("hope_typography.cjs")
