"""Statistiky pro graf pokroku na přehledu: XP, testy a kartičky po dnech."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import DailyStat, User
from ..schemas import DayStat, StatsOut

router = APIRouter(tags=["Pokrok"])


@router.get("/api/stats", response_model=StatsOut)
def my_stats(
    days: int = Query(30, ge=7, le=365),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Posledních `days` dní včetně dneška. Dny bez aktivity doplníme nulami, aby graf neměl díry."""
    today = date.today()
    start = today - timedelta(days=days - 1)
    rows = db.scalars(select(DailyStat).where(DailyStat.user_id == user.id, DailyStat.day >= start))
    by_day = {r.day: r for r in rows}
    out = []
    for i in range(days):
        day = start + timedelta(days=i)
        r = by_day.get(day)
        out.append(DayStat(day=day, xp=r.xp if r else 0, quizzes=r.quizzes if r else 0, cards=r.cards if r else 0))
    return StatsOut(
        days=out,
        xp=sum(d.xp for d in out),
        active_days=sum(bool(d.xp or d.quizzes or d.cards) for d in out),  # i test bez bodů je učení
        quizzes=sum(d.quizzes for d in out),
        cards=sum(d.cards for d in out),
    )
