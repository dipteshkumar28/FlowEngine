import base64

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.email import transactional


@pytest.fixture(autouse=True)
def isolated_auth_config(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "google_client_id", "")
    monkeypatch.setattr(settings, "google_client_secret", SecretStr(""))
    monkeypatch.setattr(settings, "recaptcha_site_key", "")
    monkeypatch.setattr(settings, "recaptcha_secret_key", SecretStr(""))
    monkeypatch.setattr(settings, "gmail_client_id", "")
    monkeypatch.setattr(settings, "gmail_client_secret", SecretStr(""))
    monkeypatch.setattr(settings, "gmail_refresh_token", SecretStr(""))
    monkeypatch.setattr(settings, "gmail_sender_email", "")


@pytest.fixture
def dedicated_sender(monkeypatch):
    monkeypatch.setattr(settings, "gmail_client_id", "transactional-test-client")
    monkeypatch.setattr(settings, "gmail_client_secret", SecretStr("transactional-test-secret"))
    monkeypatch.setattr(settings, "gmail_refresh_token", SecretStr("transactional-test-refresh"))
    monkeypatch.setattr(settings, "gmail_sender_email", "sender@example.com")
    monkeypatch.setenv("FLOWENGINE_VAULT_ACTIVE_KEY", "mailtest")
    key = base64.b64encode(bytes(range(32))).decode()
    monkeypatch.setenv("FLOWENGINE_VAULT_KEYS", '{"mailtest":"' + key + '"}')
    captured = []

    async def deliver(_sender, to, subject, body, identifier):
        captured.append((to, subject, body))
        return str(identifier)

    monkeypatch.setattr(transactional.GmailSender, "deliver", deliver)
    return captured
