import pytest

from app.hope.sms import MockSmsProvider, TencentCloudSmsProvider
from tests.pg_test_helper import make_test_hope_settings


@pytest.fixture
def tencent_wire(monkeypatch):
    cfg = make_test_hope_settings(
        'postgresql://localhost/hope_test',
        base_overrides={'mock_mode': False},
        app_env='staging',
        sms_provider='tencent',
        sms_app_id='1000000000',
        sms_sign_name='离线测试签名',
        sms_template_id_verify='10001',
        sms_template_id_unlock='10002',
    )
    provider = TencentCloudSmsProvider(cfg)
    requests = []

    def record_request(action, payload):
        requests.append((action, payload))
        return 200, {'Response': {'SendStatusSet': [{'Code': 'Ok', 'SerialNo': 'offline'}]}}

    monkeypatch.setattr(provider, '_tc3_request', record_request)
    return provider, requests


def test_tencent_unlock_reminder_uses_zero_variable_template(tencent_wire):
    provider, requests = tencent_wire
    response = provider.send_unlock_reminder('00000000000', '2027-01-01', 'https://example.invalid/h5')
    assert requests == [('SendSms', {
        'PhoneNumberSet': ['+8600000000000'],
        'SmsSdkAppId': '1000000000',
        'SignName': '离线测试签名',
        'TemplateId': '10002',
        'TemplateParamSet': [],
    })]
    assert (response.status, response.provider_msg_id) == ('SENT', 'offline')


def test_tencent_verification_keeps_code_then_five_minutes(tencent_wire):
    provider, requests = tencent_wire
    provider.send_verification_code('00000000000', '123456')
    assert requests == [('SendSms', {
        'PhoneNumberSet': ['+8600000000000'],
        'SmsSdkAppId': '1000000000',
        'SignName': '离线测试签名',
        'TemplateId': '10001',
        'TemplateParamSet': ['123456', '5'],
    })]


def test_mock_reminder_still_records_the_internal_unlock_date():
    provider = MockSmsProvider()
    provider.send_unlock_reminder('00000000000', '2027-01-01', 'https://example.invalid/h5')
    assert provider.sent_reminders[0]['unlock_date'] == '2027-01-01'


@pytest.mark.parametrize("http,result,expected,serial",[
    (200,{"RequestId":"normal-incomplete"},"UNKNOWN",""),
    (200,{"RequestId":"empty-result","SendStatusSet":[]},"UNKNOWN",""),
    (200,{"RequestId":"tracking-only","SendStatusSet":[{"SerialNo":"tracked"}]},"UNKNOWN","tracked"),
    (200,{"SendStatusSet":[{"Code":False}]},"UNKNOWN",""),
    (200,{"SendStatusSet":[{"Code":"Ok"},{"Code":"FailedOperation.TemplateIncorrectOrUnapproved"}]},"UNKNOWN",""),
    (200,{"Error":{"Code":"InternalError.SendAndRecvFail"}},"UNKNOWN",""),
    (200,{"Error":{"Code":"InvalidParameterValue.IncorrectPhoneNumber"}},"FAILED",""),
    (400,{"Error":{"Code":"InvalidParameterValue.IncorrectPhoneNumber"}},"FAILED",""),
    (200,{"Error":{"Code":"InvalidParameterValue.IncorrectPhoneNumber"},"SendStatusSet":[]},"FAILED",""),
    (200,{"Error":{"Code":"InvalidParameterValue.IncorrectPhoneNumber"},"SendStatusSet":[{"Code":"Ok","SerialNo":"original"}]},"UNKNOWN","original"),
    (200,{"Error":"malformed","SendStatusSet":[{"Code":"Ok","SerialNo":"original"}]},"UNKNOWN","original"),
    (200,{"SendStatusSet":[{"Code":"FailedOperation.TemplateIncorrectOrUnapproved","SerialNo":""}]},"FAILED",""),
    (200,{"SendStatusSet":[{"Code":"FailedOperation.TemplateIncorrectOrUnapproved","SerialNo":"original"}]},"UNKNOWN","original"),
    (200,{"SendStatusSet":[{"Code":"Ok","SerialNo":"accepted"}]},"SENT","accepted"),
    (200,{"SendStatusSet":[{"Code":"Ok","SerialNo":"s"*192}]},"SENT","s"*192),
    (200,{"SendStatusSet":[{"Code":"Ok","SerialNo":"s"*257}]},"UNKNOWN",""),
    (200,{"SendStatusSet":[{"Code":"Ok","SerialNo":"bad original"}]},"UNKNOWN",""),
    (503,{"Error":{"Code":"InvalidParameterValue.IncorrectPhoneNumber"}},"UNKNOWN",""),
])
def test_tencent_single_send_distinguishes_rejection_from_incomplete_response(tencent_wire,monkeypatch,http,result,expected,serial):
    provider, _=tencent_wire
    monkeypatch.setattr(provider,"_tc3_request",lambda *_:(http,{"Response":result}))
    response=provider.send_unlock_reminder("00000000000","2027-01-01","https://example.invalid/h5")
    assert (response.status,response.provider_msg_id)==(expected,serial)


