"""Témata a podtémata: vytvoření tématu (AI plán + vstupní test), výklad a procvičovací testy.

Téma jde vytvořit dvěma způsoby: jen z názvu (AI použije své znalosti), nebo z nahraných podkladů
(zápisky, prezentace, fotky sešitu) – pak vše vychází 1:1 z textu podkladů.
"""
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .. import ai
from ..config import get_settings
from ..documents import (
    MIN_CHARS,
    TRUNCATED_MARK,
    DocumentError,
    extract_text,
    fit_materials,
    format_materials,
    photo_type,
    ScannedPdf,
)
from ..access import get_subject, get_subtopic, subtopic_out
from ..database import get_db
from ..deps import get_current_user
from ..limits import check_ai_limit, check_ask_limit, check_subject_limit, quiz_questions
from ..models import AiCall, Flashcard, Lesson, LessonQuestion, Material, Question, Quiz, Subject, Subtopic, User
from ..schemas import (
    FlashcardOut,
    LessonOut,
    AskedOut,
    AskIn,
    MasteryPointOut,
    MaterialOut,
    QuizBrief,
    QuizCreated,
    SubjectIn,
    SubjectListItem,
    SubjectOut,
)
from ..progress import mastery_level

router = APIRouter(tags=["Učení"])


PHOTOS_PER_CALL = 8  # kolik fotek nejvýš pošleme AI v jednom požadavku
PHOTO_BATCH_BYTES = 15 * 1024 * 1024  # Gemini přijme v jednom požadavku jen omezené množství dat


def _ai_call(db: Session, fn, *args, **kwargs):
    """Zavolá funkci z modulu ai a chybu AI převede na HTTP odpověď s českou hláškou.

    Před voláním AI ukončíme transakci (`db.commit()`): spojení s databází se vrátí do poolu
    a během čekání na AI (až 110 s) ho můžou používat ostatní požadavky. Jinak by třída žáků,
    kteří naráz kliknou „Vytvořit výklad“, vyčerpala všech 15 spojení a ostatním by web padal.
    Načtené objekty zůstanou použitelné (`expire_on_commit=False` v database.py).
    """
    db.commit()
    try:
        return fn(*args, **kwargs)
    except ai.AIError as err:
        raise HTTPException(err.status, err.message)


def _summary(subject: Subject) -> dict:
    tested = [s.mastery for s in subject.subtopics if s.mastery is not None]
    entry = next((q for q in subject.quizzes if q.kind == "entry"), None)
    return dict(
        id=subject.id,
        title=subject.title,
        level=subject.level,
        created_at=subject.created_at,
        mastery=round(sum(tested) / len(tested)) if tested else None,
        entry_quiz_id=entry.id if entry else None,
        entry_done=bool(entry and entry.completed_at),
        entry_skipped=entry is None,
        subtopic_count=len(subject.subtopics),
        from_materials=bool(subject.materials),
    )


def subject_out(subject: Subject) -> SubjectOut:
    return SubjectOut(
        **_summary(subject),
        subtopics=[subtopic_out(s) for s in subject.subtopics],
        quizzes=[
            QuizBrief(
                id=q.id,
                kind=q.kind,
                subtopic_name=q.subtopic.name if q.subtopic else None,
                completed=q.completed_at is not None,
                score=q.score,
                total=len(q.questions),
                created_at=q.created_at,
            )
            for q in reversed(subject.quizzes)  # nejnovější nahoře
        ],
        materials=[MaterialOut(id=m.id, filename=m.filename, chars=len(m.text)) for m in subject.materials],
        materials_truncated=any(m.text.endswith(TRUNCATED_MARK) for m in subject.materials),
        history=[MasteryPointOut(at=h.created_at, mastery=h.mastery) for h in subject.history],
    )


def _mistakes(db: Session, subtopic: Subtopic) -> list[str]:
    """Otázky z tohoto podtématu, na které uživatel odpověděl špatně – AI se na ně zaměří."""
    rows = db.scalars(
        select(Question).where(Question.subtopic_id == subtopic.id, Question.chosen.is_not(None))
    )
    return [f"{q.text} (správně: {q.options[q.correct]})" for q in rows if q.chosen != q.correct]


def _level(subtopic: Subtopic) -> str | None:
    """Úroveň studenta v podtématu pro AI.

    Když student vstupní test přeskočil (začíná od nuly) a podtéma ještě netestoval, bereme ho jako
    slabé – výklad i procvičování půjdou od úplných základů.
    """
    level = mastery_level(subtopic.mastery)
    if level is None and not any(q.kind == "entry" for q in subtopic.subject.quizzes):
        return "weak"
    return level


