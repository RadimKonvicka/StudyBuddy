"""Testy limitů proti zneužití: volání AI za minutu a za den, počet témat, registrace z jedné IP.

Skutečné AI se nevolá – používáme fixture `fake_ai` z test_learning.py.
"""
from datetime import timedelta

import pytest

from app.config import get_settings
from app.models import AiCall, utcnow
from tests.conftest import register
from tests.test_learning import fake_ai  # noqa: F401  (fixture se použije podle jména parametru)


def _new_subject(client, headers, title="Fotosyntéza"):
    return client.post("/api/subjects", json={"title": title, "level": ""}, headers=headers)


@pytest.fixture
def limits(monkeypatch):
    """Umožní v testu dočasně změnit limity z config.py (po testu se vrátí zpět)."""
    settings = get_settings()

    def set_(**values):
        for name, value in values.items():
            monkeypatch.setattr(settings, name, value)

    return set_


def test_minute_limit(client, auth_headers, fake_ai, limits):  # noqa: F811
    limits(ai_limit_per_minute=5, ai_limit_per_day=30, max_subjects_per_user=20)
    for i in range(5):
        assert _new_subject(client, auth_headers, f"Téma {i}").status_code == 201

    r = _new_subject(client, auth_headers, "Šesté téma")
    assert r.status_code == 429
    assert "za minutu" in r.json()["detail"]

    # limit platí pro každé AI volání, nejen pro nová témata
    subject_id = client.get("/api/subjects", headers=auth_headers).json()[0]["id"]
    subject = client.get(f"/api/subjects/{subject_id}", headers=auth_headers).json()
    r = client.post(f"/api/subtopics/{subject['subtopics'][0]['id']}/lesson", headers=auth_headers)
    assert r.status_code == 429

    # jiný uživatel má vlastní limit
    other = register(client, email="bob@example.com", name="Bob")
    assert _new_subject(client, other).status_code == 201


def test_day_limit(client, auth_headers, fake_ai, limits, db_session_factory):  # noqa: F811
    limits(ai_limit_per_minute=100, ai_limit_per_day=30)
    user_id = client.get("/api/auth/me", headers=auth_headers).json()["id"]

    db = db_session_factory()
    now = utcnow()
    # 29 volání před dvěma hodinami (do denního limitu se počítají, do minutového ne)
    db.add_all(AiCall(user_id=user_id, created_at=now - timedelta(hours=2)) for _ in range(29))
    # starý záznam: do limitu se nepočítá a při dalším volání ho úklid smaže
    db.add(AiCall(user_id=user_id, created_at=now - timedelta(days=3)))
    db.commit()

    assert _new_subject(client, auth_headers).status_code == 201  # 30. volání za den ještě projde
    r = _new_subject(client, auth_headers)
    assert r.status_code == 429
    assert "Dnešní limit" in r.json()["detail"]

    db.expire_all()
    assert db.query(AiCall).count() == 30  # 29 + 1 nové, záznam starý 3 dny je smazaný
    db.close()


def test_subject_limit(client, auth_headers, fake_ai, limits, db_session_factory):  # noqa: F811
    limits(max_subjects_per_user=2)
    first = _new_subject(client, auth_headers, "První").json()
    assert _new_subject(client, auth_headers, "Druhé").status_code == 201

    r = _new_subject(client, auth_headers, "Třetí")
    assert r.status_code == 409
    assert "smaž" in r.json()["detail"]
    # odmítnutí kvůli počtu témat nespotřebuje volání AI
    db = db_session_factory()
    assert db.query(AiCall).count() == 2
    db.close()

    # limit platí i pro nahrání podkladů
    files = [("files", ("zapisky.txt", ("Fotosyntéza probíhá v chloroplastech. " * 20).encode(), "text/plain"))]
    assert client.post("/api/subjects/upload", files=files, headers=auth_headers).status_code == 409

    # po smazání jednoho tématu jde založit nové
    assert client.delete(f"/api/subjects/{first['id']}", headers=auth_headers).status_code == 204
    assert _new_subject(client, auth_headers, "Třetí").status_code == 201


def test_register_limit(client):
    for i in range(5):
        register(client, email=f"user{i}@example.com", name=f"User {i}")

    r = client.post(
        "/api/auth/register",
        json={"email": "user5@example.com", "password": "tajneheslo1", "display_name": "User 5"},
    )
    assert r.status_code == 429
    assert "moc pokusů o registraci" in r.json()["detail"]


def test_celoaplikacni_denni_strop(client, fake_ai, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_global_per_day", 2)
    ana = register(client, email="ana@example.com")
    bob = register(client, email="bob@example.com", name="Bob")
    assert client.post("/api/subjects", json={"title": "Téma 1", "level": ""}, headers=ana).status_code == 201
    assert client.post("/api/subjects", json={"title": "Téma 2", "level": ""}, headers=bob).status_code == 201
    r = client.post("/api/subjects", json={"title": "Téma 3", "level": ""}, headers=ana)
    assert r.status_code == 429 and "pro všechny" in r.json()["detail"]