@pytest.mark.parametrize("code",[
    "InternalError.Timeout", "InternalError.UnknownError", "InternalError.OtherError",
    "FailedOperation.FutureUndocumentedStatus", "InvalidParameterValue.InvalidPhoneNumber",
])
@pytest.mark.parametrize("shape,tracking",[
    ("Error",""), ("SendStatusSet",""), ("SendStatusSet","original-send-serial"),
])
def test_tencent_undetermined_outcome_is_query_only(tencent_wire, monkeypatch, code, shape, tracking):
    provider, _ = tencent_wire
    status = {"Code": code, "Message": "raw diagnostic must not appear"}
    if tracking:
        status["SerialNo"] = tracking
    body = {"Response": {"RequestId": "diagnostic-request", shape: status if shape == "Error" else [status]}}
    monkeypatch.setattr(provider, "_tc3_request", lambda *_: (200, body))
    response = provider.send_unlock_reminder("00000000000", "2027-01-01", "https://example.invalid/h5")
    assert (response.status, response.provider_msg_id) == ("UNKNOWN", tracking)
    assert code in response.sanitized_meta and "raw diagnostic" not in response.sanitized_meta


@pytest.mark.parametrize("reply,expected", [
    (None, "UNKNOWN"),
    ({"Response": None}, "UNKNOWN"),
    ({"Response": "not-an-object"}, "UNKNOWN"),
    ({"Response": {"PullSmsSendStatusSet": 42}}, "UNKNOWN"),
    ({"Response": {"PullSmsSendStatusSet": [{"SerialNo": "unrelated", "ReportStatus": "SUCCESS"}]}}, "UNKNOWN"),
    ({"Response": {"PullSmsSendStatusSet": [{"SerialNo": "tracked", "ReportStatus": "SUCCESS"}]}}, "SENT"),
    ({"Response": {"PullSmsSendStatusSet": [{"SerialNo": "tracked", "ReportStatus": "FAIL"}]}}, "FAILED"),
    ({"Response": {"PullSmsSendStatusSet": [{"SerialNo": "tracked"}]}}, "UNKNOWN"),
    ({"Response": {"PullSmsSendStatusSet": [{"SerialNo": "tracked", "ReportStatus": "FAIL"},
                                          {"SerialNo": "tracked", "ReportStatus": "SUCCESS"}]}}, "UNKNOWN"),
])
def test_tencent_query_requires_a_trustworthy_matching_serial(tencent_wire, monkeypatch, reply, expected):
    provider, _ = tencent_wire
    monkeypatch.setattr(provider, "_tc3_request", lambda *_: (200, reply))
    assert provider.query_delivery_status(provider_msg_id="tracked", phone="00000000000") == expected


