"""Připojení k databázi přes SQLAlchemy 2.0.

Lokálně SQLite (soubor studybuddy.db), v produkci PostgreSQL – stačí změnit DATABASE_URL.
"""
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings

settings = get_settings()
url = settings.sqlalchemy_url
is_sqlite = url.startswith("sqlite")

engine = create_engine(
    url,
    connect_args={"check_same_thread": False} if is_sqlite else {},
    pool_pre_ping=not is_sqlite,  # u Postgresu ověří, že spojení po uspání serveru žije
)

if is_sqlite:
    # SQLite má cizí klíče ve výchozím stavu vypnuté – zapneme je, aby fungovalo ON DELETE CASCADE.
    @event.listens_for(engine, "connect")
    def _sqlite_fk(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


# Indexy pro časté dotazy. `create_all` přidá index jen při vytvoření NOVÉ tabulky – k existující
# tabulce na Neonu ho nepřidá. Proto je zakládáme zvlášť příkazem IF NOT EXISTS (funguje v SQLite
# i PostgreSQL a při dalším startu nic neudělá). Index = „rejstřík“: databáze najde řádky podle
# sloupce bez procházení celé tabulky (a rychleji maže kaskádou při smazání tématu).
INDEXES = {
    "ix_questions_subtopic_id": "questions (subtopic_id)",
    "ix_quizzes_subtopic_id": "quizzes (subtopic_id)",
    "ix_assignment_starts_subject_id": "assignment_starts (subject_id)",
    "ix_assignments_created_by_id": "assignments (created_by_id)",
    "ix_unlimited_access_granted_by_id": "unlimited_access (granted_by_id)",
    "ix_ai_calls_user_created": "ai_calls (user_id, created_at)",  # limit AI na uživatele
    "ix_ai_calls_created_at": "ai_calls (created_at)",  # celoaplikační limit a úklid
}


def ensure_indexes(bind=None) -> None:
    with (bind or engine).begin() as conn:
        for name, target in INDEXES.items():
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {target}"))


def get_db():
    """FastAPI závislost – každý požadavek dostane vlastní session, která se po něm zavře."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
