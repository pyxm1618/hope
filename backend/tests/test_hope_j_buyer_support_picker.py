"""A customer explicitly chooses one eligible receipt before opening its support page."""
from datetime import datetime
from app.hope.auth import resolve_or_create_user
from app.hope.clock import BJ_TZ
from tests.pg_test_helper import create_historical_order
from tests.test_hope_h5_browser_smoke import local_browser_server, pytestmark
from tests.test_hope_m4_ai_sms_ops import _buy_paid


def test_buyer_picks_one_of_their_eligible_orders():
    with local_browser_server() as (clock,run):
        s=run.app.state; cfg=s.hope_cfg; pg=s.hope_pg
        clock.set(datetime(2025,12,31,21,30,tzinfo=BJ_TZ))
        with pg.transaction('api') as conn:
            owner,other=(resolve_or_create_user(conn,cfg,openid='buyer-order-picker-'+key,now=clock.now_utc())
                         for key in ('owner','other'))
        old=_buy_paid(pg,s.hope_pay_gw,cfg,clock,owner,seat_count=2,intent='picker_old')
        clock.set(datetime(2026,12,31,21,30,tzinfo=BJ_TZ))
        current=_buy_paid(pg,s.hope_pay_gw,cfg,clock,owner,seat_count=4,intent='picker_current',historical=True)
        other_order=_buy_paid(pg,s.hope_pay_gw,cfg,clock,other,seat_count=2,intent='picker_other')
        clock.set(datetime(2026,12,31,21,48,tzinfo=BJ_TZ))
        pending=create_historical_order(pg,s.hope_pay_gw,cfg,clock,buyer_openid=owner['openid'],buyer_user_id=owner['id'],
            seat_count=2,unlock_date_str='2027-12-31',checkout_intent='picker_pending',agreed_after_sales=True,
            entry_source='ORGANIC')
        run('hope_j_buyer_support_picker.cjs',OLD=old['out_trade_no'],CURRENT=current['out_trade_no'],
            PENDING=pending['out_trade_no'],OTHER=other_order['out_trade_no'])
