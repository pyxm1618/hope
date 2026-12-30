"""Operator approval only. Fresh test schema, synthetic accounts and channel."""
import pytest

from app.hope.ai_capacity import commitments
from app.hope.config import AFTER_SALES_TERMS_VERSION, ATTEMPTS_PER_PERSON
from app.hope.experiences import confirm_claim_invite
from test_hope_desk import BASE, _order, _request, _settle
from test_hope_desk_rechecks import clients
from test_hope_final_checkout import fixture as fixture
from test_hope_refund_access import approve, buy
from tests.pg_test_helper import invite_test_friend


@pytest.mark.parametrize("legacy", [False, True])
def test_both_review_paths_only_allow_clearing_a_verified_commission_hold(fixture, legacy):
    pg, *_ = fixture
    number = _order(fixture, True)
    approve(fixture, number, 800)
    _settle(fixture)
    with clients(fixture) as (admin, ah, buyer, bh):
        case = buyer.post(f"/api/hope/orders/{number}/case", headers=bh,
                          json={"reason": "REFUND", "message": "请核对剩余退款"}).json()
        appeal = case["appeal_no"]
        order_url = f"{BASE}/orders/{number}"
        state = admin.get(order_url).json()
        assert state["remainder_only"] and state["remaining_fen"] == 200
        payload = dict(split_state=state["split_state"], remaining_fen=200,
                       refund_basis="CONTRACTUAL", reason="核实退清原单余款")
        if legacy:
            endpoint = f"/api/hope/admin/appeals/{appeal}/review"
            amount = "approved_refund_fen"
            payload["decision"] = "APPROVE_REFUND"
        else:
            endpoint = order_url + "/refund"
            amount = "approved_fen"
            payload = _request(appeal_no=appeal) | payload
        partial = admin.post(endpoint, headers=ah, json=payload | {amount: 100})
        assert partial.status_code == 409 and "退清" in partial.json()["detail"]
        with pg.transaction() as conn:
            assert conn.execute("SELECT requested_fen FROM refunds").fetchall() == [{"requested_fen": 800}]
        for repeated in (False, True):
            full = admin.post(endpoint, headers=ah, json=payload | {amount: 200})
            assert full.status_code == 200, full.text
            assert full.json()["idempotent" if legacy else "repeated"] is repeated
        _settle(fixture)
        assert admin.get(order_url).json()["remaining_fen"] == 0


@pytest.mark.parametrize("claimed", [False, True])
def test_release_ai_capacity_only_for_ended_service_after_settlement(fixture, claimed):
    pg, _, cfg, clock, buyer, _ = fixture
    number, item, friend = buy(fixture)
    card = invite_test_friend(pg, cfg, clock, buyer["id"], item["experience_id"])

    def protected():
        with pg.transaction() as conn:
            return commitments(conn, clock.now_utc())["protected"]

    approve(fixture, number, 300)
    _settle(fixture)
    assert protected() == 2 * ATTEMPTS_PER_PERSON
    approve(fixture, number, 700)
    assert protected() == 2 * ATTEMPTS_PER_PERSON
    if claimed:
        confirm_claim_invite(pg, cfg.build_cipher(), clock, token=card["token"],
                             claimer_user_id=friend, accepted_terms=AFTER_SALES_TERMS_VERSION)
    _settle(fixture)
    assert protected() == (2 * ATTEMPTS_PER_PERSON if claimed else 0)


