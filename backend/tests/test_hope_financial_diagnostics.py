from app.hope.financial_diagnostics import safe_financial_reason, split_log_json


def test_diagnostics_do_not_store_raw_provider_or_exception_content():
    raw = '{"code":"RESOURCE_NOT_EXISTS","state":"PROCESSING","receivers":[{"account":"private","amount":300}],"message":"private","unsplit_amount":1000}'
    assert split_log_json(raw) == '{"code":"RESOURCE_NOT_EXISTS","state":"PROCESSING","unsplit_amount":1000}'
    assert split_log_json('{"code":"arbitrary_sensitive","state":["arbitrary"],"unsplit_amount":true}') == "{}"
    assert split_log_json("Traceback: private") == "{}"
    assert safe_financial_reason("TX_MISMATCH:private") == "TX_MISMATCH"
    assert safe_financial_reason("private") == "PROVIDER_ERROR"


def test_audit_remediation_scrubs_only_targeted_old_reason_fields():
    from datetime import datetime, timezone
    from pathlib import Path

    from app.hope.clock import Clock
    from app.hope.pg import PgDatabase
    from tests.pg_test_helper import isolated_test_schema, make_test_hope_settings

    with isolated_test_schema() as dsn:
        clock=Clock(datetime(2026,12,24,10,0,tzinfo=timezone.utc))
        pg=PgDatabase(make_test_hope_settings(dsn),clock=clock)
        try:
            with pg.transaction("api") as conn:
                for event,why in [("SPLIT_MANUAL_REVIEW_ALERT","TX_MISMATCH:private"),
                    ("REFUND_RECONCILIATION_ESCALATED","secret provider error"),
                    ("REFUND_FACT_MISMATCH_KEEP_POLLING","TX_MISMATCH:old provider body"),("ORDER_CHANNEL_CHECK","permitted unrelated note")]:
                    conn.execute("""INSERT INTO audit_events(actor_type,actor_id,event_type,resource_type,resource_id,reason,created_at)
                        VALUES ('SYSTEM','fixture',%s,'ORDER','sale-fixture',%s,%s)""",(event,why,clock.now_utc()))
                sql=Path(__file__).parents[1]/"migrations/0021_financial_audit_reason_scrub.sql"
                conn.execute(sql.read_text())
                result=conn.execute("SELECT reason,resource_id FROM audit_events WHERE actor_id='fixture' ORDER BY id").fetchall()
                assert [r["reason"] for r in result]==["TX_MISMATCH","LEGACY_REDACTED","TX_MISMATCH","permitted unrelated note"]
                assert {r["resource_id"] for r in result}=={"sale-fixture"}
        finally:
            pg.close()
