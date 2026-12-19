"""Administrace: přehled uživatelů a přidělení neomezeného přístupu (bez limitů AI a počtu témat).

Admin je každý, jehož e-mail je v ADMIN_EMAILS (config.py). Adminem se nejde stát přes API –
jen nastavením serveru. Všechny endpointy tu mají závislost `get_admin_user` (ostatní dostanou 403).
"""
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..deps import LAST_SEEN, get_admin_user
from ..models import AiCall, Group, GroupMember, Subject, UnlimitedAccess, User, utcnow
from ..schemas import AdminUserOut, UnlimitedEmailIn, UnlimitedIn

router = APIRouter(prefix="/api/admin", tags=["Administrace"])

ONLINE_S = 5 * 60  # „online“ = poslední požadavek před méně než 5 minutami


def _counts(db: Session, column, where=()) -> dict[int, int]:
    """Počet řádků na uživatele jedním dotazem (GROUP BY), ne jeden dotaz na každého uživatele."""
    rows = db.execute(select(column, func.count()).where(*where).group_by(column))
    return dict(rows.all())


def _user_out(user: User, subjects: dict, calls: dict) -> AdminUserOut:
    seen = LAST_SEEN.get(user.id)
    return AdminUserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        created_at=user.created_at,
        xp=user.xp,
        streak=user.streak,
        subject_count=subjects.get(user.id, 0),
        ai_calls_today=calls.get(user.id, 0),
        is_admin=user.is_admin,
        unlimited=user.unlimited,
        last_seen=datetime.fromtimestamp(seen, timezone.utc) if seen else None,
        online=bool(seen and time.time() - seen < ONLINE_S),
    )


def _stats(db: Session) -> tuple[dict, dict]:
    subjects = _counts(db, Subject.user_id)
    calls = _counts(db, AiCall.user_id, [AiCall.created_at >= utcnow() - timedelta(days=1)])
    return subjects, calls


@router.get("/ip")
def my_ip(request: Request, _: User = Depends(get_admin_user)):
    """Diagnostika: jakou IP server použije pro limity pokusů (má sedět s tvou skutečnou IP).

    Kdyby se lišila (např. všichni mají stejnou IP proxy), je potřeba upravit `auth._client_key`.
    """
    from .auth import _client_key

    return {"ip": _client_key(request), "x_forwarded_for": request.headers.get("x-forwarded-for", "")}


@router.get("/users", response_model=list[AdminUserOut])
def list_users(_: User = Depends(get_admin_user), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.id).options(selectinload(User.unlimited_access)))
    subjects, calls = _stats(db)
    return [_user_out(u, subjects, calls) for u in users]


def _set_unlimited(db: Session, user: User, unlimited: bool, admin: User) -> AdminUserOut:
    """Zapne nebo vypne uživateli neomezený přístup (společné pro přepínač v tabulce i formulář s e-mailem).

    Neomezený přístup znamená jen „bez limitů“. Do administrace se takový uživatel nedostane
    a další lidi přidávat nemůže – to smí jen admin (ADMIN_EMAILS).
    """
    if user.is_admin:
        raise HTTPException(status.HTTP_409_CONFLICT, "Administrátor má neomezený přístup vždy.")
    if unlimited and user.unlimited_access is None:
        user.unlimited_access = UnlimitedAccess(granted_by_id=admin.id)
    elif not unlimited:
        user.unlimited_access = None  # delete-orphan → řádek se smaže
    db.commit()

    subjects, calls = _stats(db)
    return _user_out(user, subjects, calls)


@router.put("/users/{user_id}/unlimited", response_model=AdminUserOut)
def set_unlimited(
    user_id: int, body: UnlimitedIn, admin: User = Depends(get_admin_user), db: Session = Depends(get_db)
):
    """Přepínač „bez limitů“ v tabulce uživatelů."""
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Uživatel neexistuje.")
    return _set_unlimited(db, user, body.unlimited, admin)


@router.post("/unlimited", response_model=AdminUserOut)
def grant_unlimited_by_email(
    body: UnlimitedEmailIn, admin: User = Depends(get_admin_user), db: Session = Depends(get_db)
):
    """Admin napíše e-mail uživatele a dá mu přístup bez limitů."""
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Uživatel s tímto e-mailem neexistuje. Ať se nejdřív zaregistruje.",
        )
    return _set_unlimited(db, user, True, admin)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: int, _: User = Depends(get_admin_user), db: Session = Depends(get_db)):
    """Smaže uživatele i se vším, co mu patří (témata, testy, kartičky, záznamy o AI…).

    Mazání zajistí databáze sama (ON DELETE CASCADE na všech cizích klíčích k users).
    Třídy, kde byl jediným učitelem, smažeme taky – bez učitele by nikdo neviděl výsledky
    ani nemohl třídu spravovat. Žákům v nich zůstanou jejich vlastní témata.
    """
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Uživatel neexistuje.")
    if user.is_admin:
        raise HTTPException(status.HTTP_409_CONFLICT, "Administrátora smazat nejde.")

    teacher_of = db.scalars(
        select(GroupMember.group_id).where(GroupMember.user_id == user.id, GroupMember.role == "teacher")
    ).all()
    for group_id in teacher_of:
        teachers = db.scalar(
            select(func.count()).select_from(GroupMember)
            .where(GroupMember.group_id == group_id, GroupMember.role == "teacher")
        )
        if teachers == 1:
            db.delete(db.get(Group, group_id))

    db.delete(user)
    db.commit()
    LAST_SEEN.pop(user_id, None)
    return Response(status_code=204)
