"""Interaction evidence for the frozen consumer designs; never calls external providers."""
import os
from datetime import datetime
import pytest
from app.hope.clock import BJ_TZ
from app.hope.sms import MockSmsProvider
from tests.test_hope_h5_browser_smoke import local_browser_server

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")

def test_frozen_purchase_paths():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        run("hope_frozen_purchase.cjs")

def test_frozen_studio_paths():
    with local_browser_server() as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        run("hope_frozen_studio.cjs")

def test_frozen_gift_paths(tmp_path):
    otp_file=tmp_path/"synthetic-code"
    class LocalMailbox(MockSmsProvider):
        def send_verification_code(self,phone,code):
            otp_file.write_text(code)
            return super().send_verification_code(phone,code)
    with local_browser_server(LocalMailbox()) as (clock, run):
        clock.set(datetime(2026, 12, 31, 21, 30, tzinfo=BJ_TZ))
        run("hope_frozen_gifts.cjs",HOPE_SYNTHETIC_OTP=str(otp_file))
        clock.set(datetime(2027, 12, 31, tzinfo=BJ_TZ))
        run("hope_frozen_open.cjs")