@pytest.mark.parametrize("report,crash", [
    ("SUCCESS", False), ("FAIL", False), ("FAIL", True), (None, False), ("EXPIRED", False),
])
def test_unlock_submission_waits_for_matched_delivery(tencent_wire, monkeypatch, report, crash):
    from datetime import datetime
    from app.hope.auth import resolve_or_create_user
    from app.hope.clock import BJ_TZ
    from app.hope.sms import SmsReminderService
    from tests.pg_test_helper import seal_test_buyer
    from tests.test_hope_m4_ai_sms_ops import _setup, _buy_paid

    adapter, calls = tencent_wire

    def wire(action, payload):
        calls.append(action)
        if action == "SendSms":
            entry = {"Code": "Ok"}
            if report:
                entry["SerialNo"] = "tracked"
            return 200, {"Response": {"SendStatusSet": [entry]}}
        assert action == "PullSmsSendStatusByPhoneNumber"
        entries = [{"SerialNo": "different", "ReportStatus": "SUCCESS"}]
        if len(calls) == 3:
            entries.append({"SerialNo": "tracked", "ReportStatus": report})
        return 200, {"Response": {"PullSmsSendStatusSet": entries}}

    monkeypatch.setattr(adapter, "_tc3_request", wire)

    with _setup(datetime(2026, 12, 24, 20, tzinfo=BJ_TZ)) as (pg, gateway, cfg, cipher, clock):
        with pg.transaction("api") as conn:
            buyer = resolve_or_create_user(conn, cfg, openid="synthetic-receipt", now=clock.now_utc())
        eid = _buy_paid(pg, gateway, cfg, clock, buyer)["experience_id"]
        seal_test_buyer(pg, cfg, clock, buyer["id"], eid)
        mock = MockSmsProvider()
        setup = SmsReminderService(pg, cipher, cfg, clock, provider=mock)
        params = dict(phone="13800000001", user_id=buyer["id"], experience_id=eid)
        setup.request_verification_code(**params)
        setup.subscribe_unlock_reminder(**params, code=mock.sent_codes[params["phone"]])
        service = SmsReminderService(pg, cipher, adapter.cfg, clock, provider=adapter)
        clock.set(datetime(2027, 12, 24, 10, tzinfo=BJ_TZ))

        def cycle(seconds):
            clock.advance(seconds=seconds)
            return service.dispatch_due_reminders(limit=1)[0]["status"]

        if crash:
            # Simulate process loss after logging SendSms but before updating the subscription.
            with monkeypatch.context() as patch:
                patch.setattr(service, "_guarded_update", lambda *args, **kwargs: False)
                assert cycle(0) == "ABORTED_CONSENT_OR_LEASE_CHANGED"
            assert cycle(91) == "UNKNOWN_PENDING_QUERY"
        else:
            assert cycle(0) == "UNKNOWN_PENDING_QUERY"
            if report == "EXPIRED":
                assert cycle(86400) == "FAILED_FINAL"
                assert calls == ["SendSms"]
                with pg.transaction("worker") as conn:
                    row = conn.execute("SELECT phone_encrypted, sent_at FROM sms_subscriptions WHERE experience_id=%s", (eid,)).fetchone()
                assert not row["phone_encrypted"] and row["sent_at"] is None
                return
            if report:
                assert cycle(31) == "UNKNOWN_PENDING_QUERY"
        if not report:
            assert cycle(301) == "UNKNOWN_PENDING_QUERY"
            assert calls == ["SendSms"]
            return
        delivered = report == "SUCCESS"
        assert cycle(61) == ("SENT_CONFIRMED_BY_QUERY" if delivered else "FAILED_FINAL")
        assert service.dispatch_due_reminders(limit=1) == []
        assert calls == ["SendSms", "PullSmsSendStatusByPhoneNumber", "PullSmsSendStatusByPhoneNumber"]
        with pg.transaction("worker") as conn:
            row = conn.execute("""SELECT status, sent_at, phone_encrypted, last_error, query_attempts
                                  FROM sms_subscriptions WHERE experience_id=%s""", (eid,)).fetchone()
        assert row["query_attempts"] == 2
        assert row["status"] == ("SENT" if delivered else "FAILED_FINAL")
        assert bool(row["sent_at"]) is delivered and not row["phone_encrypted"]
        assert row["last_error"] == ("" if delivered else "PROVIDER_REPORTED_FAIL")
