"""Testy úkolů pro třídu: učitel zadá téma, žák ho začne (kopie bez AI) a učitel vidí stav žáků."""
import pytest

from app import ai
from tests.test_groups import _group, _join, _uid, people  # noqa: F401  (fixture)
from tests.test_learning import _answers, _create, fake_ai  # noqa: F401  (fixture)


@pytest.fixture
def cls(client, people, fake_ai):  # noqa: F811
    """Třída s učitelkou a žáky Anou a Benem + téma učitelky, které jde zadat."""
    group = _group(client, people)
    for who in ("ana", "ben"):
        assert _join(client, people[who], group["join_code"]).status_code == 200
    subject = _create(client, people["teacher"], title="Fotosyntéza")
    return dict(group=group, subject=subject, **people)


def _assign(client, c, **extra):
    body = {"subject_id": c["subject"]["id"], "note": " Do pátku ", "due_date": "2026-12-18", **extra}
    return client.post(f"/api/groups/{c['group']['id']}/assignments", json=body, headers=c["teacher"])


def _start(client, c, assignment_id, who="ana"):
    return client.post(f"/api/groups/{c['group']['id']}/assignments/{assignment_id}/start", headers=c[who])


def _detail(client, c, who="teacher"):
    return client.get(f"/api/groups/{c['group']['id']}", headers=c[who]).json()


def test_ucitel_zada_ukol(client, cls):
    r = _assign(client, cls)
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["title"] == "Fotosyntéza" and a["note"] == "Do pátku" and a["due_date"] == "2026-12-18"
    assert a["teacher_name"] == "Paní učitelka" and a["subtopic_count"] == 3

    teacher_view = _detail(client, cls)["assignments"][0]
    assert [s["status"] for s in teacher_view["students"]] == ["new", "new"]
    assert teacher_view["done_count"] == 0 and teacher_view["started_count"] == 0

    student_view = _detail(client, cls, "ana")["assignments"][0]
    assert student_view["my_status"] == "new" and student_view["students"] == []

    # stejné téma podruhé nejde
    assert _assign(client, cls).status_code == 409


def test_zadat_jde_jen_vlastni_tema_a_jen_ucitel(client, cls):
    ana_subject = _create(client, cls["ana"], title="Anino téma")
    assert _assign(client, cls, subject_id=ana_subject["id"]).status_code == 404  # cizí téma
    url = f"/api/groups/{cls['group']['id']}/assignments"
    body = {"subject_id": ana_subject["id"]}
    assert client.post(url, json=body, headers=cls["ana"]).status_code == 403  # žák nezadává
    assert client.post(url, json=body, headers=cls["stranger"]).status_code == 404  # mimo třídu


def test_zak_zacne_ukol_kopie_bez_ai(client, cls, fake_ai, monkeypatch):
    a = _assign(client, cls).json()
    fake_ai.clear()
    # kopie nesmí volat AI – kdyby ji volala, test spadne
    monkeypatch.setattr(ai, "generate_plan", lambda *a, **k: pytest.fail("AI se nemá volat"))

    r = _start(client, cls, a["id"])
    assert r.status_code == 200, r.text
    started = r.json()
    assert started["entry_quiz_id"]

    # žák má vlastní téma se stejnými podtématy a nevyplněným vstupním testem
    mine = client.get(f"/api/subjects/{started['subject_id']}", headers=cls["ana"]).json()
    assert [s["name"] for s in mine["subtopics"]] == [s["name"] for s in cls["subject"]["subtopics"]]
    assert mine["entry_quiz_id"] == started["entry_quiz_id"] and not mine["entry_done"]
    quiz = client.get(f"/api/quizzes/{started['entry_quiz_id']}", headers=cls["ana"]).json()
    assert len(quiz["questions"]) == 6

    # druhé kliknutí nic nezdvojí
    assert _start(client, cls, a["id"]).json()["subject_id"] == started["subject_id"]
    assert len(client.get("/api/subjects", headers=cls["ana"]).json()) == 1
    # učitelce zůstalo jen její téma a její vstupní test je pořád nevyplněný
    teacher_subject = client.get(f"/api/subjects/{cls['subject']['id']}", headers=cls["teacher"]).json()
    assert not teacher_subject["entry_done"]


