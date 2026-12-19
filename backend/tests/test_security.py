"""Testy zabezpečení přihlášení: podvržená IP, čítače pokusů, vyhrazené e-maily, zneplatnění tokenů."""
from datetime import datetime, timedelta, timezone

import jwt

from app.config import get_settings
from app.models import TokenReset
from app.routers import auth as auth_router
from app.security import ALGORITHM
from tests.conftest import register

LOGIN = "/api/auth/login"


def _bad_login(client, email="ana@example.com", ip=None):
    headers = {"X-Forwarded-For": ip} if ip else {}
    return client.post(LOGIN, json={"email": email, "password": "spatne-heslo"}, headers=headers)


def test_podvrzena_ip_neobejde_limit(client):
    register(client)
    # útočník si pokaždé vymyslí jinou IP na začátku hlavičky; proxy připíše skutečnou na konec
    for i in range(8):
        _bad_login(client, email=f"nikdo{i}@example.com", ip=f"10.0.0.{i}, 203.0.113.5")
    r = _bad_login(client, email="jiny@example.com", ip="10.9.9.9, 203.0.113.5")
    assert r.status_code == 429


def test_skutecna_ip_z_konce_hlavicky(client):
    from starlette.requests import Request

    req = Request({"type": "http", "headers": [(b"x-forwarded-for", b"1.1.1.1, 2.2.2.2")], "client": ("9.9.9.9", 1)})
    assert auth_router._client_key(req) == "2.2.2.2"
    # skutečná hlavička z Renderu: uživatel, Cloudflare, vnitřní proxy Renderu (10.x)
    chain = b"91.225.86.63, 172.71.15.134, 10.29.28.37"
    req = Request({"type": "http", "headers": [(b"x-forwarded-for", chain)], "client": ("10.0.0.1", 1)})
    assert auth_router._client_key(req) == "91.225.86.63"
    # útočník přidá vlastní adresu na začátek – nic se nezmění
    chain = b"8.8.8.8, 91.225.86.63, 172.71.15.134, 10.29.28.37"
    req = Request({"type": "http", "headers": [(b"x-forwarded-for", chain)], "client": ("10.0.0.1", 1)})
    assert auth_router._client_key(req) == "91.225.86.63"
    req = Request({"type": "http", "headers": [], "client": ("9.9.9.9", 1)})
    assert auth_router._client_key(req) == "9.9.9.9"  # lokálně bez proxy


def test_uspesne_prihlaseni_nevynuluje_citac_ip(client):
    register(client, email="obet@example.com")
    register(client, email="utocnik@example.com")
    for _ in range(7):
        _bad_login(client, email="obet@example.com")
    ok = client.post(LOGIN, json={"email": "utocnik@example.com", "password": "tajneheslo1"})
    assert ok.status_code == 200
    _bad_login(client, email="obet@example.com")  # 8. špatný pokus
    assert _bad_login(client, email="obet@example.com").status_code == 429


def test_limit_na_email_ze_vsech_ip(client):
    register(client)
    for i in range(8):
        _bad_login(client, ip=f"198.51.100.{i}")  # každý pokus z jiné skutečné IP
    r = client.post(LOGIN, json={"email": "ana@example.com", "password": "tajneheslo1"},
                    headers={"X-Forwarded-For": "198.51.100.200"})
    assert r.status_code == 429


def test_admin_email_nejde_zaregistrovat(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_emails", "Sef@Example.com")
    r = client.post("/api/auth/register",
                    json={"email": "sef@example.com", "password": "tajneheslo1", "display_name": "X"})
    assert r.status_code == 409 and "vyhrazený" in r.json()["detail"]


def test_neuspesne_registrace_se_pocitaji(client):
    register(client)
    for _ in range(4):  # 4× existující e-mail + původní registrace = 5 pokusů
        client.post("/api/auth/register",
                    json={"email": "ana@example.com", "password": "tajneheslo1", "display_name": "Ana"})
    r = client.post("/api/auth/register",
                    json={"email": "novy@example.com", "password": "tajneheslo1", "display_name": "N"})
    assert r.status_code == 429


def test_stary_token_po_zmene_hesla_neplati(client, db_session_factory):
    headers = register(client)
    me = client.get("/api/auth/me", headers=headers).json()
    with db_session_factory() as db:  # simulace resetu hesla o chvíli později
        db.merge(TokenReset(user_id=me["id"], valid_after=datetime.now(timezone.utc) + timedelta(seconds=2)))
        db.commit()
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_token_bez_vyprseni_se_odmitne(client):
    headers = register(client)
    uid = client.get("/api/auth/me", headers=headers).json()["id"]
    forever = jwt.encode({"sub": str(uid), "iat": datetime.now(timezone.utc)}, get_settings().secret_key,
                         algorithm=ALGORITHM)
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {forever}"}).status_code == 401


# --- Spolehlivost: neošetřené chyby a dvojí odeslání ----------------------------------------

def test_neosetrena_chyba_vrati_ceskou_hlasku_s_cors(client, monkeypatch):
    headers = register(client)

    def boom(*a, **kw):
        raise RuntimeError("simulovaná chyba databáze")

    monkeypatch.setattr(auth_router, "ai_calls_today", boom)
    r = client.get("/api/auth/plan", headers={**headers, "Origin": "http://localhost:4321"})
    assert r.status_code == 500
    assert "Na serveru se něco pokazilo" in r.json()["detail"]
    # bez CORS hlavičky by prohlížeč odpověď zahodil a ukázal „nepodařilo se spojit se serverem“
    assert r.headers["access-control-allow-origin"] == "http://localhost:4321"


# --- Zabezpečení API ------------------------------------------------------------------------

def test_api_posila_bezpecnostni_hlavicky(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"


def test_chyba_nastaveni_ai_v_produkci_neprozradi_server(monkeypatch):
    from app import ai

    monkeypatch.setattr(get_settings(), "environment", "production")
    err = ai._setup_error("AI není nastavená.", "Doplň GEMINI_API_KEY do backend/.env.")
    assert "GEMINI_API_KEY" not in err.message and ".env" not in err.message
    assert "správci" in err.message


# --- Výkon: indexy --------------------------------------------------------------------------

def test_indexy_se_zalozi_i_v_existujici_databazi():
    from sqlalchemy import create_engine, inspect

    from app.database import INDEXES, Base, ensure_indexes

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)  # „existující“ databáze bez nových indexů
    ensure_indexes(engine)
    ensure_indexes(engine)  # druhé spuštění (restart serveru) nesmí spadnout
    names = {i["name"] for t in inspect(engine).get_table_names() for i in inspect(engine).get_indexes(t)}
    assert set(INDEXES) <= names
