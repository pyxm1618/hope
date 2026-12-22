import os
import pytest
from tests.test_hope_h5_browser_smoke import local_browser_server


@pytest.mark.skipif(
    os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires isolated Chromium"
)
def test_j_legacy_button_layer_and_wish_note_geometry():
    with local_browser_server() as (_, run):
        run("hope_final_layout.cjs")
