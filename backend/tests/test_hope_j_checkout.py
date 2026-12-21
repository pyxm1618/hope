"""Touch UI acceptance for J01/02/29 with the actual quote and order endpoints."""
from datetime import datetime
from pathlib import Path
import os
import pytest
from app.hope.clock import BJ_TZ
from tests.test_hope_h5_browser_smoke import local_browser_server

@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_j_checkout_journey():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        if directory := os.getenv("HOPE_VISUAL_DIR"):
            Path(directory).mkdir(parents=True, exist_ok=True)
        run("hope_j_checkout.cjs")


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_j_sound_opt_in_and_playback():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        run("hope_j_sound.cjs")
