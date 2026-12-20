from app.hope.financial_diagnostics import safe_financial_reason, split_log_json


def test_diagnostics_do_not_store_raw_provider_or_exception_content():
    raw = '{"code":"RESOURCE_NOT_EXISTS","state":"PROCESSING","receivers":[{"account":"private","amount":300}],"message":"private","unsplit_amount":1000}'
    assert split_log_json(raw) == '{"code":"RESOURCE_NOT_EXISTS","state":"PROCESSING","unsplit_amount":1000}'
    assert split_log_json('{"code":"arbitrary_sensitive","state":["arbitrary"],"unsplit_amount":true}') == "{}"
    assert split_log_json("Traceback: private") == "{}"
    assert safe_financial_reason("TX_MISMATCH:private") == "TX_MISMATCH"
    assert safe_financial_reason("private") == "PROVIDER_ERROR"
