"""Sdílené FastAPI závislosti – hlavně ověření přihlášeného uživatele."""
import time
from datetime import timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .database import get_db
from .models import TokenReset, User
from .security import decode_access_token

_bearer = HTTPBearer(auto_error=False)

# Kdy uživatel naposledy poslal požadavek (id → unixový čas). JWT nemá na serveru žádnou
# „relaci“, takže „kdo je online“ poznáme jen podle poslední aktivity. Drží se v paměti:
# nezatěžuje databázi zápisem při každém požadavku a po restartu serveru stejně nikdo online není.
LAST_SEEN: dict[int, float] = {}


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Každý chráněný endpoint má tuto závislost. Bez platného tokenu vrátí 401."""
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Přihlášení vypršelo nebo chybí. Přihlas se prosím znovu.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None:
        raise unauthorized
    decoded = decode_access_token(creds.credentials)
    if decoded is None:
        raise unauthorized
    user_id, issued_at = decoded
    user = db.get(User, user_id)
    if user is None:  # smazaný účet
        raise unauthorized
    reset = db.get(TokenReset, user_id)
    if reset and issued_at < _aware(reset.valid_after):  # token vydaný před změnou hesla
        raise unauthorized
    LAST_SEEN[user.id] = time.time()
    return user


def _aware(dt):
    """SQLite vrací čas bez časové zóny (ukládáme v UTC), PostgreSQL se zónou – sjednotíme."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def get_admin_user(user: User = Depends(get_current_user)) -> User:
    """Endpointy jen pro admina. Přihlášený ne-admin dostane 403."""
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Tahle stránka je jen pro administrátora.")
    return user
