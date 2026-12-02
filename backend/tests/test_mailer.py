"""Testy odesílání e-mailů – nic se doopravdy neposílá, HTTP i SMTP nahradíme."""
import pytest

from app import mailer
from app.config import get_settings


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()
    for name, value in dict(brevo_api_key="", smtp_user="", smtp_password="", mail_from="").items():
        monkeypatch.setattr(s, name, value)
    return s


class FakeResponse:
    def __init__(self, status_code, text=""):
        self.status_code, self.text = status_code, text


def test_brevo_is_used_when_key_is_set(settings, monkeypatch):
    settings.brevo_api_key, settings.mail_from = "klic", "studybuddy@gmail.com"
    calls = []
    monkeypatch.setattr(mailer.httpx, "post", lambda url, **kw: calls.append((url, kw)) or FakeResponse(201))
    monkeypatch.setattr(mailer, "_send_smtp", lambda *a: pytest.fail("SMTP se nemá použít"))

    mailer.send_email("ana@example.com", "Předmět", "Text s odkazem")

    url, kw = calls[0]
    assert url == mailer.BREVO_URL
    assert kw["headers"]["api-key"] == "klic"
    assert kw["json"]["sender"]["email"] == "studybuddy@gmail.com"
    assert kw["json"]["to"] == [{"email": "ana@example.com"}]


def test_brevo_error_raises(settings, monkeypatch):
    settings.brevo_api_key = "spatny"
    monkeypatch.setattr(mailer.httpx, "post", lambda url, **kw: FakeResponse(401, "Key not found"))
    with pytest.raises(mailer.MailError):
        mailer.send_email("ana@example.com", "Předmět", "Text")


def test_no_link_in_production_log(settings, monkeypatch, caplog):
    monkeypatch.setattr(settings, "environment", "production")
    mailer.send_email("ana@example.com", "Předmět", "https://web/reset?token=TAJNE")
    assert "TAJNE" not in caplog.text
    assert "neposlal" in caplog.text
