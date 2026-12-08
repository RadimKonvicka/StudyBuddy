"""Registrace, přihlášení, obnova zapomenutého hesla a informace o přihlášeném uživateli."""
import hashlib
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..deps import get_current_user
from ..mailer import MailError, send_email
from ..models import PasswordReset, User, utcnow
from ..limits import ai_calls_today, asked_today, quiz_questions
from ..schemas import ForgotIn, LoginIn, MessageOut, PlanOut, RegisterIn, ResetIn, TokenOut, UserOut
from ..security import DUMMY_HASH, create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["Přihlášení"])

# Jednoduchá ochrana proti hádání hesel: max. 8 neúspěšných pokusů za 10 minut z jedné IP.
# (Drží se v paměti procesu – pro maturitní projekt s jedním serverem to stačí.)
_FAILED: dict[str, deque] = defaultdict(deque)
MAX_FAILS, WINDOW_S = 8, 600

# Doplňková ochrana proti hromadnému zakládání účtů (kdo by obcházel limity AI na uživatele tím,
# že si založí další účet): max. 5 úspěšných registrací za hodinu z jedné IP. Také jen v paměti –
# restart serveru ji vynuluje, a proto je to jen doplněk k limitům AI v limits.py.
_REGISTERED: dict[str, deque] = defaultdict(deque)
MAX_REGISTRATIONS, REGISTER_WINDOW_S = 5, 3600

# Žádosti o nové heslo: max. 5 za hodinu z jedné IP (aby nešlo cizí schránky zahltit e-maily).
_RESET_REQUESTS: dict[str, deque] = defaultdict(deque)
MAX_RESET_REQUESTS, RESET_WINDOW_S = 5, 3600
RESET_VALID = timedelta(hours=1)  # jak dlouho platí odkaz z e-mailu
FORGOT_MESSAGE = (
    "Pokud účet s tímto e-mailem existuje, poslali jsme na něj odkaz pro nastavení nového hesla. "
    "Platí 1 hodinu. Zkontroluj i složku se spamem."
)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_rate_limit(
    store: dict[str, deque], key: str, limit: int, window_s: int, message: str
) -> None:
    """Klouzavé okno: zahodí časy starší než `window_s` a když jich zbývá `limit` a víc, vrátí 429."""
    q = store[key]
    now = time.monotonic()
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, message)


@router.post("/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    key = _client_key(request)
    _check_rate_limit(
        _REGISTERED, key, MAX_REGISTRATIONS, REGISTER_WINDOW_S,
        "Z tohoto připojení vzniklo v poslední hodině moc účtů. Zkus to prosím později.",
    )
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Účet s tímto e-mailem už existuje.")
    user = User(email=email, password_hash=hash_password(body.password), display_name=body.display_name)
    db.add(user)
    db.commit()
    _REGISTERED[key].append(time.monotonic())  # počítáme jen registrace, které opravdu vytvořily účet
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    key = _client_key(request)
    _check_rate_limit(_FAILED, key, MAX_FAILS, WINDOW_S, "Příliš mnoho pokusů. Zkus to za pár minut.")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    # Ověřujeme i při neexistujícím e-mailu (proti dummy hashi), aby čas odpovědi nic neprozradil.
    ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if not user or not ok:
        _FAILED[key].append(time.monotonic())
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Nesprávný e-mail nebo heslo.")
    _FAILED.pop(key, None)
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(dt):
    """SQLite vrací čas bez časové zóny (ukládáme v UTC), PostgreSQL se zónou – sjednotíme."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _send_reset_mail(email: str, link: str) -> None:
    """Běží na pozadí až po odeslání odpovědi (viz forgot_password)."""
    text = (
        "Ahoj,\n\n"
        "někdo (snad ty) požádal o nové heslo do StudyBuddy. Nové heslo si nastavíš tady:\n\n"
        f"{link}\n\n"
        "Odkaz platí 1 hodinu a jde použít jen jednou. Pokud jsi o nové heslo nežádal, "
        "tento e-mail ignoruj – tvoje heslo zůstává stejné.\n\n"
        "StudyBuddy"
    )
    try:
        send_email(email, "StudyBuddy – nové heslo", text)
    except MailError:
        pass  # chyba už je v logu serveru; uživateli jsme odpověděli dřív, než se e-mail posílal


@router.post("/forgot", response_model=MessageOut)
def forgot_password(
    body: ForgotIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
):
    """Uživatel zapomněl heslo → pošleme mu e-mailem jednorázový odkaz.

    Odpověď je VŽDY stejná, ať účet existuje nebo ne – jinak by šlo zjišťovat, kdo má účet.
    E-mail se posílá na pozadí (BackgroundTasks), aby ani doba odpovědi nic neprozradila.
    """
    key = _client_key(request)
    _check_rate_limit(
        _RESET_REQUESTS, key, MAX_RESET_REQUESTS, RESET_WINDOW_S,
        "Moc žádostí o nové heslo. Zkus to prosím za hodinu.",
    )
    _RESET_REQUESTS[key].append(time.monotonic())

    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user:
        # starší nepoužité odkazy zneplatníme – platí jen ten nejnovější
        db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
        token = secrets.token_urlsafe(32)  # 256 bitů náhody, nejde uhodnout
        db.add(PasswordReset(user_id=user.id, token_hash=_token_hash(token), expires_at=utcnow() + RESET_VALID))
        db.commit()
        link = f"{get_settings().frontend_base}/reset?token={token}"
        background.add_task(_send_reset_mail, user.email, link)
    return MessageOut(message=FORGOT_MESSAGE)


@router.post("/reset", response_model=TokenOut)
def reset_password(body: ResetIn, db: Session = Depends(get_db)):
    """Nastaví nové heslo podle tokenu z e-mailu a uživatele rovnou přihlásí."""
    reset = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == _token_hash(body.token)))
    if reset is None or _aware(reset.expires_at) < utcnow():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Odkaz je neplatný nebo vypršel. Požádej o nový.")

    user = db.get(User, reset.user_id)
    user.password_hash = hash_password(body.password)
    # odkaz jde použít jen jednou – smažeme ho (i všechny ostatní tohoto uživatele)
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    db.commit()
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@router.get("/plan", response_model=PlanOut)
def my_plan(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Tarif (Základ / Premium) a dnešní využití – ukazuje se na přehledu."""
    settings = get_settings()
    premium = user.unlimited
    return PlanOut(
        premium=premium,
        ai_used_today=ai_calls_today(db, user),
        ai_limit_per_day=None if premium else settings.ai_limit_per_day,
        asked_today=asked_today(db, user),
        ask_limit_per_day=None if premium else settings.ask_limit_per_day,
        quiz_questions=quiz_questions(user),
        max_files=None if premium else settings.max_files,
        max_upload_mb=None if premium else settings.max_upload_mb,
    )
