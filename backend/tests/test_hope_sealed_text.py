"""Exercise the actual seal and opening UI against a disposable local database."""
import os
from datetime import datetime

import pytest

from app.hope.clock import BJ_TZ
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_sealed_text_is_the_only_opening_step():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 30, 13, 15, tzinfo=BJ_TZ))
        run("hope_sealed_text.cjs", HOPE_SEAL_PHASE="write")
        clock.set(datetime(2027, 12, 30, 0, 0, tzinfo=BJ_TZ))
        run("hope_sealed_text.cjs", HOPE_SEAL_PHASE="read")
