"""Verify actual version-matched assets and actual browser glyphs/cache on the two purchase surfaces."""
import os
import pytest

from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")
def test_frozen_assets_use_versioned_cache_and_local_typefaces():
    with local_browser_server() as (_, run):
        run("hope_frozen_asset_loading.cjs")
