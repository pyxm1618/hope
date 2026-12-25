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
