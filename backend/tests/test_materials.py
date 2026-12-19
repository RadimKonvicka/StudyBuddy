"""Testy nahrávání podkladů: čtení textu ze souborů a vytvoření tématu z podkladů.

Soubory (DOCX, PPTX, PDF) se vytváří přímo v testu v paměti. Skutečné AI se nevolá –
používáme falešné AI z test_learning.py.
"""
import io

import pytest
from docx import Document
from pptx import Presentation
from pptx.util import Inches

from app import ai, documents
from app.config import get_settings
from app.documents import DocumentError, extract_text, fit_materials
from tests.conftest import register
from tests.test_learning import fake_ai  # noqa: F401  (fixture)

NOTES = (
    "Fotosyntéza probíhá v chloroplastech. Chlorofyl pohlcuje světlo. "
    "Ve světelné fázi vzniká ATP a NADPH, uvolňuje se kyslík. "
    "V Calvinově cyklu se z oxidu uhličitého tvoří glukóza. "
) * 3


def make_docx() -> bytes:
    doc = Document()
    doc.add_heading("Fotosyntéza", 1)
    doc.add_paragraph(NOTES)
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Chlorofyl"
    table.rows[0].cells[1].text = "zelené barvivo"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pptx() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Světelná fáze"
    slide.placeholders[1].text = "Vzniká ATP a NADPH"
    slide.notes_slide.notes_text_frame.text = "Kyslík pochází z vody."
    blank = prs.slides.add_slide(prs.slide_layouts[6])
    box = blank.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    box.text_frame.text = "Calvinův cyklus"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def make_pdf(text: str) -> bytes:
    """Nejjednodušší PDF s jednou stránkou a textem (jen ASCII, standardní písmo Helvetica)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, xref))
    return out.getvalue()


# --- Čtení souborů (documents.py) -----------------------------------------------------------

def test_txt_utf8_a_cp1250():
    assert extract_text("a.txt", "Žluťoučký kůň".encode()) == "Žluťoučký kůň"
    assert extract_text("a.txt", "Žluťoučký kůň".encode("cp1250")) == "Žluťoučký kůň"


def test_docx_vcetne_tabulky():
    text = extract_text("zapisky.docx", make_docx())
    assert "chloroplastech" in text
    assert "Chlorofyl | zelené barvivo" in text


def test_pptx_snimky_a_poznamky():
    text = extract_text("prezentace.pptx", make_pptx())
    assert "[Snímek 1]" in text and "Vzniká ATP a NADPH" in text
    assert "Poznámky: Kyslík pochází z vody." in text
    assert "[Snímek 2]\nCalvinův cyklus" in text


def test_pdf():
    text = extract_text("ucebnice.pdf", make_pdf("Photosynthesis happens in chloroplasts"))
    assert "[Strana 1]" in text and "chloroplasts" in text


@pytest.mark.parametrize(
    "name, data, message",
    [
        ("obrazek.png", b"\x89PNG", "podporované jsou jen"),
        ("stary.doc", b"x", "starém formátu"),
        ("prazdny.txt", b"", "prázdný soubor"),
        ("mezery.txt", b"   \n\n ", "není žádný text"),
        ("rozbity.docx", b"tohle neni docx", "nepodařilo přečíst"),
        ("rozbity.pdf", b"%PDF-1.4 nesmysl", "rozbity.pdf"),
    ],
)
def test_chybne_soubory(name, data, message):
    with pytest.raises(DocumentError) as exc:
        extract_text(name, data)
    assert message in exc.value.message


def test_zkraceni_dlouhych_podkladu():
    short, long = ("kratky.txt", "a" * 100), ("dlouhy.txt", "b\n" * 1000)
    out, truncated = fit_materials([short, long], 500)
    assert truncated
    assert out[0] == short  # krátký soubor zůstane celý
    assert out[1][1].endswith(documents.TRUNCATED_MARK)
    assert sum(len(t) for _, t in out) <= 500 + len(documents.TRUNCATED_MARK) + 1
    assert fit_materials([short], 500) == ([short], False)


# --- API: téma z podkladů -------------------------------------------------------------------

def upload(client, headers, files, title="", level="", skip_entry=False):
    return client.post(
        "/api/subjects/upload",
        data={"title": title, "level": level, "skip_entry": "true" if skip_entry else "false"},
        files=[("files", f) for f in files],
        headers=headers,
    )


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def test_tema_z_podkladu_pouzije_text_podkladu(client, auth_headers, fake_ai):
    r = upload(
        client,
        auth_headers,
        [("zapisky_bio.docx", make_docx(), DOCX), ("doplnek.txt", "Kyslík pochází z vody.".encode(), "text/plain")],
    )
    assert r.status_code == 201, r.text
    subject = r.json()
    assert subject["title"] == "zapisky bio"  # bez názvu se použije název souboru
    assert subject["from_materials"]
    assert [m["filename"] for m in subject["materials"]] == ["zapisky_bio.docx", "doplnek.txt"]

    # AI dostala text obou souborů
    material = fake_ai["plan_material"]
    assert "=== Soubor: zapisky_bio.docx ===" in material and "chloroplastech" in material
    assert "Kyslík pochází z vody." in material

    # výklad i procvičovací test se dělají ze stejných podkladů
    subtopic_id = subject["subtopics"][0]["id"]
    lesson = client.post(f"/api/subtopics/{subtopic_id}/lesson", headers=auth_headers).json()
    assert lesson["from_materials"]
    assert "chloroplastech" in fake_ai["lesson"]["material"]
    r = client.post(f"/api/subtopics/{subtopic_id}/quiz", headers=auth_headers)
    assert r.status_code == 201
    assert "chloroplastech" in fake_ai["quiz"]["material"]


def test_tema_bez_podkladu_je_beze_zmeny(client, auth_headers, fake_ai):
    r = client.post("/api/subjects", json={"title": "Fotosyntéza"}, headers=auth_headers)
    assert r.status_code == 201
    assert r.json()["materials"] == [] and not r.json()["from_materials"]
    assert fake_ai["plan_material"] == ""


def test_nahrani_vlastni_nazev(client, auth_headers, fake_ai):
    r = upload(client, auth_headers, [("a.txt", NOTES.encode(), "text/plain")], title="Biologie – test", level="3. ročník")
    assert r.json()["title"] == "Biologie – test"
    assert fake_ai["plan"] == ("Biologie – test", "3. ročník")
    assert fake_ai["plan_entry_quiz"] is True and r.json()["entry_quiz_id"]


def test_nahrani_bez_vstupniho_testu(client, auth_headers, fake_ai):
    r = upload(client, auth_headers, [("a.txt", NOTES.encode(), "text/plain")], skip_entry=True)
    assert r.status_code == 201, r.text
    assert fake_ai["plan_entry_quiz"] is False
    assert r.json()["entry_skipped"] and r.json()["entry_quiz_id"] is None


def test_nahrani_chyby(client, auth_headers, fake_ai, monkeypatch):
    r = upload(client, auth_headers, [("animace.gif", b"xx", "image/gif")])
    assert r.status_code == 422 and "podporované" in r.json()["detail"]

    r = upload(client, auth_headers, [("malo.txt", "Jen pár slov.".encode(), "text/plain")])
    assert r.status_code == 422 and "málo textu" in r.json()["detail"]

    r = upload(client, auth_headers, [(f"{i}.txt", NOTES.encode(), "text/plain") for i in range(6)])
    assert r.status_code == 422 and "1 až 3" in r.json()["detail"]

    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    r = upload(client, auth_headers, [("velky.txt", NOTES.encode(), "text/plain")])
    assert r.status_code == 413

    assert "plan" not in fake_ai  # při chybě se AI vůbec nevolala


def test_nahrani_vyzaduje_prihlaseni(client):
    r = upload(client, {}, [("a.txt", NOTES.encode(), "text/plain")])
    assert r.status_code == 401


def test_citat_z_podkladu_se_pripoji_k_vysvetleni():
    from app import ai

    q = ai.AIQuestion(
        subtopic=0, question="Kde probíhá fotosyntéza?", options=["v chloroplastech", "b", "c", "d"],
        correct=0, explanation="Je to v podkladech.", source="„Fotosyntéza probíhá v chloroplastech.“",
    )
    clean = ai._clean_questions([q], 1)[0]
    assert clean.explanation == "Je to v podkladech. V podkladech: „Fotosyntéza probíhá v chloroplastech.“"


# --- Fotky podkladů a neomezený přístup -----------------------------------------------------

PHOTO_TEXT = "Zápisky ze sešitu: " + NOTES


@pytest.fixture
def fake_photos(monkeypatch):
    """Falešné čtení fotek: každá fotka „obsahuje“ PHOTO_TEXT, fotka s „prazdna“ v názvu nic."""
    batches = []

    def read_photos(photos):
        batches.append([name for name, _, _ in photos])
        return ["" if "prazdna" in name else f"{PHOTO_TEXT} ({name})" for name, _, _ in photos]

    monkeypatch.setattr(ai, "read_photos", read_photos)
    return batches


def test_tema_z_fotek(client, auth_headers, fake_ai, fake_photos, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_files", 5)
    r = upload(
        client,
        auth_headers,
        [
            ("IMG_1.jpg", b"jpeg-data", "image/jpeg"),
            ("a.txt", NOTES.encode(), "text/plain"),
            ("IMG_2.HEIC", b"heic-data", "image/heic"),
            ("prazdna.png", b"png-data", "image/png"),
        ],
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["title"] == "Moje podklady z fotek"  # bez zadaného tématu a první je fotka
    # fotky se přečetly jedním voláním, fotka bez textu se vynechala, pořadí souborů zůstalo
    assert fake_photos == [["IMG_1.jpg", "IMG_2.HEIC", "prazdna.png"]]
    assert [m["filename"] for m in body["materials"]] == ["IMG_1.jpg", "a.txt", "IMG_2.HEIC"]
    assert "Zápisky ze sešitu" in fake_ai["plan_material"]
    assert "=== Soubor: IMG_2.HEIC ===" in fake_ai["plan_material"]


def test_fotka_bez_textu(client, auth_headers, fake_ai, fake_photos):
    r = upload(client, auth_headers, [("prazdna.jpg", b"x", "image/jpeg")])
    assert r.status_code == 422 and "málo textu" in r.json()["detail"]
    r = upload(client, auth_headers, [("nic.jpg", b"", "image/jpeg")])
    assert r.status_code == 422 and "prázdný" in r.json()["detail"]
    assert "plan" not in fake_ai


@pytest.fixture
def admin(client, monkeypatch):
    headers = register(client, email="boss@example.com", name="Boss")
    monkeypatch.setattr(get_settings(), "admin_emails", "boss@example.com")
    return headers


def test_neomezeny_pristup_bez_limitu_nahravani(client, admin, auth_headers, fake_ai, fake_photos, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    files = [(f"{i}.txt", NOTES.encode(), "text/plain") for i in range(6)]
    files += [(f"foto{i}.jpg", b"jpeg", "image/jpeg") for i in range(10)]

    # admin (Premium): víc než 3 soubory i nad limit velikosti
    r = upload(client, admin, files)
    assert r.status_code == 201, r.text
    assert len(r.json()["materials"]) == 16
    assert [len(b) for b in fake_photos] == [8, 2]  # fotky se posílají AI po dávkách

    # běžný uživatel limity má
    r = upload(client, auth_headers, files[:1])
    assert r.status_code == 413
    monkeypatch.setattr(get_settings(), "max_upload_mb", 10)
    r = upload(client, auth_headers, files)
    assert r.status_code == 422 and "1 až 3" in r.json()["detail"]

    # uživatel, kterému admin dal neomezený přístup, limity nemá
    me = client.get("/api/auth/me", headers=auth_headers).json()
    assert client.put(f"/api/admin/users/{me['id']}/unlimited", json={"unlimited": True}, headers=admin).status_code == 200
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    r = upload(client, auth_headers, files)
    assert r.status_code == 201, r.text


# --- API: přidání podkladů k existujícímu tématu --------------------------------------------

def add(client, headers, subject_id, files):
    return client.post(
        f"/api/subjects/{subject_id}/materials", files=[("files", f) for f in files], headers=headers
    )


MORE = ("Dýchání probíhá v mitochondriích. Glukóza se štěpí na oxid uhličitý a vodu. " * 3).encode()


def test_pridani_podkladu_doplni_podtemata_na_konec(client, auth_headers, fake_ai):
    subject = upload(client, auth_headers, [("bio.docx", make_docx(), DOCX)]).json()
    first = subject["subtopics"][0]["id"]
    client.post(f"/api/subtopics/{first}/lesson", headers=auth_headers)

    r = add(client, auth_headers, subject["id"], [("dychani.txt", MORE, "text/plain")])
    assert r.status_code == 200, r.text
    out = r.json()
    assert [m["filename"] for m in out["materials"]] == ["bio.docx", "dychani.txt"]
    assert [s["name"] for s in out["subtopics"]] == ["Podtéma 0", "Podtéma 1", "Podtéma 2", "Nové podtéma"]
    # AI dostala stávající podtémata a jen NOVÉ podklady
    assert fake_ai["extend"]["existing"] == ["Podtéma 0", "Podtéma 1", "Podtéma 2"]
    assert "mitochondriích" in fake_ai["extend"]["material"]
    assert "Chlorofyl" not in fake_ai["extend"]["material"]
    # staré věci zůstaly: výklad i kartičky
    lesson = client.get(f"/api/subtopics/{first}", headers=auth_headers).json()
    assert lesson["content"] and len(lesson["flashcards"]) == 3
    # další výklad už pracuje se všemi podklady
    client.post(f"/api/subtopics/{out['subtopics'][-1]['id']}/lesson", headers=auth_headers)
    assert "Chlorofyl" in fake_ai["lesson"]["material"] and "mitochondriích" in fake_ai["lesson"]["material"]


def test_podklady_k_tematu_z_nazvu(client, auth_headers, fake_ai):
    subject = client.post("/api/subjects", json={"title": "Biologie", "level": ""}, headers=auth_headers).json()
    assert not subject["from_materials"]
    out = add(client, auth_headers, subject["id"], [("dychani.txt", MORE, "text/plain")]).json()
    assert out["from_materials"] and len(out["subtopics"]) == 4


def test_ai_nic_nepridala_podklady_se_ulozi(client, auth_headers, fake_ai, monkeypatch):
    monkeypatch.setattr(ai, "extend_plan", lambda *a: ai.AIPlan(subtopics=[]))
    subject = upload(client, auth_headers, [("bio.docx", make_docx(), DOCX)]).json()
    out = add(client, auth_headers, subject["id"], [("dychani.txt", MORE, "text/plain")]).json()
    assert len(out["materials"]) == 2 and len(out["subtopics"]) == 3


def test_cizi_tema_404_a_nezapocita_se(client, auth_headers, fake_ai):
    from app import database
    from app.models import AiCall

    subject = upload(client, auth_headers, [("bio.docx", make_docx(), DOCX)]).json()
    other = register(client, email="bob@example.com", name="Bob")
    assert add(client, other, subject["id"], [("a.txt", MORE, "text/plain")]).status_code == 404
    with database.SessionLocal() as db:
        assert db.query(AiCall).count() == 1  # jen vytvoření tématu


def test_plne_tema_422(client, auth_headers, fake_ai, monkeypatch):
    subject = upload(client, auth_headers, [("bio.docx", make_docx(), DOCX)]).json()
    used = sum(m["chars"] for m in subject["materials"])
    monkeypatch.setattr(get_settings(), "max_text_chars", used + 10)
    r = add(client, auth_headers, subject["id"], [("a.txt", MORE, "text/plain")])
    assert r.status_code == 422 and "maximum podkladů" in r.json()["detail"]


def test_malo_textu_422(client, auth_headers, fake_ai):
    subject = upload(client, auth_headers, [("bio.docx", make_docx(), DOCX)]).json()
    r = add(client, auth_headers, subject["id"], [("a.txt", b"kratke", "text/plain")])
    assert r.status_code == 422


# --- Naskenované PDF (jen obrázky stránek) --------------------------------------------------

def test_naskenovane_pdf_se_pozna():
    from app.documents import ScannedPdf

    for text in ("", "12"):  # sken bez textu, nebo jen s číslem stránky
        with pytest.raises(ScannedPdf):
            extract_text("sken.pdf", make_pdf(text))
    # běžné PDF s krátkým textem (např. snímek s nadpisem) sken není
    assert "Calvin cycle" in extract_text("slajd.pdf", make_pdf("Calvin cycle in stroma"))


def test_naskenovane_pdf_precte_ai(client, auth_headers, fake_ai, monkeypatch):
    sent = []

    def read_photos(items):
        sent.extend((name, mime) for name, _, mime in items)
        return [f"[Strana 1]\n{NOTES}" for _ in items]

    monkeypatch.setattr(ai, "read_photos", read_photos)
    r = upload(client, auth_headers, [("sken.pdf", make_pdf(""), "application/pdf"), ("a.txt", NOTES.encode(), "text/plain")])
    assert r.status_code == 201, r.text
    assert sent == [("sken.pdf", "application/pdf")]
    assert r.json()["title"] == "sken"  # sken se jmenuje podle souboru, ne „Moje podklady z fotek“
    assert "=== Soubor: sken.pdf ===\n[Strana 1]" in fake_ai["plan_material"]


# --- Ochrana serveru a kvóty AI -------------------------------------------------------------

def test_zip_bomba_se_odmitne():
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "a" * 20_000_000)  # 20 MB nul se zabalí na pár kB
    with pytest.raises(DocumentError, match="podezřele velký"):
        extract_text("bomba.docx", buf.getvalue())


def test_premium_ma_tvrdy_strop_velikosti(client, admin, fake_ai, monkeypatch):
    monkeypatch.setattr(get_settings(), "hard_max_upload_mb", 1)
    r = upload(client, admin, [("velky.txt", b"a" * (1024 * 1024 + 10), "text/plain")])
    assert r.status_code == 413


def test_obri_pozadavek_odmitnut_podle_content_length(client, auth_headers, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_request_mb", 1)
    r = upload(client, auth_headers, [("a.txt", b"a" * (2 * 1024 * 1024), "text/plain")])
    assert r.status_code == 413 and "moc velký" in r.json()["detail"]


def test_fotky_se_pocitaji_do_limitu_ai(client, auth_headers, fake_ai, monkeypatch, db_session_factory):
    from app.models import AiCall

    monkeypatch.setattr(ai, "read_photos", lambda batch: [NOTES for _ in batch])
    r = upload(client, auth_headers, [("a.jpg", b"jpeg", "image/jpeg")])
    assert r.status_code == 201, r.text
    with db_session_factory() as db:
        assert db.query(AiCall).count() == 2  # založení tématu + jedna dávka fotek
