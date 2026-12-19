"""Opakování kartiček (Leitnerův systém)."""
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..access import get_flashcard
from ..database import get_db
from ..deps import get_current_user
from ..models import Flashcard, Subject, Subtopic, User
from ..activity import record_day
from ..progress import XP_CARD_KNOWN, XP_CARD_UNKNOWN, award_xp, next_review
from ..schemas import ReviewCard, ReviewIn, ReviewOut, ReviewResult, ReviewSubject, UserOut

router = APIRouter(tags=["Opakování"])

BATCH = 30  # kolik kartiček poslat najednou


@router.get("/api/review", response_model=ReviewOut)
def due_cards(
    subject_id: list[int] = Query([], max_length=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Kartičky, které je dnes potřeba zopakovat – nejdřív ty z nejnižších krabiček.

    `subject_id` (i víckrát) = opakovat jen vybraná témata; bez něj se berou všechna.
    Podmínka `Subject.user_id == user.id` zůstává vždy, takže cizí ID prostě nic nevrátí.
    """
    today = date.today()
    due = (
        select(Flashcard)
        .join(Subtopic, Flashcard.subtopic_id == Subtopic.id)
        .join(Subject, Subtopic.subject_id == Subject.id)
        .where(Subject.user_id == user.id, Flashcard.due_date <= today)
    )
    if subject_id:
        due = due.where(Subject.id.in_(subject_id))
    total = db.scalar(select(func.count()).select_from(due.subquery()))
    cards = db.scalars(due.order_by(Flashcard.box, Flashcard.due_date, Flashcard.id).limit(BATCH))

    # počty pro výběr témat: jeden dotaz s GROUP BY přes všechna témata uživatele
    counts = db.execute(
        select(Subject.id, Subject.title, func.count(Flashcard.id))
        .join(Subtopic, Subtopic.subject_id == Subject.id, isouter=True)
        .join(Flashcard, (Flashcard.subtopic_id == Subtopic.id) & (Flashcard.due_date <= today), isouter=True)
        .where(Subject.user_id == user.id)
        .group_by(Subject.id, Subject.title)
        .order_by(Subject.id.desc())
    )
    return ReviewOut(
        due_total=total or 0,
        subjects=[ReviewSubject(id=i, title=t, due=n) for i, t, n in counts],
        cards=[
            ReviewCard(
                id=c.id,
                front=c.front,
                back=c.back,
                box=c.box,
                subject_title=c.subtopic.subject.title,
                subtopic_name=c.subtopic.name,
            )
            for c in cards
        ],
    )


@router.post("/api/flashcards/{card_id}/review", response_model=ReviewResult)
def review_card(
    card_id: int, body: ReviewIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    card = get_flashcard(db, card_id, user)
    card.box, card.due_date = next_review(card.box, body.known)
    xp = XP_CARD_KNOWN if body.known else XP_CARD_UNKNOWN
    award_xp(user, xp)
    record_day(db, user, xp, cards=1)  # pro graf pokroku na přehledu
    db.commit()
    return ReviewResult(box=card.box, due_date=card.due_date, xp_gained=xp, user=UserOut.model_validate(user))
