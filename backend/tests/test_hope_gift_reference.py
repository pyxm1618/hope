"""Twelve gift screens using actual local H5 APIs/PG, free claim and synthetic payment."""
import os
from datetime import datetime
import pytest

from app.hope.clock import BJ_TZ
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")


@pytest.mark.parametrize("small", [False, True], ids=["frozen-390", "long-320"])
def test_gift_reference_states(tmp_path, small):
    args = {"HOPE_GIFT_SMALL": "1" if small else "0", "HOPE_UNUSED_INVITE": str(tmp_path / "unclaimed")}
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 25, 20, 0, tzinfo=BJ_TZ))
        run("hope_gift_reference.cjs", **args)
        clock.set(datetime(2027, 12, 31, tzinfo=BJ_TZ))
        run("hope_gift_reference_tail.cjs", **args)