def test_stav_ukolu_pro_ucitele(client, cls):
    a = _assign(client, cls).json()
    started = _start(client, cls, a["id"]).json()
    quiz = client.get(f"/api/quizzes/{started['entry_quiz_id']}", headers=cls["ana"]).json()
    good = {s["name"] for s in cls["subject"]["subtopics"]}  # vše správně → vše zvládnuté
    r = client.post(
        f"/api/quizzes/{quiz['id']}/submit", json={"answers": _answers(quiz, good)}, headers=cls["ana"]
    )
    assert r.status_code == 200, r.text
    _start(client, cls, a["id"], who="ben")  # Ben jen začal

    view = _detail(client, cls)["assignments"][0]
    states = {s["display_name"]: s["status"] for s in view["students"]}
    assert states == {"Ana": "done", "Ben": "started"}
    assert view["students"][0]["display_name"] == "Ben"  # kdo je pozadu, je nahoře
    assert view["done_count"] == 1 and view["started_count"] == 2
    assert _detail(client, cls, "ana")["assignments"][0]["my_status"] == "done"


def test_prehled_ukolu_zaka(client, cls):
    a = _assign(client, cls).json()
    other = _create(client, cls["teacher"], title="Dýchání")
    _assign(client, cls, subject_id=other["id"], due_date=None)

    mine = client.get("/api/assignments", headers=cls["ana"]).json()
    assert [x["title"] for x in mine] == ["Fotosyntéza", "Dýchání"]  # s termínem dřív
    assert all(x["group_name"] == cls["group"]["name"] for x in mine)
    # učitel ve své třídě žádné úkoly ke splnění nemá
    assert client.get("/api/assignments", headers=cls["teacher"]).json() == []
    assert _start(client, cls, a["id"], who="teacher").status_code == 403


def test_zruseni_ukolu_a_smazani_kopie(client, cls):
    a = _assign(client, cls).json()
    started = _start(client, cls, a["id"]).json()

    # žák smaže svou kopii → úkol je zase nezačatý a jde začít znovu
    assert client.delete(f"/api/subjects/{started['subject_id']}", headers=cls["ana"]).status_code == 204
    assert _detail(client, cls, "ana")["assignments"][0]["my_status"] == "new"
    again = _start(client, cls, a["id"]).json()
    assert again["entry_quiz_id"]  # nová kopie s novým vstupním testem
    assert len(client.get("/api/subjects", headers=cls["ana"]).json()) == 1

    # učitelka úkol zruší → žákovi zůstane jeho téma
    url = f"/api/groups/{cls['group']['id']}/assignments/{a['id']}"
    assert client.delete(url, headers=cls["ana"]).status_code == 403
    assert client.delete(url, headers=cls["teacher"]).status_code == 204
    assert _detail(client, cls)["assignments"] == []
    assert client.get(f"/api/subjects/{again['subject_id']}", headers=cls["ana"]).status_code == 200


def test_smazani_tematu_ucitele_zrusi_ukol(client, cls):
    a = _assign(client, cls).json()
    started = _start(client, cls, a["id"]).json()
    assert client.delete(f"/api/subjects/{cls['subject']['id']}", headers=cls["teacher"]).status_code == 204
    assert _detail(client, cls)["assignments"] == []
    assert client.get(f"/api/subjects/{started['subject_id']}", headers=cls["ana"]).status_code == 200


def test_cizi_ukol_404(client, cls):
    a = _assign(client, cls).json()
    other = client.post("/api/groups", json={"name": "Jiná"}, headers=cls["stranger"]).json()
    # úkol z jiné třídy přes ID cizí třídy nejde začít
    r = client.post(f"/api/groups/{other['id']}/assignments/{a['id']}/start", headers=cls["stranger"])
    assert r.status_code in (403, 404)
    assert _start(client, cls, a["id"], who="stranger").status_code == 404
