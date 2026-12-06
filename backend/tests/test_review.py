"""Testy opakování kartiček s výběrem témat (filtr `subject_id`)."""
from tests.conftest import register
from tests.test_learning import _create, fake_ai  # noqa: F401  (fixture)


def _with_cards(client, headers, title):
    """Téma s výkladem k prvnímu podtématu → 3 kartičky na dnes."""
    subject = _create(client, headers, title)
    client.post(f"/api/subtopics/{subject['subtopics'][0]['id']}/lesson", headers=headers)
    return subject


def test_bez_vyberu_vsechna_temata(client, auth_headers, fake_ai):
    bio = _with_cards(client, auth_headers, "Biologie")
    _with_cards(client, auth_headers, "Chemie")
    empty = _create(client, auth_headers, "Fyzika")  # bez kartiček

    res = client.get("/api/review", headers=auth_headers).json()
    assert res["due_total"] == 6
    counts = {s["title"]: s["due"] for s in res["subjects"]}
    assert counts == {"Biologie": 3, "Chemie": 3, "Fyzika": 0}
    assert {s["id"] for s in res["subjects"]} >= {bio["id"], empty["id"]}


def test_filtr_jednoho_tematu(client, auth_headers, fake_ai):
    bio = _with_cards(client, auth_headers, "Biologie")
    _with_cards(client, auth_headers, "Chemie")

    res = client.get(f"/api/review?subject_id={bio['id']}", headers=auth_headers).json()
    assert res["due_total"] == 3
    assert {c["subject_title"] for c in res["cards"]} == {"Biologie"}
    assert len(res["subjects"]) == 2  # počty pro výběr jsou vždy za všechna témata


def test_filtr_vice_temat(client, auth_headers, fake_ai):
    bio = _with_cards(client, auth_headers, "Biologie")
    che = _with_cards(client, auth_headers, "Chemie")
    _with_cards(client, auth_headers, "Dějepis")

    res = client.get(f"/api/review?subject_id={bio['id']}&subject_id={che['id']}", headers=auth_headers).json()
    assert res["due_total"] == 6
    assert {c["subject_title"] for c in res["cards"]} == {"Biologie", "Chemie"}


def test_cizi_tema_ve_filtru_nic_nevrati(client, auth_headers, fake_ai):
    bio = _with_cards(client, auth_headers, "Biologie")
    other = register(client, email="bob@example.com", name="Bob")

    res = client.get(f"/api/review?subject_id={bio['id']}", headers=other).json()
    assert res["due_total"] == 0 and res["cards"] == [] and res["subjects"] == []
