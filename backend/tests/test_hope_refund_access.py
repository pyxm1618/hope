"""Business effects of confirmed refunds only, on an isolated synthetic order."""

import pytest
from fastapi import HTTPException

from app.hope import experiences as ex
from app.hope.auth import resolve_or_create_user
from app.hope.config import AFTER_SALES_TERMS_VERSION
from tests.pg_test_helper import invite_test_friend, seal_test_buyer, seal_test_friend
from test_hope_desk import BASE, _order, _request, _settle
from test_hope_desk_rechecks import clients
from test_hope_final_checkout import fixture  # noqa: F401
from test_hope_final_review_funds import split


def buy(f, promoted=False):
    pg, _, cfg, clock, buyer, _ = f
    assert cfg.mock_mode
    number = _order(f, promoted)
    with pg.transaction() as c:
        friend = resolve_or_create_user(c, cfg, openid="refund-friend", now=clock.now_utc())
    item, = ex.list_my_wishes(pg, clock, user_id=buyer["id"])["items"]
    return number, item, friend["id"]


def approve(f, number, amount):
    with clients(f) as (admin, headers, _, __):
        path = BASE + "/orders/" + number
        state = admin.get(path).json()
        data = _request(amount, split_state=state["split_state"]) | {
            "remaining_fen":state["remaining_fen"], "refund_basis":"CONTRACTUAL",
            "reason":"测试已核实的合同解除和未用名额范围",
        }
        resp = admin.post(path + "/refund", headers=headers, json=data)
        assert resp.status_code == 200, resp.text
        return resp.json()


@pytest.mark.parametrize("stage",["ordinary","paid_commission","multiple"])
def test_end_unused_only_after_success(fixture, stage):
    f=fixture
    pg,_,cfg,clock,buyer,_=f
    number,item,friend=buy(f,stage=="paid_commission")
    eid=item["experience_id"]
    if stage=="paid_commission":
        assert split(f)=="SUCCESS"
    if stage=="multiple":
        approve(f,number,300)
        _settle(f)
    card=invite_test_friend(pg,cfg,clock,buyer["id"],eid)
    def preview():
        return ex.preview_self_write_invite(pg,clock,token=card["token"],viewer_user_id=friend)
    approve(f,number,700 if stage=="multiple" else 1000)
    assert preview()["status"]=="CLAIMABLE"
    _settle(f)
    assert preview()["status"]=="REVOKED"
    with pytest.raises(HTTPException,match="不可领取"):
        ex.confirm_claim_invite(pg,cfg.build_cipher(),clock,token=card["token"],claimer_user_id=friend)
    with pytest.raises(HTTPException,match="已退清"):
        ex.get_or_init_draft(pg,cfg.build_cipher(),clock,user_id=buyer["id"],seat_id=item["my_seat_id"])
    view=ex.list_my_wishes(pg,clock,user_id=buyer["id"])["items"][0]
    assert view["service_ended"] and not view["write_window_active"] and not view["available_count"]
    with pg.transaction() as c:
        assert c.execute("SELECT status FROM seat_invites").fetchone()["status"]=="REVOKED"
        assert c.execute("SELECT pay_status FROM orders").fetchone()["pay_status"]=="REFUNDED"
        assert c.execute("SELECT company_absorbed_commission_fen FROM refunds ORDER BY id LIMIT 1").fetchone()["company_absorbed_commission_fen"]==(300 if stage=="paid_commission" else 0)


def test_empty_seat_stays_closed_after_full_refund(fixture):
    pg,_,cfg,clock,buyer,_=fixture
    no,item,_=buy(fixture)
    eid=item["experience_id"]
    approve(fixture,no,1000)
    _settle(fixture)
    view=ex.list_sent_seats(pg,clock,buyer_user_id=buyer["id"],experience_id=eid)
    assert view["available_count"]==0 and view["seats"][0]["usage_status"]=="已关闭"
    with pytest.raises(HTTPException):
        invite_test_friend(pg,cfg,clock,buyer["id"],eid)


def test_existing_recipient_and_original_seal_survive(fixture):
    pg,_,cfg,clock,buyer,_=fixture
    no,item,friend=buy(fixture)
    eid=item["experience_id"]
    cipher=cfg.build_cipher()
    card=invite_test_friend(pg,cfg,clock,buyer["id"],eid)
    claimed=ex.confirm_claim_invite(pg,cipher,clock,token=card["token"],claimer_user_id=friend,accepted_terms=AFTER_SALES_TERMS_VERSION)
    original=seal_test_buyer(pg,cfg,clock,buyer["id"],eid)
    approve(fixture,no,1000)
    _settle(fixture)
    assert ex.preview_self_write_invite(pg,clock,token=card["token"],viewer_user_id=friend)["status"]=="ALREADY_MINE"
    assert claimed["seat_id"]==card["seat_id"]
    seal_test_friend(pg,cfg,clock,friend,card)
    with pytest.raises(HTTPException) as err:
        ex.open_my_wish(pg,cipher,clock,user_id=buyer["id"],sealed_wish_id=original["sealed_wish_id"])
    assert err.value.status_code==403
    clock.advance(days=366)
    assert ex.open_my_wish(pg,cipher,clock,user_id=buyer["id"],sealed_wish_id=original["sealed_wish_id"])["final_wish"]


def test_gift_action_tracks_availability_and_does_not_close_an_existing_pair(fixture):
    pg,_,cfg,clock,buyer,_=fixture
    number,item,friend=buy(fixture)
    eid=item["experience_id"]
    def can_gift():
        with clients(fixture) as (_,__,user,___):
            return user.get('/api/hope/orders/mine', params={'order_no': number}).json()['items'][0]['can_gift']
    assert can_gift()
    card=invite_test_friend(pg,cfg,clock,buyer['id'],eid)
    assert can_gift()
    ex.confirm_claim_invite(pg,cfg.build_cipher(),clock,token=card['token'],claimer_user_id=friend,
                            accepted_terms=AFTER_SALES_TERMS_VERSION)
    assert not can_gift()
    approve(fixture,number,1000)
    _settle(fixture)
    assert not can_gift()
    assert ex.list_my_wishes(pg,clock,user_id=buyer["id"])['items'][0]['write_window_active']
    seal_test_friend(pg,cfg,clock,friend,card)
    assert seal_test_buyer(pg,cfg,clock,buyer['id'],eid)['sealed_wish_id']


def test_expired_order_has_no_gift_action(fixture):
    no,_,_=buy(fixture)
    fixture[3].advance(days=31)
    with clients(fixture) as (_,__,user,___):
        row=user.get('/api/hope/orders/mine',params={'order_no':no}).json()['items'][0]
        assert not row['can_gift']


def test_customer_receipt_uses_settled_amount_only(fixture):
    no,_,_=buy(fixture)
    with clients(fixture) as (admin,ah,user,bh):
        ticket=user.post('/api/hope/orders/'+no+'/case',headers=bh,
                         json={'reason':'DELIVERY','message':'本机测试未交付部分'}).json()
        def receipt():
            return user.get('/api/hope/orders/mine',params={'order_no':no}).json()['items'][0]['appeals'][0]
        data=_request(300,split_state='NONE',appeal_no=ticket['appeal_no'])
        data.update(reason='内部核验凭据，仅三元差额',refund_basis='NON_DELIVERY')
        r=admin.post(BASE+'/orders/'+no+'/refund',headers=ah,json=data)
        assert r.status_code==200
        assert 'customer_refund_fen' not in receipt()
        _settle(fixture)
        final=receipt()
        assert final['customer_refund_fen']==300
        assert '内部核验' not in str(final)
