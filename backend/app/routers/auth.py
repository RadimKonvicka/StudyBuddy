"""Registrace, přihlášení, obnova zapomenutého hesla a informace o přihlášeném uživateli."""
import hashlib
import ipaddress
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
from ..models import PasswordReset, TokenReset, User, utcnow
from ..limits import ai_calls_today, asked_today, quiz_questions
from ..schemas import ForgotIn, LoginIn, MessageOut, PlanOut, RegisterIn, ResetIn, TokenOut, UserOut
from ..security import DUMMY_HASH, create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["Přihlášení"])

# Ochrana proti hádání hesel: max. 8 neúspěšných pokusů za 10 minut z jedné IP a zároveň
# max. 8 na jeden e-mail (ze všech IP dohromady). Úspěšné přihlášení vynuluje jen čítač svého
# e-mailu – jinak by útočník mohl střídat pokusy na cizí heslo s přihlášením do vlastního účtu.
# (Drží se v paměti procesu – pro maturitní projekt s jedním serverem to stačí.)
_FAILED: dict[str, deque] = defaultdict(deque)  # klíč = IP
_FAILED_EMAIL: dict[str, deque] = defaultdict(deque)  # klíč = e-mail
MAX_FAILS, WINDOW_S = 8, 600

# Doplňková ochrana proti hromadnému zakládání účtů (kdo by obcházel limity AI na uživatele tím,
# že si založí další účet): max. 5 pokusů o registraci za hodinu z jedné IP. Počítají se i
# neúspěšné, aby nešlo neomezeně zkoušet, které e-maily už mají účet. Také jen v paměti –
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


# Veřejně zveřejněné rozsahy adres Cloudflaru (https://www.cloudflare.com/ips/). Render posílá
# provoz přes Cloudflare, takže jeho servery jsou v hlavičce X-Forwarded-For jako jeden z mezikroků.
CLOUDFLARE = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32",
)]


def _is_proxy(ip: str) -> bool:
    """Mezikrok na cestě k nám: vnitřní adresa Renderu (10.x.x.x…) nebo server Cloudflaru."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:  # nesmysl místo adresy
        return False
    return not addr.is_global or any(addr in net for net in CLOUDFLARE)


def _client_key(request: Request) -> str:
    """IP adresa uživatele pro limity pokusů.

    Požadavek jde přes několik proxy: uživatel → Cloudflare → vnitřní proxy Renderu → náš server.
    Každá proxy připíše na KONEC hlavičky X-Forwarded-For adresu, odkud jí požadavek přišel, např.
    „91.225.86.63, 172.71.15.134, 10.29.28.37“ (uživatel, Cloudflare, Render). Procházíme ji proto
    odzadu, adresy proxy přeskočíme a vezmeme první další – skutečnou IP uživatele. Položky víc
    vlevo může poslat kdokoli (podvrhnout), ale k těm se nedostaneme: skutečnou IP připíše Cloudflare
    vždy napravo od nich. Bez hlavičky (lokálně) = přímá IP.
    """
    forwarded = [ip.strip() for ip in request.headers.get("x-forwarded-for", "").split(",") if ip.strip()]
    for ip in reversed(forwarded):
        if not _is_proxy(ip):
            return ip
    if forwarded:  # samé vnitřní adresy (např. testy v místní síti) – vezmeme poslední
        return forwarded[-1]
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
        "Z tohoto připojení bylo v poslední hodině moc pokusů o registraci. Zkus to prosím později.",
    )
    _REGISTERED[key].append(time.monotonic())  # počítá se každý pokus, i neúspěšný
    email = body.email.lower()
    # E-mail se při registraci neověřuje, takže kdo by zaregistroval adresu z ADMIN_EMAILS, stal by
    # se adminem. Admin se proto vždy nejdřív zaregistruje a teprve potom se přidá do ADMIN_EMAILS.
    if email in get_settings().admin_set:
        raise HTTPException(status.HTTP_409_CONFLICT, "Tento e-mail je vyhrazený. Použij jiný.")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Účet s tímto e-mailem už existuje.")
    user = User(email=email, password_hash=hash_password(body.password), display_name=body.display_name)
    db.add(user)
    db.commit()
    return TokenOut(access_token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    key, email = _client_key(request), body.email.lower()
    message = "Příliš mnoho pokusů. Zkus to za pár minut."
    _check_rate_limit(_FAILED, key, MAX_FAILS, WINDOW_S, message)
    _check_rate_limit(_FAILED_EMAIL, email, MAX_FAILS, WINDOW_S, message)
    user = db.scalar(select(User).where(User.email == email))
    # Ověřujeme i při neexistujícím e-mailu (proti dummy hashi), aby čas odpovědi nic neprozradil.
    ok = verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if not user or not ok:
        now = time.monotonic()
        _FAILED[key].append(now)
        _FAILED_EMAIL[email].append(now)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Nesprávný e-mail nebo heslo.")
    _FAILED_EMAIL.pop(email, None)  # čítač IP zůstává – vyprší sám po 10 minutách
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
    # Všechna dosavadní přihlášení přestanou platit (i ukradený token). JWT má čas vydání
    # v celých sekundách, proto čas zaokrouhlíme dolů – nový token z této odpovědi projde.
    db.merge(TokenReset(user_id=user.id, valid_after=utcnow().replace(microsecond=0)))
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
