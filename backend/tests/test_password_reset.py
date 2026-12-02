"""Testy obnovy zapomenutého hesla. Skutečné e-maily se neposílají – `send_email` nahradíme."""
import re
from datetime import timedelta

import pytest

from app.models import PasswordReset, utcnow
from app.routers import auth as auth_router
from tests.conftest import register


@pytest.fixture
def outbox(monkeypatch):
    """Místo odeslání e-mailu si ho jen uložíme do seznamu."""
    sent = []
    monkeypatch.setattr(auth_router, "send_email", lambda to, subject, text: sent.append((to, text)))
    return sent


def _token(text: str) -> str:
    return re.search(r"/reset\?token=([\w-]+)", text).group(1)


def _login(client, password, email="ana@example.com"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_forgot_same_answer_for_unknown_email(client, outbox):
    register(client)
    known = client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    unknown = client.post("/api/auth/forgot", json={"email": "nikdo@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()  # nejde poznat, jestli účet existuje
    assert [to for to, _ in outbox] == ["ana@example.com"]  # e-mail jen existujícímu účtu


def test_reset_password_flow(client, outbox, db_session_factory):
    register(client, password="stareheslo1")
    client.post("/api/auth/forgot", json={"email": "ANA@example.com"})
    token = _token(outbox[0][1])

    # v databázi není token, jen jeho otisk
    db = db_session_factory()
    assert db.query(PasswordReset).one().token_hash != token
    db.close()

    r = client.post("/api/auth/reset", json={"token": token, "password": "noveheslo1"})
    assert r.status_code == 200 and r.json()["access_token"]  # rovnou přihlášen

    assert _login(client, "noveheslo1").status_code == 200
    assert _login(client, "stareheslo1").status_code == 401

    # odkaz jde použít jen jednou
    r = client.post("/api/auth/reset", json={"token": token, "password": "jineheslo1"})
    assert r.status_code == 400
    assert "neplatný nebo vypršel" in r.json()["detail"]


def test_reset_expired_and_old_links(client, outbox, db_session_factory):
    register(client)
    client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    old, new = _token(outbox[0][1]), _token(outbox[1][1])

    # starší odkaz přestal platit, když přišel nový
    assert client.post("/api/auth/reset", json={"token": old, "password": "noveheslo1"}).status_code == 400

    # odkaz po hodině vyprší
    db = db_session_factory()
    reset = db.query(PasswordReset).one()
    reset.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    db.close()
    assert client.post("/api/auth/reset", json={"token": new, "password": "noveheslo1"}).status_code == 400


def test_reset_validation_and_rate_limit(client, outbox):
    register(client)
    client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    r = client.post("/api/auth/reset", json={"token": _token(outbox[0][1]), "password": "kratke"})
    assert r.status_code == 422  # heslo musí mít aspoň 8 znaků

    for _ in range(4):
        client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    r = client.post("/api/auth/forgot", json={"email": "ana@example.com"})
    assert r.status_code == 429
