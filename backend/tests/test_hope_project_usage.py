"""End-to-end synthetic cumulative usage, independent of the financial reports."""
from datetime import datetime
import os

import httpx
import pytest

from app.hope import experiences as experiences
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from tests.pg_test_helper import observed_draft_version
from tests.test_hope_h5_browser_smoke import local_browser_server
from tests.test_hope_m3_experiences import _buy_legacy_experience


@pytest.mark.parametrize("browser",[False,pytest.param(True,marks=pytest.mark.skipif(
    os.getenv("HOPE_BROWSER_SMOKE")!="1",reason="usage browser contract requires local Chromium"))],
    ids=["api","chromium"])
def test_project_usage_is_cumulative_and_admin_only_with_suppressed_cells(browser):
    usage_url = "/api/hope/admin/reports/usage"
    with local_browser_server() as (clock, run):
        app = run.app.state
        cfg, pg = app.hope_cfg, app.hope_pg
        cipher = cfg.build_cipher()
        clock.set(datetime(2026, 12, 24, 21, 30, tzinfo=BJ_TZ))
        opened = []
        other = []
        with httpx.Client(base_url=cfg.public_base_url, trust_env=False) as c:
            assert c.get(usage_url).status_code == 401
            origin = {"Origin": cfg.public_base_url}
            assert c.post("/api/hope/admin/login", headers=origin, json={"password": cfg.admin_password}).status_code == 200
            for n in range(10):
                with pg.transaction("api") as con:
                    buyer, guest = [
                        resolve_or_create_user(con, cfg, openid=f"cumulative-usage-{n}-{k}", now=clock.now_utc())
                        for k in ("buyer", "guest")
                    ]
                exp = _buy_legacy_experience(pg, app.hope_pay_gw, cfg, clock, buyer)["experience_id"]
                invite_seat = experiences.list_sent_seats(pg, clock, buyer_user_id=buyer["id"], experience_id=exp)["seats"][0]["seat_id"]
                invite = experiences.create_self_write_invite(pg, cipher, clock, buyer_user_id=buyer["id"],
                    seat_id=invite_seat, sender_display_name="模拟购者", recipient_label="模拟受邀者")
                experiences.confirm_claim_invite(pg, cipher, clock, token=invite["token"],
                    claimer_user_id=guest["id"], claimer_display_name="模拟受邀者")
                own = experiences.list_my_wishes(pg, clock, user_id=buyer["id"])["items"][0]["my_seat_id"]
                for identity, seat in ((buyer, own), (guest, invite_seat)):
                    experiences.save_wish_draft(pg, cipher, clock, user_id=identity["id"], seat_id=seat, wish_text="仅用于验收的愿望")
                    sealed = experiences.confirm_seal_wish(pg, cipher, clock, user_id=identity["id"], seat_id=seat,
                        expected_draft_version=observed_draft_version(pg, seat), confirmed_explicitly=True)
                    target = opened if identity is buyer else other
                    target.append((identity["id"], sealed["sealed_wish_id"]))
                if n == 8:
                    assert c.get(usage_url).json()["usage"] is None
            # An otherwise reportable cohort cannot disclose a 0 or other small cell.
            assert c.get(usage_url).json()["usage"]["opened"] is None
            clock.set(datetime(2027, 12, 24, 12, 0, tzinfo=BJ_TZ))
            # The one-year clock change legitimately expires the old operator session.
            assert c.get(usage_url).status_code == 401
            assert c.post("/api/hope/admin/login", headers=origin, json={"password": cfg.admin_password}).status_code == 200
            for uid, wish_id in opened[:9]:
                experiences.open_my_wish(pg, cipher, clock, user_id=uid, sealed_wish_id=wish_id, revisit_action="SKIP")
            nine = c.get(usage_url).json()["usage"]
            assert nine["due"] == 20 and nine["opened"] is None and "open_rate" not in nine
            uid, wish_id = opened[9]
            for _ in range(2):
                experiences.open_my_wish(pg, cipher, clock, user_id=uid, sealed_wish_id=wish_id, revisit_action="SKIP")
            actual = c.get(usage_url)
            assert "no-store" in {part.strip() for part in actual.headers["Cache-Control"].split(",")}
            assert set(actual.json()) == {"as_of", "timezone", "usage"}
            assert actual.json()["usage"] == {
                "buyer_sealed":None,"invited_sealed":10,"gifted_sealed":None,"due":20,"opened":10,
                "empty_companion":None,"expired_incomplete":None,"open_rate":0.5,
                "available":None,"pending_claim":None,"claimed":None,"expired_unused":None,
                "expired_unclaimed":None,"claimed_editing":None,"claimed_expired":None,
                "buyer_expired":None,"active_pairs":None,
            }
            for name in ("start", "vendor_id", "search", "cursor", "snapshot", "ignored"):
                assert c.get(usage_url, params={name:"1"}).status_code == 422
            assert c.get(usage_url+"/export").status_code in (404, 422)
            orders = "/api/hope/admin/reports/orders"
            today = c.get(orders).json()["summary"]
            assert "usage" not in today and today["paid_count"] == 0
            former = c.get(orders, params={"start":"2026-12-24","end":"2026-12-24"}).json()["summary"]
            assert "usage" not in former and former["paid_count"] == 10
        with httpx.Client(base_url=cfg.public_base_url, trust_env=False) as consumer:
            assert consumer.get("/h5?mock_openid=cumulative-usage-0-buyer", follow_redirects=True).status_code == 200
            assert consumer.get(usage_url).status_code == 401
            assert consumer.get("/api/hope/vendor/reports/usage").status_code in (404, 422)
        if browser:
            run("hope_project_usage.cjs", HOPE_OPS_PASS=cfg.admin_password)
        uid, wish_id = other[0]
        experiences.open_my_wish(pg, cipher, clock, user_id=uid, sealed_wish_id=wish_id, revisit_action="SKIP")
        # With 20 due and 11 opened, releasing both counts exposes 9 unopened.
        with httpx.Client(base_url=cfg.public_base_url, trust_env=False) as operator:
            assert operator.post("/api/hope/admin/login", headers=origin, json={"password": cfg.admin_password}).status_code == 200
            usage = operator.get(usage_url).json()["usage"]
            assert usage["due"] == 20 and usage["opened"] is None and "open_rate" not in usage
            assert operator.get("/api/hope/admin/metrics").json()["funnel"]["opened_wishes"] is None
