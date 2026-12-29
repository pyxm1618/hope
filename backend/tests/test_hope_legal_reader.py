"""Loopback browser checks with real invitation, order and seller records."""
from app.hope.orders import confirm_payment_from_wx_payload, create_order
from tests.test_hope_frontend_invite_identity import invite
from tests.test_hope_frontend_receipts import user
from tests.test_hope_h5_browser_smoke import local_browser_server, pytestmark
from tests.test_hope_m2_commerce import _seed_bound_vendor, _wx_paid_payload


def test_back_and_reader_outage_preserve_checkout_and_original_terms():
    with local_browser_server() as (clock, run):
        state = run.app.state
        pg, cfg, gateway = state.hope_pg, state.hope_cfg, state.hope_pay_gw
        _seed_bound_vendor(pg, gateway, cfg, clock, "reader-vendor", "LEGAL01")
        owner = user(state, clock, "reader-buyer")
        order = create_order(pg, gateway, cfg, clock,
                             buyer_user_id=owner["id"], buyer_openid=owner["openid"], entry_source="ORGANIC",
                             seat_count=2, unlock_date_str="2027-12-24", checkout_intent="reader-legacy",
                             agreed_after_sales=True)
        # Model a pending order from before the separate seven-day gift window.
        with pg.transaction() as conn:
            assert conn.execute("""UPDATE orders SET after_sales_terms_version='HOPE_AFTERSALES_V3_2026'
                                   WHERE id=%s AND pay_status='UNPAID' RETURNING id""",
                                (order["order_id"],)).fetchone()
        paid = confirm_payment_from_wx_payload(pg, cfg, clock,
            resource=_wx_paid_payload(order, cfg, owner["openid"], clock.now_bj()))
        card = invite(state, clock, owner, paid["experience_id"], "老朋友")
        run("hope_legal_reader.cjs", HOPE_LEGACY_INVITE=card["token"])
