"""Tarify Základ / Premium a chování při vyčerpané kvótě Googlu (chyba 429)."""
from google.genai import errors as genai_errors

from app import ai
from app.config import get_settings
from tests.conftest import register
from tests.test_ai import FALLBACK, PRIMARY, VALID_QUIZ, ask, fake_gemini, lesson, ok_response, searched  # noqa: F401
from tests.test_ai import VALID_LESSON
from tests.test_ask import _ask, fake_answer  # noqa: F401  (fixture)
from tests.test_learning import _create, fake_ai  # noqa: F401  (fixture)


def daily_quota_error() -> genai_errors.APIError:
    """Tak vypadá 429 od Googlu, když projekt vyčerpal denní bezplatnou kvótu modelu."""
    return genai_errors.ClientError(429, {"error": {
        "code": 429,
        "message": "You exceeded your current quota, please check your plan and billing details.",
        "status": "RESOURCE_EXHAUSTED",
        "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}],
    }})


# --- Kvóta Googlu ---------------------------------------------------------------------------

def test_denni_kvota_hned_prepne_na_zalozni_model(fake_gemini):
    client = fake_gemini(daily_quota_error(), ok_response(VALID_QUIZ))
    assert len(ask()) == 5
    assert [m for m, _ in client.calls] == [PRIMARY, FALLBACK]  # žádné zbytečné opakování
    assert client.waits == []


def test_vic_zaloznich_modelu(fake_gemini, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_fallback_model", f"{FALLBACK}, treti-model")
    client = fake_gemini(daily_quota_error(), daily_quota_error(), ok_response(VALID_QUIZ))
    assert len(ask()) == 5
    assert [m for m, _ in client.calls] == [PRIMARY, FALLBACK, "treti-model"]


def test_denni_kvota_u_vsech_modelu_rekne_proc(fake_gemini):
    fake_gemini(daily_quota_error(), daily_quota_error())
    try:
        ask()
    except ai.AIError as err:
        assert "Denní kvóta AI pro celou aplikaci" in err.message
    else:
        raise AssertionError("mělo selhat")


def test_dosla_kvota_vyhledavani_vyklad_bez_nej(fake_gemini):
    client = fake_gemini(genai_errors.ClientError(429, {"error": {"code": 429, "message": "quota"}}),
                         ok_response(VALID_LESSON))
    result = lesson()
    assert [m for m, _ in client.calls] == [PRIMARY, PRIMARY]
    assert searched(client.calls[0][1]) and not searched(client.calls[1][1])
    assert client.waits == [] and result.content.startswith("## Výklad")


# --- Tarify -----------------------------------------------------------------------------------

def _premium(client, monkeypatch, headers):
    """Admin dá uživateli Premium (neomezený přístup)."""
    monkeypatch.setattr(get_settings(), "admin_emails", "boss@example.com")
    admin = register(client, email="boss@example.com", name="Boss")
    me = client.get("/api/auth/me", headers=headers).json()
    r = client.put(f"/api/admin/users/{me['id']}/unlimited", json={"unlimited": True}, headers=admin)
    assert r.status_code == 200


def test_prehled_tarifu(client, auth_headers, fake_ai, monkeypatch):
    _create(client, auth_headers)  # 1 volání AI
    plan = client.get("/api/auth/plan", headers=auth_headers).json()
    assert plan == {
        "premium": False, "ai_used_today": 1, "ai_limit_per_day": 30, "asked_today": 0,
        "ask_limit_per_day": 10, "quiz_questions": 5, "max_files": 3, "max_upload_mb": 5,
    }
    _premium(client, monkeypatch, auth_headers)
    plan = client.get("/api/auth/plan", headers=auth_headers).json()
    assert plan["premium"] and plan["quiz_questions"] == 10
    assert plan["ai_limit_per_day"] is plan["max_files"] is plan["ask_limit_per_day"] is None


def test_premium_ma_delsi_procvicovani(client, auth_headers, fake_ai, monkeypatch):
    sub = _create(client, auth_headers)["subtopics"][0]["id"]
    assert client.post(f"/api/subtopics/{sub}/quiz", headers=auth_headers).status_code == 201
    assert fake_ai["quiz"]["count"] == 5
    _premium(client, monkeypatch, auth_headers)
    assert client.post(f"/api/subtopics/{sub}/quiz", headers=auth_headers).status_code == 201
    assert fake_ai["quiz"]["count"] == 10


def test_zakladni_tarif_ma_limit_otazek_ai(client, auth_headers, fake_ai, fake_answer, monkeypatch):
    monkeypatch.setattr(get_settings(), "ask_limit_per_day", 2)
    sub = _create(client, auth_headers)["subtopics"][0]["id"]
    assert _ask(client, auth_headers, sub, "První otázka?").status_code == 201
    assert _ask(client, auth_headers, sub, "Druhá otázka?").status_code == 201
    r = _ask(client, auth_headers, sub, "Třetí otázka?")
    assert r.status_code == 429 and "Premium" in r.json()["detail"]
    assert len(fake_answer) == 2  # AI se potřetí vůbec nevolala

    _premium(client, monkeypatch, auth_headers)
    assert _ask(client, auth_headers, sub, "Třetí otázka?").status_code == 201