# --- Témata ---------------------------------------------------------------------------------

@router.get("/api/subjects", response_model=list[SubjectListItem])
def list_subjects(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # selectinload = podtémata, testy a podklady všech témat načte pár dotazy najednou, ne zvlášť
    # pro každé téma. U podkladů stačí ID (jen kvůli „má podklady?“) – ne celý text, který má
    # až 200 000 znaků na téma.
    subjects = db.scalars(
        select(Subject)
        .where(Subject.user_id == user.id)
        .order_by(Subject.id.desc())
        .options(
            selectinload(Subject.subtopics),
            selectinload(Subject.quizzes),
            selectinload(Subject.materials).load_only(Material.id, Material.subject_id),
        )
    )
    return [SubjectListItem(**_summary(s)) for s in subjects]


def _save_subject(db: Session, user: User, title: str, level: str, plan: ai.AIPlan, materials=()) -> Subject:
    """Uloží téma podle plánu od AI: podtémata, vstupní test (pokud ho plán má) a případně podklady."""
    subject = Subject(user_id=user.id, title=title, level=level)
    subject.materials = [Material(filename=name, text=text) for name, text in materials]
    subject.subtopics = [
        Subtopic(position=i, name=s.name, description=s.description) for i, s in enumerate(plan.subtopics)
    ]
    if not plan.questions:  # student začíná od nuly – vstupní test přeskočil
        db.add(subject)
        db.commit()
        return subject
    quiz = Quiz(kind="entry")
    quiz.questions = [
        Question(
            position=i,
            subtopic=subject.subtopics[q.subtopic],
            text=q.question,
            options=q.options,
            correct=q.correct,
            explanation=q.explanation,
        )
        for i, q in enumerate(plan.questions)
    ]
    subject.quizzes = [quiz]
    db.add(subject)
    db.commit()
    return subject


@router.post("/api/subjects", response_model=SubjectOut, status_code=201)
def create_subject(body: SubjectIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Uživatel zadá téma → AI ho rozdělí na podtémata a připraví vstupní test (pokud ho nepřeskočil)."""
    # nejdřív limit témat – když je plný, nespotřebuje se zbytečně volání AI
    check_subject_limit(db, user)
    check_ai_limit(db, user)
    plan = _ai_call(db, ai.generate_plan, body.title, body.level, entry_quiz=not body.skip_entry)
    return subject_out(_save_subject(db, user, body.title, body.level, plan))


def _photo_batches(photos: list[tuple[str, bytes, str]]):
    """Rozdělí fotky do dávek pro AI – jeden požadavek na Gemini nesmí být příliš velký."""
    batch, size = [], 0
    for photo in photos:
        if batch and (len(batch) >= PHOTOS_PER_CALL or size + len(photo[1]) > PHOTO_BATCH_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(photo)
        size += len(photo[1])
    if batch:
        yield batch


def _read_files(db: Session, files: list[UploadFile], user: User) -> list[tuple[str, str]]:
    """Přečte nahrané soubory → seznam (název, text). Společné pro nové téma i přidání podkladů.

    Text z dokumentů přečte Python, text z fotek a naskenovaných PDF přepíše AI (`ai.read_photos`). Tarif Základ má limit počtu
    (MAX_FILES) a velikosti (MAX_UPLOAD_MB) souborů, Premium ne.
    """
    settings = get_settings()
    unlimited = user.unlimited
    if not files or (not unlimited and len(files) > settings.max_files):
        raise HTTPException(
            422, f"Nahraj 1 až {settings.max_files} soubory (tarif Základ, Premium nemá omezení)."
        )
    if len(files) > settings.hard_max_files:  # tvrdý strop i pro Premium (paměť serveru)
        raise HTTPException(422, f"Najednou jde nahrát nejvýš {settings.hard_max_files} souborů.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    hard_bytes = settings.hard_max_upload_mb * 1024 * 1024
    materials: list[tuple[str, str | None]] = []  # u fotek je text zatím None, doplní ho AI
    photos = []
    for f in files:
        name = Path(f.filename or "soubor").name[:255]
        if unlimited:
            data = f.file.read(hard_bytes + 1)  # i Premium má strop – jinak by velký soubor shodil server
            if len(data) > hard_bytes:
                raise HTTPException(413, f"„{name}“ je větší než {settings.hard_max_upload_mb} MB.")
        else:
            data = f.file.read(max_bytes + 1)  # nečteme víc, než je limit
            if len(data) > max_bytes:
                raise HTTPException(
                    413, f"„{name}“ je větší než {settings.max_upload_mb} MB (tarif Základ, Premium nemá omezení)."
                )
        mime = photo_type(name)
        if mime:
            if not data:
                raise HTTPException(422, f"„{name}“ je prázdný soubor.")
            photos.append((name, data, mime))
            materials.append((name, None))
            continue
        try:
            materials.append((name, extract_text(name, data)))
        except ScannedPdf:
            # naskenované PDF (jen obrázky stránek) – Gemini umí PDF číst přímo, přepíše ho jako fotky
            photos.append((name, data, "application/pdf"))
            materials.append((name, None))
        except DocumentError as err:
            raise HTTPException(422, err.message)

    if photos:
        texts = []
        for batch in _photo_batches(photos):
            # každá dávka fotek je samostatné volání Gemini → zapíšeme ji do statistik i denního limitu
            db.add(AiCall(user_id=user.id))
            texts += _ai_call(db, ai.read_photos, batch)
        texts = iter(texts)
        materials = [(name, text if text is not None else next(texts)) for name, text in materials]
        materials = [(name, text) for name, text in materials if text]  # fotky bez textu vynecháme

    if sum(len(t) for _, t in materials) < MIN_CHARS:
        raise HTTPException(422, "V podkladech je moc málo textu. Nahraj obsáhlejší zápisky.")
    return materials


@router.post("/api/subjects/upload", response_model=SubjectOut, status_code=201)
def create_subject_from_files(
    files: list[UploadFile] = File(...),
    title: str = Form(""),
    level: str = Form(""),
    skip_entry: bool = Form(False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Uživatel nahraje své podklady nebo fotky → AI z nich (a jen z nich) připraví podtémata a vstupní test.

    Funkce je záměrně obyčejná (ne async): čtení PDF a čekání na AI zabere čas a FastAPI takovou
    funkci spustí v samostatném vlákně, takže server mezitím obsluhuje ostatní požadavky.
    """
    # Limity hned na začátku: odmítnutý požadavek tak ani nečte a nerozebírá soubory.
    check_subject_limit(db, user)
    check_ai_limit(db, user)
    title, level = title.strip()[:120], level.strip()[:300]
    materials, _ = fit_materials(_read_files(db, files, user), get_settings().max_text_chars)
    if len(title) < 2:
        if photo_type(materials[0][0]):
            title = "Moje podklady z fotek"
        else:
            title = Path(materials[0][0]).stem.replace("_", " ").strip()[:120] or "Moje podklady"

    plan = _ai_call(
        db,
        ai.generate_plan, title, level, material=format_materials(materials), entry_quiz=not skip_entry
    )
    return subject_out(_save_subject(db, user, title, level, plan, materials))


@router.post("/api/subjects/{subject_id}/materials", response_model=SubjectOut)
def add_materials(
    subject_id: int,
    files: list[UploadFile] = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Přidá k existujícímu tématu další podklady → AI doplní podtémata, která v plánu ještě chybí.

    Stávající podtémata, výklady, kartičky i úspěšnost zůstanou. Nová podtémata se přidají na konec
    plánu (zatím netestovaná). Další výklady a testy už pracují se všemi podklady tématu.
    """
    subject = get_subject(db, subject_id, user)  # cizí téma → 404 a nic se nezapočítá
    check_ai_limit(db, user)
    used = sum(len(m.text) for m in subject.materials)
    room = get_settings().max_text_chars - used
    if room < MIN_CHARS:
        raise HTTPException(422, "Téma už má maximum podkladů. Na další učivo si založ nové téma.")
    materials, _ = fit_materials(_read_files(db, files, user), room)

    plan = _ai_call(
        db,
        ai.extend_plan,
        subject.title,
        subject.level,
        [s.name for s in subject.subtopics],
        format_materials(materials),
    )
    subject.materials += [Material(filename=name, text=text) for name, text in materials]
    position = max((s.position for s in subject.subtopics), default=-1) + 1
    subject.subtopics += [
        Subtopic(position=position + i, name=s.name, description=s.description)
        for i, s in enumerate(plan.subtopics)
    ]
    db.commit()
    db.refresh(subject)
    return subject_out(subject)


@router.get("/api/subjects/{subject_id}", response_model=SubjectOut)
def subject_detail(subject_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return subject_out(get_subject(db, subject_id, user))


@router.delete("/api/subjects/{subject_id}", status_code=204)
def delete_subject(subject_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(get_subject(db, subject_id, user))
    db.commit()
    return Response(status_code=204)


# --- Podtémata: výklad a procvičování -------------------------------------------------------

def _lesson_out(subtopic: Subtopic) -> LessonOut:
    return LessonOut(
        subject_id=subtopic.subject.id,
        subject_title=subtopic.subject.title,
        subtopic=subtopic_out(subtopic),
        from_materials=bool(subtopic.subject.materials),
        content=subtopic.lesson.content if subtopic.lesson else None,
        flashcards=[FlashcardOut(id=c.id, front=c.front, back=c.back, box=c.box) for c in subtopic.flashcards],
        asked=[_asked_out(q) for q in subtopic.asked],
    )


def _asked_out(q: LessonQuestion) -> AskedOut:
    return AskedOut(id=q.id, question=q.question, answer=q.answer, created_at=q.created_at)


ASK_HISTORY = 3  # kolik předchozích otázek AI dostane, aby šlo navázat („a proč?“)


@router.post("/api/subtopics/{subtopic_id}/ask", response_model=AskedOut, status_code=201)
def ask_about_lesson(
    subtopic_id: int, body: AskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """„Zeptej se AI“: odpověď na otázku studenta k výkladu podtématu.

    AI dostane výklad, podklady (pokud téma z nějakých vzniklo), úroveň studenta a poslední otázky.
    Otázku mimo učivo zdvořile odmítne. Každá otázka je volání AI, proto se počítá do limitů.
    """
    subtopic = get_subtopic(db, subtopic_id, user)  # cizí podtéma → 404 a nic se nezapočítá
    check_ask_limit(db, user)
    check_ai_limit(db, user)
    subject = subtopic.subject
    answer = _ai_call(
        db,
        ai.answer_question,
        subject.title,
        subtopic.name,
        subtopic.description,
        _level(subtopic),
        subtopic.lesson.content if subtopic.lesson else "",
        [(q.question, q.answer) for q in subtopic.asked[-ASK_HISTORY:]],
        body.question,
        material=subject.material_text,
    )
    asked = LessonQuestion(question=body.question, answer=answer)
    subtopic.asked.append(asked)
    db.commit()
    return _asked_out(asked)


@router.get("/api/subtopics/{subtopic_id}", response_model=LessonOut)
def subtopic_detail(subtopic_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _lesson_out(get_subtopic(db, subtopic_id, user))


@router.post("/api/subtopics/{subtopic_id}/lesson", response_model=LessonOut)
def create_lesson(subtopic_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Vytvoří (nebo podle aktuální úrovně znovu vytvoří) výklad a kartičky k podtématu."""
    subtopic = get_subtopic(db, subtopic_id, user)  # cizí podtéma → 404 a nic se nezapočítá
    check_ai_limit(db, user)
    subject = subtopic.subject
    lesson = _ai_call(
        db,
        ai.generate_lesson,
        subject.title,
        subject.level,
        subtopic.name,
        subtopic.description,
        _level(subtopic),
        _mistakes(db, subtopic),
        material=subject.material_text,
    )
    # Během čekání na AI mohl výklad vzniknout v jiném okně – načteme aktuální stav z databáze.
    db.expire(subtopic, ["lesson", "flashcards"])
    # Nový výklad nahradí starý a kartičky se vytvoří nové (staré by se tématicky opakovaly).
    if subtopic.lesson:
        subtopic.lesson.content = lesson.content
    else:
        subtopic.lesson = Lesson(content=lesson.content)
    subtopic.flashcards = [Flashcard(front=c.front, back=c.back) for c in lesson.flashcards]
    try:
        db.commit()
    except IntegrityError:  # dva první výklady téhož podtématu přesně ve stejnou chvíli
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Výklad se právě vytvořil v jiném okně. Obnov stránku.")
    return _lesson_out(subtopic)


@router.post("/api/subtopics/{subtopic_id}/quiz", response_model=QuizCreated, status_code=201)
def create_practice_quiz(
    subtopic_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Procvičovací test k jednomu podtématu, obtížnost podle toho, jak ho uživatel zvládá."""
    subtopic = get_subtopic(db, subtopic_id, user)  # cizí podtéma → 404 a nic se nezapočítá
    check_ai_limit(db, user)
    subject = subtopic.subject
    previous = list(db.scalars(select(Question.text).where(Question.subtopic_id == subtopic.id)))
    questions = _ai_call(
        db,
        ai.generate_quiz,
        subject.title,
        subject.level,
        subtopic.name,
        subtopic.description,
        _level(subtopic),
        previous,
        material=subject.material_text,
        count=quiz_questions(user),
    )
    quiz = Quiz(subject=subject, subtopic=subtopic, kind="practice")
    quiz.questions = [
        Question(
            position=i,
            subtopic=subtopic,
            text=q.question,
            options=q.options,
            correct=q.correct,
            explanation=q.explanation,
        )
        for i, q in enumerate(questions)
    ]
    db.add(quiz)
    db.commit()
    return QuizCreated(quiz_id=quiz.id)
