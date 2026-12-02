from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from mailer import make_sender
from app import create_app


def test_yandex_smtp_message(monkeypatch):
    monkeypatch.setenv('WASHTIME_FROM_EMAIL', 'sender@yandex.ru')
    monkeypatch.setenv('WASHTIME_SMTP_PASSWORD', 'test-app-password')
    with patch('mailer.smtplib.SMTP_SSL') as smtp:
        connection = smtp.return_value.__enter__.return_value
        connection.send_message.return_value = {}
        make_sender('yandex', False)('recipient@example.com', '012345')
        assert smtp.call_args.args == ('smtp.yandex.ru', 465)
        assert smtp.call_args.kwargs['context'].check_hostname
        connection.login.assert_called_once_with('sender@yandex.ru', 'test-app-password')
        message = connection.send_message.call_args.args[0]
        assert message['To'] == 'recipient@example.com'
        assert '012345' in message.get_content()


def test_missing_credentials(monkeypatch):
    monkeypatch.delenv('WASHTIME_SMTP_PASSWORD', raising=False)
    with pytest.raises(RuntimeError):
        make_sender('yandex', False)


def test_mail_failure_visible(tmp_path):
    def fail(email, code):
        raise OSError('private-provider-error')
    client = TestClient(create_app(tmp_path / 'test.sqlite3', email_sender=fail))
    token = client.get('/api/bootstrap').json()['csrf_token']
    response = client.post('/api/register', json={'name':'Tester','email':'recipient@example.com','password':'StrongPassword123','terms_accepted':True,'privacy_accepted':True,'legal_version':'2026-11-28-v1'}, headers={'x-csrf-token':token})
    assert response.status_code == 503
    assert 'Не удалось отправить письмо' in response.text
    assert 'private-provider-error' not in response.text


def test_hero_duration(tmp_path):
    client = TestClient(create_app(tmp_path / 'test.sqlite3'))
    response = client.get('/')
    assert '60 минут' in response.text
    assert '90 минут' not in response.text
    assert response.headers['cache-control'] == 'no-cache'
