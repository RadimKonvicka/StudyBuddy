"""Zápis historie pro grafy pokroku: statistiky po dnech a zvládnutí tématu v čase.

Volá se tam, kde uživatel získává XP (odevzdání testu, opakování kartičky). Do `db` jen přidá
nebo upraví řádky – commit udělá endpoint spolu se zbytkem změn.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import DailyStat, MasteryPoint, Subject, User


def record_day(db: Session, user: User, xp: int, quizzes: int = 0, cards: int = 0, today: date | None = None) -> None:
    """Přičte k dnešnímu řádku uživatele XP, testy a kartičky (řádek založí, když ještě není)."""
    today = today or date.today()
    stat = db.scalar(select(DailyStat).where(DailyStat.user_id == user.id, DailyStat.day == today))
    if stat is None:
        stat = DailyStat(user_id=user.id, day=today, xp=0, quizzes=0, cards=0)
        db.add(stat)
    stat.xp += xp
    stat.quizzes += quizzes
    stat.cards += cards


def subject_mastery(subject: Subject) -> int | None:
    """Průměrné zvládnutí otestovaných podtémat (None = zatím nic netestováno)."""
    tested = [s.mastery for s in subject.subtopics if s.mastery is not None]
    return round(sum(tested) / len(tested)) if tested else None


def record_mastery(subject: Subject) -> None:
    """Zapíše aktuální zvládnutí tématu jako další bod grafu."""
    mastery = subject_mastery(subject)
    if mastery is not None:
        subject.history.append(MasteryPoint(mastery=mastery))
