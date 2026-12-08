"""Testy grafu pokroku: statistiky po dnech (/api/stats) a zvládnutí tématu v čase (history)."""
from datetime import date, timedelta

from app import database
from app.models import DailyStat
from tests.test_learning import _answers, _create, fake_ai  # noqa: F401  (fixture)


def _submit(client, headers, quiz_id, good):
    quiz = client.get(f"/api/quizzes/{quiz_id}", headers=headers).json()
    r = client.post(f"/api/quizzes/{quiz_id}/submit", json={"answers": _answers(quiz, good)}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _today(client, headers):
    stats = client.get("/api/stats", headers=headers).json()
    return stats, stats["days"][-1]


def test_test_zapise_den_a_bod_grafu(client, auth_headers, fake_ai):
    subject = _create(client, auth_headers)
    assert subject["history"] == []
    _submit(client, auth_headers, subject["entry_quiz_id"], {"Podtéma 0"})  # 2 ze 6 správně

    stats, today = _today(client, auth_headers)
    assert len(stats["days"]) == 30 and today["day"] == date.today().isoformat()
    assert today == {"day": date.today().isoformat(), "xp": 20, "quizzes": 1, "cards": 0}
    assert stats["xp"] == 20 and stats["active_days"] == 1 and stats["quizzes"] == 1

    history = client.get(f"/api/subjects/{subject['id']}", headers=auth_headers).json()["history"]
    assert [h["mastery"] for h in history] == [33]  # průměr 100, 0, 0


def test_procvicovani_prida_dalsi_bod(client, auth_headers, fake_ai):
    subject = _create(client, auth_headers)
    _submit(client, auth_headers, subject["entry_quiz_id"], set())  # vše špatně → 0 %
    sub = subject["subtopics"][0]["id"]
    quiz_id = client.post(f"/api/subtopics/{sub}/quiz", headers=auth_headers).json()["quiz_id"]
    _submit(client, auth_headers, quiz_id, {"Podtéma 0"})  # podtéma 0: 0.4·0 + 0.6·100 = 60

    history = client.get(f"/api/subjects/{subject['id']}", headers=auth_headers).json()["history"]
    assert [h["mastery"] for h in history] == [0, 20]
    assert _today(client, auth_headers)[1]["quizzes"] == 2


def test_karticky_se_pocitaji(client, auth_headers, fake_ai):
    subject = _create(client, auth_headers)
    sub = subject["subtopics"][0]["id"]
    client.post(f"/api/subtopics/{sub}/lesson", headers=auth_headers)
    cards = client.get("/api/review", headers=auth_headers).json()["cards"]
    for card, known in zip(cards[:3], (True, True, False)):
        r = client.post(f"/api/flashcards/{card['id']}/review", json={"known": known}, headers=auth_headers)
        assert r.status_code == 200
    today = _today(client, auth_headers)[1]
    assert today["cards"] == 3 and today["xp"] == 2 + 2 + 1


def test_rozsah_dni_a_stare_zaznamy(client, auth_headers):
    me = client.get("/api/auth/me", headers=auth_headers).json()["id"]
    with database.SessionLocal() as db:
        db.add(DailyStat(user_id=me, day=date.today() - timedelta(days=3), xp=50, quizzes=1, cards=0))
        db.add(DailyStat(user_id=me, day=date.today() - timedelta(days=40), xp=999, quizzes=9, cards=9))
        db.commit()

    stats = client.get("/api/stats", headers=auth_headers).json()
    assert stats["xp"] == 50  # záznam starší než 30 dní se nepočítá
    assert stats["days"][-4]["xp"] == 50 and stats["days"][-1]["xp"] == 0  # prázdné dny jsou nuly

    week = client.get("/api/stats?days=7", headers=auth_headers).json()
    assert len(week["days"]) == 7
    assert client.get("/api/stats?days=3", headers=auth_headers).status_code == 422
    assert client.get("/api/stats").status_code == 401


def test_cizi_statistiky_nejsou_videt(client, auth_headers, fake_ai):
    from tests.conftest import register

    subject = _create(client, auth_headers)
    _submit(client, auth_headers, subject["entry_quiz_id"], set())
    stats = client.get("/api/stats", headers=auth_headers).json()
    assert stats["xp"] == 0 and stats["active_days"] == 1  # test bez bodů je pořád aktivní den
    ben = register(client, "ben@example.com", name="Ben")
    assert client.get("/api/stats", headers=ben).json()["xp"] == 0
