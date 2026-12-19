"""Limity proti zneužití AI.

Každé volání Gemini spotřebuje kvótu našeho API klíče. Bez limitu by jeden uživatel (nebo skript
s jeho tokenem) mohl generovat donekonečna a kvótu vyčerpat všem ostatním.

Limity se počítají z tabulky `ai_calls` (jeden řádek = jedno volání AI) v klouzavém okně:
„posledních 60 sekund“ a „posledních 24 hodin“, ne podle kalendářního dne – nejde je tedy obejít
čekáním na půlnoc. Hodnoty limitů jsou v config.py (proměnné AI_LIMIT_PER_MINUTE, AI_LIMIT_PER_DAY,
MAX_SUBJECTS_PER_USER v .env).
"""
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import AiCall, LessonQuestion, Subject, Subtopic, User, utcnow

# Záznamy starší než tohle už k žádnému limitu nepotřebujeme (nejdelší okno je 1 den).
KEEP_FOR = timedelta(days=2)


def _calls_since(db: Session, user: User, since: datetime) -> int:
    return db.scalar(
        select(func.count()).select_from(AiCall).where(AiCall.user_id == user.id, AiCall.created_at >= since)
    )


def check_ai_limit(db: Session, user: User) -> None:
    """Ověří, že uživatel nepřekročil limit volání AI, a nové volání rovnou zapíše.

    Volá se PŘED voláním AI a záznam se hned commitne. Díky tomu se započítá i volání, které pak
    selže nebo vyprší – jinak by šel limit obejít požadavky, které AI úmyslně shodí.
    """
    settings = get_settings()
    now = utcnow()
    db.execute(delete(AiCall).where(AiCall.created_at < now - KEEP_FOR))  # úklid starých záznamů

    # Pojistka pro celou aplikaci (sdílená kvóta Gemini): platí i pro Premium, jen admin ji nemá.
    if not user.is_admin:
        total = db.scalar(select(func.count()).select_from(AiCall).where(AiCall.created_at >= now - timedelta(days=1)))
        if total >= settings.ai_global_per_day:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Aplikace dnes vyčerpala denní limit AI pro všechny uživatele. Zkus to prosím zítra.",
            )

    # Admin a uživatelé s neomezeným přístupem limity nemají. Volání se jim ale zapíše taky,
    # aby admin v přehledu viděl, kolik kdo AI používá.
    if user.unlimited:
        db.add(AiCall(user_id=user.id, created_at=now))
        db.commit()
        return

    if _calls_since(db, user, now - timedelta(minutes=1)) >= settings.ai_limit_per_minute:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Moc rychle za sebou – AI můžeš použít nejvýš {settings.ai_limit_per_minute}× za minutu. "
            "Počkej chvilku a zkus to znovu.",
        )
    if _calls_since(db, user, now - timedelta(days=1)) >= settings.ai_limit_per_day:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Dnešní limit AI ({settings.ai_limit_per_day} generování za 24 hodin) je vyčerpaný. "
            "Zkus to zase zítra.",
        )

    db.add(AiCall(user_id=user.id, created_at=now))
    db.commit()


def ai_calls_today(db: Session, user: User) -> int:
    return _calls_since(db, user, utcnow() - timedelta(days=1))


def asked_today(db: Session, user: User) -> int:
    """Kolik otázek „Zeptej se AI“ uživatel položil za posledních 24 hodin."""
    return db.scalar(
        select(func.count())
        .select_from(LessonQuestion)
        .join(Subtopic, Subtopic.id == LessonQuestion.subtopic_id)
        .join(Subject, Subject.id == Subtopic.subject_id)
        .where(Subject.user_id == user.id, LessonQuestion.created_at >= utcnow() - timedelta(days=1))
    )


def check_ask_limit(db: Session, user: User) -> None:
    """Základ má „Zeptej se AI“ omezené (chat umí spotřebovat nejvíc volání), Premium ne."""
    if user.unlimited:
        return
    limit = get_settings().ask_limit_per_day
    if asked_today(db, user) >= limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Dnes už jsi položil {limit} otázek AI (limit tarifu Základ). Zkus to zítra, "
            "nebo si řekni o Premium.",
        )


def quiz_questions(user: User) -> int:
    settings = get_settings()
    return settings.premium_quiz_questions if user.unlimited else settings.quiz_questions


def check_subject_limit(db: Session, user: User) -> None:
    """Omezí počet témat na uživatele – každé téma znamená volání AI a místo v databázi."""
    if user.unlimited:
        return
    limit = get_settings().max_subjects_per_user
    count = db.scalar(select(func.count()).select_from(Subject).where(Subject.user_id == user.id))
    if count >= limit:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Můžeš mít nejvýš {limit} témat. Některé, které už nepotřebuješ, smaž "
            "a pak můžeš založit nové.",
        )
