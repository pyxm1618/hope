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
