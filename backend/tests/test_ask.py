"""Testy „Zeptej se AI“ u výkladu: uložení otázek, navazování, podklady, limity a cizí podtéma."""
import pytest

from app import ai
from app.config import get_settings
from tests.conftest import register
from tests.test_learning import _create, fake_ai  # noqa: F401  (fixture)


@pytest.fixture
def fake_answer(monkeypatch):
    """Falešná odpověď AI – zapamatuje si, co AI dostala."""
    calls = []

    def answer(title, subtopic, description, level, lesson, history, question, material=""):
        calls.append(dict(subtopic=subtopic, level=level, lesson=lesson, history=history, question=question, material=material))
        return f"Odpověď na: {question}"

    monkeypatch.setattr(ai, "answer_question", answer)
    return calls


def _ask(client, headers, subtopic_id, question):
    return client.post(f"/api/subtopics/{subtopic_id}/ask", json={"question": question}, headers=headers)


def test_otazka_k_vykladu_se_ulozi(client, auth_headers, fake_ai, fake_answer):
    sub = _create(client, auth_headers)["subtopics"][0]["id"]
    client.post(f"/api/subtopics/{sub}/lesson", headers=auth_headers)

    r = _ask(client, auth_headers, sub, "  Co je to chlorofyl?  ")
    assert r.status_code == 201, r.text
    assert r.json()["question"] == "Co je to chlorofyl?"
    assert r.json()["answer"] == "Odpověď na: Co je to chlorofyl?"
    assert fake_answer[0]["lesson"].startswith("## Výklad")  # AI dostala výklad
    assert fake_answer[0]["level"] is None  # vstupní test ještě nevyplněn → úroveň neznáme

    lesson = client.get(f"/api/subtopics/{sub}", headers=auth_headers).json()
    assert [q["question"] for q in lesson["asked"]] == ["Co je to chlorofyl?"]


def test_navazujici_otazka_dostane_historii(client, auth_headers, fake_ai, fake_answer, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_limit_per_minute", 10)  # 6 volání AI za minutu
    sub = _create(client, auth_headers)["subtopics"][0]["id"]
    for i in range(5):
        assert _ask(client, auth_headers, sub, f"Otázka {i}").status_code == 201
    # AI dostane jen poslední 3 předchozí otázky
    assert [q for q, _ in fake_answer[-1]["history"]] == ["Otázka 1", "Otázka 2", "Otázka 3"]
    assert fake_answer[0]["lesson"] == ""  # výklad zatím nebyl


def test_tema_z_podkladu_posle_podklady(client, auth_headers, fake_ai, fake_answer):
    from tests.test_materials import NOTES, upload

    subject = upload(client, auth_headers, [("a.txt", NOTES.encode(), "text/plain")]).json()
    _ask(client, auth_headers, subject["subtopics"][0]["id"], "Kde probíhá fotosyntéza?")
    assert "chloroplastech" in fake_answer[0]["material"]


def test_spatne_otazky_a_cizi_podtema(client, auth_headers, fake_ai, fake_answer):
    sub = _create(client, auth_headers)["subtopics"][0]["id"]
    r = _ask(client, auth_headers, sub, "  ?  ")
    assert r.status_code == 422 and "Otázka" in r.json()["detail"]
    assert _ask(client, auth_headers, sub, "x" * 501).status_code == 422

    ben = register(client, "ben@example.com", name="Ben")
    assert _ask(client, ben, sub, "Můžu se zeptat?").status_code == 404
    assert fake_answer == []  # AI se vůbec nevolala
    assert _ask(client, {}, sub, "Bez přihlášení?").status_code == 401


def test_otazky_se_pocitaji_do_limitu(client, auth_headers, fake_ai, fake_answer, monkeypatch):
    sub = _create(client, auth_headers)["subtopics"][0]["id"]  # 1. volání AI
    monkeypatch.setattr(get_settings(), "ai_limit_per_minute", 2)
    assert _ask(client, auth_headers, sub, "První otázka").status_code == 201  # 2. volání
    r = _ask(client, auth_headers, sub, "Druhá otázka")
    assert r.status_code == 429


def test_smazani_tematu_smaze_otazky(client, auth_headers, fake_ai, fake_answer):
    subject = _create(client, auth_headers)
    _ask(client, auth_headers, subject["subtopics"][0]["id"], "Otázka")
    assert client.delete(f"/api/subjects/{subject['id']}", headers=auth_headers).status_code == 204
