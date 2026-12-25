"""Real Chromium + isolated provider receipts; no live messages or external login."""
import os
from datetime import datetime

import pytest

from app.hope import experiences as ex
from app.hope.clock import BJ_TZ
from app.hope.wechat_reminder import ChannelUnavailable
from tests.pg_test_helper import seal_test_buyer
from tests.test_hope_frontend_invite_identity import three_invites, friend_seal
from tests.test_hope_frontend_receipts import user, buy
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_wechat_reminder import synthetic_provider
from tests.test_hope_wechat_once import attach

pytestmark = pytest.mark.skipif(os.getenv("HOPE_BROWSER_SMOKE") != "1", reason="requires local Chromium")


@pytest.mark.parametrize("mode", ["ordinary-healthy", "ordinary-unfollow", "ordinary-disabled",
                                  "once-unavailable", "once-enable", "ordinary-refresh-failure"])
def test_wechat_reminder_copy_matches_authorization_and_current_availability(mode):
    with local_browser_server() as (clock, run):
        s = run.app.state
        owner = user(s, clock, "fixture-owner")
        exp = buy(s, clock, owner)
        seal_test_buyer(s.hope_pg, s.hope_cfg, clock, owner["id"], exp)
        service = s.wechat_reminders
        if mode.startswith("once-"):
            calls = {"missing": mode == "once-unavailable"}
            try:
                attach(s, calls)
            except ChannelUnavailable:
                assert mode == "once-unavailable"
        else:
            calls = dict(tokens=0, sent=0, following=1, approved=True)
            service.provider = synthetic_provider(s.hope_cfg, calls)
            service.heartbeat()
            assert service.enable(owner["id"], exp, owner["openid"])["status"] == "ACTIVE"
            if mode == "ordinary-unfollow":
                calls["following"] = 0
            elif mode == "ordinary-disabled":
                service.provider = None
        run("hope_frontend_reminder_archive.cjs", HOPE_REMINDER_ARCHIVE_MODE=mode, HOPE_EXP=str(exp))
        receipt = service.inspect(owner["id"], exp, owner["openid"])
        expected = "OFF" if mode == "once-unavailable" else "CANCELLED" if mode == "ordinary-refresh-failure" else "ACTIVE"
        assert receipt["status"] == expected
        if mode == "once-enable":
            # The real callback above produced the one-time authorization.
            # Worker/channel availability can change while it remains ACTIVE.
            service.provider = None
            run("hope_frontend_reminder_archive.cjs", HOPE_REMINDER_ARCHIVE_MODE="once-active-disabled", HOPE_EXP=str(exp))
            assert service.inspect(owner["id"], exp, owner["openid"])["status"] == "ACTIVE"
        assert not calls.get("sent")


@pytest.mark.parametrize("own_wish", [False, True], ids=["only-return-letters", "with-own-wish"])
def test_archive_reopening_uses_real_read_counts(own_wish):
    with local_browser_server() as (clock, run):
        s = run.app.state
        owner, exp, cards = three_invites(s, clock)
        if own_wish:
            seal_test_buyer(s.hope_pg, s.hope_cfg, clock, owner["id"], exp)
        for i, signature in enumerate(("合成落款甲", "合成落款乙")):
            friend_seal(s, clock, user(s, clock, f"receipt-reader-{i}"), cards[i], signature)
        run("hope_frontend_reminder_archive.cjs", HOPE_REMINDER_ARCHIVE_MODE="before-date",
            HOPE_EXP=str(exp))
        before = ex.list_my_wishes(s.hope_pg, clock, user_id=owner["id"], experience_id=exp)["items"][0]
        assert not before["is_unlocked"] and before["unread_letters"] == 0 and before["received_notes_count"] == 2
        clock.set(datetime(2027, 12, 24, 9, tzinfo=BJ_TZ))
        run("hope_frontend_reminder_archive.cjs", HOPE_REMINDER_ARCHIVE_MODE="own-wish" if own_wish else "return-letters",
            HOPE_EXP=str(exp))
        after = ex.list_my_wishes(s.hope_pg, clock, user_id=owner["id"], experience_id=exp)["items"][0]
        assert after["unread_letters"] == 0 and after["received_notes_count"] == 2
        assert after["wish_opened"] is own_wish
