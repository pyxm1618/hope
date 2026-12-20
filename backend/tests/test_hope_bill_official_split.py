from datetime import date, datetime

import pytest

from app.hope.bill_official_split import FORMAT, HEADER, SUMMARY, parse_official_split
from app.hope.bill_reconcile import BillError, apply_bill, parse_bill
from app.hope.clock import BJ_TZ, Clock
from app.hope.router import create_hope_app
from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings
from tests.test_hope_operator_bills import _csv


DAY = date(2026, 12, 24)
ACCOUNT = "synthetic-local-receiver"
DESCRIPTION = "private unvalidated note"


def _bill(mch, *, merchant=None, initiator=None, first_amount="3.00", first_status="成功", summary=None, repeated=False):
    def row(n, business, amount, status, receiver):
        return ["2026-12-24 20:01:13",initiator or mch,merchant or mch,"wx-tx-"+str(n),"wx-split-"+str(n),
                "detail-"+str(n),"pay-order-"+str(n),"10.00",receiver,amount,business,status,DESCRIPTION,"note"]
    rows = [row(1,"分出",first_amount,first_status,ACCOUNT),
            row(2,"解冻","1.12","成功",mch),
            row(3,"逾期解冻","2.88","成功",mch),
            row(4,"分账回退","2.50","成功",ACCOUNT),
            row(5,"分出","1.50","失败",ACCOUNT)]
    if repeated:
        rows[1][5] = rows[0][5]
    return _csv(HEADER, rows, SUMMARY, summary or ["5.0","3.00","1.50","4.00","2.50"])


def test_parse_official_split_template_variants_and_strict_rejection():
    merchant = "1234567890"
    raw = _bill(merchant)
    parsed = parse_bill(raw, "SPLIT", DAY, merchant, "synthetic-app")
    assert parsed == parse_official_split(raw, DAY, merchant, "synthetic-app")
    assert parsed.format == FORMAT
    assert parsed.totals_fen == {"split":300,"failed_returned":150,"unfreeze":400,"split_return":250}
    assert {r["bill_event"] for r in parsed.rows} == {
        "SPLIT", "SPLIT_UNFREEZE", "EXPIRED_UNFREEZE", "SPLIT_RETURN", "SPLIT_UNCONFIRMED"}
    assert parse_official_split(_bill(merchant, initiator="1234567891"), DAY, merchant, "synthetic-app").rows == parsed.rows
    with pytest.raises(BillError, match="发起方编号"):
        parse_official_split(_bill(merchant, initiator="bogus"), DAY, merchant, "synthetic-app")
    assert all("receiver_type" not in row and "appid" not in row for row in parsed.rows)
    assert ACCOUNT not in repr(parsed) and DESCRIPTION not in repr(parsed)
    for raw in (_bill(merchant, merchant="1234567891"), _bill(merchant, first_amount="3.001"),
                _bill(merchant, first_status="处理中"), _bill(merchant, repeated=True),
                _bill(merchant, summary=[5,"3.01","1.50","4.00","2.50"])):
        with pytest.raises(BillError) as error:
            parse_official_split(raw, DAY, merchant, "synthetic-app")
        assert ACCOUNT not in str(error.value)
    with pytest.raises(BillError):
        parse_official_split(_bill(merchant), date(2026,12,25), merchant, "synthetic-app")


def test_official_split_import_holds_unattributed_and_non_payout_evidence():
    with isolated_test_schema() as dsn:
        cfg=make_test_hope_settings(dsn)
        clock=Clock(datetime(2026,12,25,10,0,tzinfo=BJ_TZ))
        app=create_hope_app(cfg,clock=clock)
        pg=app.state.hope_pg
        try:
            raw=_bill(cfg.wxpay_mchid)
            preview=apply_bill(pg,cfg,clock,"SPLIT",DAY,raw,None,operator="test")
            result=apply_bill(pg,cfg,clock,"SPLIT",DAY,raw,preview["file_digest"],operator="test")
            assert result["status"]=="IMPORTED"
            with pg.transaction() as conn:
                rows=conn.execute("SELECT event_kind,reason,evidence FROM hope_bill_differences").fetchall()
                assert len(rows)==5
                assert {r["reason"] for r in rows}=={"INSUFFICIENT_EVIDENCE"}
                assert ACCOUNT not in repr(rows) and DESCRIPTION not in repr(rows)
                assert conn.execute("SELECT count(*) AS n FROM profit_sharing_intents").fetchone()["n"]==0
        finally:
            pg.close()
