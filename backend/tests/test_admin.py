"""Testy administrace: kdo je admin, přehled uživatelů a neomezený přístup bez limitů.

Skutečné AI se nevolá – používáme fixture `fake_ai` z test_learning.py.
"""
import pytest

from app.config import get_settings
from tests.conftest import register
from tests.test_learning import fake_ai  # noqa: F401  (fixture se použije podle jména parametru)


@pytest.fixture
def admin(client, monkeypatch):
    """Zaregistruje admina a vrátí hlavičku s jeho tokenem.

    Pořadí jako v reálu: nejdřív registrace, pak přidání e-mailu do ADMIN_EMAILS
    (registrovat e-mail, který už v seznamu je, nejde – viz test_security.py).
    """
    headers = register(client, email="boss@example.com", name="Boss")
    monkeypatch.setattr(get_settings(), "admin_emails", "Boss@Example.com")
    return headers


def _new_subject(client, headers, title="Fotosyntéza"):
    return client.post("/api/subjects", json={"title": title, "level": ""}, headers=headers)


def _id(client, headers):
    return client.get("/api/auth/me", headers=headers).json()["id"]


def test_me_shows_admin_flag(client, admin, auth_headers):
    me = client.get("/api/auth/me", headers=admin).json()
    assert me["is_admin"] is True and me["unlimited"] is True
    me = client.get("/api/auth/me", headers=auth_headers).json()
    assert me["is_admin"] is False and me["unlimited"] is False


def test_non_admin_gets_403(client, auth_headers):
    r = client.get("/api/admin/users", headers=auth_headers)
    assert r.status_code == 403
    assert "administrátor" in r.json()["detail"]
    assert client.get("/api/admin/users").status_code == 401


def test_admin_lists_users(client, admin, auth_headers, fake_ai):  # noqa: F811
    assert _new_subject(client, auth_headers).status_code == 201
    users = client.get("/api/admin/users", headers=admin).json()

    ana = next(u for u in users if u["email"] == "ana@example.com")
    assert ana["subject_count"] == 1
    assert ana["ai_calls_today"] == 1
    assert ana["online"] is True  # právě poslala požadavek
    assert "password_hash" not in ana  # heslo se nikdy neposílá


def test_admin_has_no_limits(client, admin, fake_ai, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "ai_limit_per_minute", 2)
    monkeypatch.setattr(get_settings(), "max_subjects_per_user", 2)
    for i in range(4):
        assert _new_subject(client, admin, f"Téma {i}").status_code == 201


def test_grant_and_revoke_unlimited(client, admin, auth_headers, fake_ai, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "ai_limit_per_minute", 1)
    ana_id = _id(client, auth_headers)
    assert _new_subject(client, auth_headers, "Téma 1").status_code == 201
    assert _new_subject(client, auth_headers, "Téma 2").status_code == 429

    r = client.put(f"/api/admin/users/{ana_id}/unlimited", json={"unlimited": True}, headers=admin)
    assert r.status_code == 200 and r.json()["unlimited"] is True
    assert _new_subject(client, auth_headers, "Téma 3").status_code == 201
    assert _new_subject(client, auth_headers, "Téma 4").status_code == 201

    r = client.put(f"/api/admin/users/{ana_id}/unlimited", json={"unlimited": False}, headers=admin)
    assert r.json()["unlimited"] is False
    assert _new_subject(client, auth_headers, "Téma 5").status_code == 429


def test_unlimited_edge_cases(client, admin, auth_headers):
    # admin si neomezený přístup vypnout nemůže, student si ho nemůže dát sám
    admin_id = _id(client, admin)
    r = client.put(f"/api/admin/users/{admin_id}/unlimited", json={"unlimited": False}, headers=admin)
    assert r.status_code == 409
    ana_id = _id(client, auth_headers)
    r = client.put(f"/api/admin/users/{ana_id}/unlimited", json={"unlimited": True}, headers=auth_headers)
    assert r.status_code == 403
    assert client.put("/api/admin/users/999/unlimited", json={"unlimited": True}, headers=admin).status_code == 404


def test_grant_by_email(client, admin, fake_ai, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "ai_limit_per_minute", 1)
    bob = register(client, email="bob@example.com", name="Bob")

    r = client.post("/api/admin/unlimited", json={"email": "BOB@example.com"}, headers=admin)
    assert r.status_code == 200 and r.json()["unlimited"] is True
    for i in range(3):
        assert _new_subject(client, bob, f"Téma {i}").status_code == 201

    # uživatel bez limitů není admin: nevidí administraci a nemůže přidávat další lidi
    assert client.get("/api/admin/users", headers=bob).status_code == 403
    r = client.post("/api/admin/unlimited", json={"email": "boss@example.com"}, headers=bob)
    assert r.status_code == 403

    r = client.post("/api/admin/unlimited", json={"email": "nikdo@example.com"}, headers=admin)
    assert r.status_code == 404
    assert "zaregistruje" in r.json()["detail"]


def test_admin_deletes_user(client, admin, fake_ai, db_session_factory):  # noqa: F811
    from app.models import Group, Subject, User

    bob = register(client, email="bob@example.com", name="Bob")
    bob_id = _id(client, bob)
    assert _new_subject(client, bob).status_code == 201
    group = client.post("/api/groups", json={"name": "4.A"}, headers=bob).json()

    # nejdřív se nesmí dát smazat admin a ne-admin nesmí mazat nikoho
    assert client.delete(f"/api/admin/users/{_id(client, admin)}", headers=admin).status_code == 409
    assert client.delete(f"/api/admin/users/{bob_id}", headers=bob).status_code == 403

    assert client.delete(f"/api/admin/users/{bob_id}", headers=admin).status_code == 204
    assert client.delete(f"/api/admin/users/{bob_id}", headers=admin).status_code == 404

    db = db_session_factory()
    assert db.get(User, bob_id) is None
    assert db.query(Subject).filter_by(user_id=bob_id).count() == 0  # témata smazala kaskáda
    # třída, kde byl jediným učitelem, zmizela taky
    assert db.get(Group, group["id"]) is None
    db.close()
    # smazaný uživatel se už nepřihlásí ani se starým tokenem
    assert client.get("/api/auth/me", headers=bob).status_code == 401