@pytest.mark.parametrize("legacy", [False, True])
def test_both_approval_paths_require_explicit_basis_evidence_and_amount(fixture, legacy):
    pg, *_ = fixture
    number = _order(fixture, True)
    with clients(fixture) as (admin, ah, buyer, bh):
        case_url = f"/api/hope/orders/{number}/case"
        case = buyer.post(case_url, headers=bh, json={"reason": "REFUND", "message": "改变主意，想退款"}).json()
        appeal = case["appeal_no"]
        order_url = f"{BASE}/orders/{number}"
        current = admin.get(order_url).json()
        amount = "approved_refund_fen" if legacy else "approved_fen"
        if legacy:
            endpoint = f"/api/hope/admin/appeals/{appeal}/review"
            request = {"decision": "APPROVE_REFUND", amount: 1000, "resolution_note": "已核对原单",
                       "remaining_fen": current["remaining_fen"], "split_state": current["split_state"]}
        else:
            endpoint = order_url + "/refund"
            request = _request(split_state=current["split_state"], appeal_no=appeal)
            request["customer_note"] = "已核对原单"
        request.update(refund_basis="PAYMENT_ERROR", reason="人工查实重复扣款，凭内部核对单 7001")

        def submit(payload):
            return admin.post(endpoint, headers=ah, json=payload)

        for key in (amount, "reason", "refund_basis"):
            assert submit({k: v for k, v in request.items() if k != key}).status_code == 422
        for key, value in ((amount, None), (amount, True), (amount, 0), (amount, "500"),
                           ("refund_basis", "OTHER"), ("refund_basis", "CHANGE_OF_MIND"),
                           ("reason", "   "), ("reason", "　"), ("reason", "a" * 301)):
            assert submit(request | {key: value}).status_code == 422
        assert submit(request | {"remaining_fen": 999}).status_code == 409
        assert submit(request | {"split_state": "CANCELLED"}).status_code == 409
        with pg.transaction() as conn:
            assert not conn.execute("SELECT 1 FROM refunds").fetchone()
            assert not conn.execute("SELECT 1 FROM background_jobs WHERE job_type='REFUND_EXECUTE'").fetchone()
            assert conn.execute("SELECT status FROM after_sales_appeals").fetchone()["status"] == "SUBMITTED"
            assert conn.execute("SELECT status FROM profit_sharing_intents").fetchone()["status"] == "PAUSED"

        accepted = submit(request)
        assert accepted.status_code == 200, accepted.text
        replay = submit(request)
        assert replay.status_code == 200
        assert replay.json()["idempotent" if legacy else "repeated"]
        for delta in ({amount: 900}, {"reason": "另一笔退款"}, {"refund_basis": "STATUTORY"}):
            assert submit(request | delta).status_code == 409
        with pg.transaction() as conn:
            refunds = conn.execute("SELECT out_refund_no FROM refunds").fetchall()
            assert len(refunds) == 1
            audit = conn.execute("""SELECT reason,metadata_json FROM audit_events
                WHERE event_type='REFUND_SCOPE_RECORDED' AND resource_type='ORDER' AND resource_id=%s""",
                (number,)).fetchall()
            assert len(audit) == 1 and audit[0]["reason"] == request["reason"]
            record = audit[0]["metadata_json"]
            assert record["basis"] == "PAYMENT_ERROR" and record["amount_fen"] == 1000
            assert record["scope"] == "TERMINATE_UNUSED" and record["refund"] == refunds[0]["out_refund_no"]
        for view in (case_url, "/api/hope/orders/mine"):
            data = buyer.get(view)
            assert data.status_code == 200
            assert "内部核对单" not in data.text and "PAYMENT_ERROR" not in data.text


def test_direct_approval_and_partial_amount_only(fixture):
    pg, *_ = fixture
    number = _order(fixture)
    with clients(fixture) as (admin, ah, _, __):
        url = f"{BASE}/orders/{number}/refund"
        decision = _request(300, split_state="NONE") | {"reason": "核实未提供其中一项，按协议退还差额"}
        assert admin.post(url, headers=ah, json=decision | {"refund_basis":"PERSONAL_REASON"}).status_code == 422
        with pg.transaction() as conn:
            assert not conn.execute("SELECT 1 FROM after_sales_appeals").fetchone()
        decision["refund_basis"] = "CONTRACTUAL"
        assert admin.post(url, headers=ah, json=decision).status_code == 200
        assert admin.post(url, headers=ah, json=decision | {"refund_basis":"NON_DELIVERY"}).status_code == 409
        with pg.transaction() as conn:
            row = conn.execute("""SELECT metadata_json FROM audit_events WHERE event_type='REFUND_SCOPE_RECORDED'
                AND resource_id=%s""", (number,)).fetchone()
            assert row["metadata_json"]["scope"] == "AMOUNT_ONLY"
            assert row["metadata_json"]["amount_fen"] == 300


def test_replay_of_older_approval_does_not_create_scope_or_new_payment(fixture):
    pg, _, _, clock, *_ = fixture
    number = _order(fixture)
    with clients(fixture) as (admin, ah, buyer, bh):
        ticket = buyer.post(f"/api/hope/orders/{number}/case", headers=bh,
                            json={"reason": "DELIVERY", "message": "旧售后记录"}).json()
        with pg.transaction() as conn:
            accepted = conn.execute("""UPDATE after_sales_appeals
                SET approved_refund_fen=1000, status='APPROVED_REFUND', reviewer_id='old_ops', reviewed_at=%s
                WHERE appeal_no=%s RETURNING id,order_id""", (clock.now_utc(), ticket["appeal_no"])).fetchone()
            conn.execute("""INSERT INTO refunds(out_refund_no,order_id,appeal_id,requested_fen,
                         requested_at,created_at,updated_at)
                         VALUES('old_refund',%s,%s,1000,%s,%s,%s)""",
                         (accepted["order_id"], accepted["id"], *([clock.now_utc()] * 3)))
        prior = admin.post(f"/api/hope/admin/appeals/{ticket['appeal_no']}/review",
                           headers=ah, json={"decision": "APPROVE_REFUND"})
        assert prior.status_code == 200 and prior.json()["idempotent"]
        assert prior.json()["refund"]["out_refund_no"] == "old_refund"
        with pg.transaction() as conn:
            assert conn.execute("SELECT count(*) AS n FROM refunds").fetchone()["n"] == 1
            assert not conn.execute("SELECT 1 FROM background_jobs WHERE job_type='REFUND_EXECUTE'").fetchone()
            assert not conn.execute("SELECT 1 FROM audit_events WHERE event_type='REFUND_SCOPE_RECORDED'").fetchone()
