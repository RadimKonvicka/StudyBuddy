"""Vstupní bod backendu StudyBuddy.

Spuštění (ze složky backend):  uvicorn app.main:app --reload
Dokumentace API:               http://localhost:8000/docs
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import models  # noqa: F401  – registrace tabulek před create_all
from .config import get_settings
from .database import Base, engine, ensure_indexes
from .routers import admin, assignments, auth, groups, quizzes, review, stats, subjects

settings = get_settings()

# Logy s časem a úrovní (na Renderu je uvidíš v záložce Logs). INFO = i běžné zprávy aplikace.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("studybuddy")

# Vytvoří chybějící tabulky (pro maturitní projekt stačí; při změně schématu smaž lokální DB).
Base.metadata.create_all(bind=engine)
ensure_indexes()

# Interaktivní dokumentace (/docs) jen při vývoji – na veřejném serveru by útočníkovi ukazovala
# mapu všech endpointů a parametrů.
_docs = settings.environment != "production"
app = FastAPI(
    title="StudyBuddy API",
    version="2.0.0",
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)


# Pořadí middleware: přidaný DŘÍV je VNITŘNÍ. Chytač chyb je proto přidaný před CORS, aby i odpověď
# s chybou 500 dostala CORS hlavičku. Bez ní by ji prohlížeč zahodil a uživatel by viděl zavádějící
# „Nepodařilo se spojit se serverem“ místo skutečné hlášky.
@app.middleware("http")
async def catch_errors(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception:
        log.exception("Neošetřená chyba: %s %s", request.method, request.url.path)  # celý výpis do logu
        return JSONResponse(
            status_code=500,
            content={"detail": "Na serveru se něco pokazilo. Zkus to prosím znovu za chvíli."},
        )
    # API vrací jen JSON: prohlížeč nesmí hádat jiný typ obsahu a odpověď nesmí být v rámečku cizí stránky.
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    """Příliš velký požadavek odmítne hned podle hlavičky Content-Length – dřív, než ho server
    celý přijme a uloží (jinak by jeden obří upload zahltil disk a paměť serveru)."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > settings.max_request_mb * 1024 * 1024:
        return JSONResponse(
            status_code=413,
            content={"detail": f"Požadavek je moc velký (max. {settings.max_request_mb} MB najednou)."},
        )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_credentials=False,  # token posíláme v hlavičce, ne v cookie
    allow_methods=["*"],
    allow_headers=["*"],
)

# Překlad nejčastějších validačních chyb do češtiny (Pydantic je hlásí anglicky).
_FIELD_NAMES = {
    "email": "E-mail",
    "password": "Heslo",
    "display_name": "Jméno",
    "title": "Téma",
    "level": "Poznámka",
    "answers": "Odpovědi",
    "name": "Název třídy",
    "code": "Kód třídy",
    "role": "Role",
    "token": "Odkaz pro obnovu hesla",
    "note": "Pokyny k úkolu",
    "due_date": "Termín",
    "subject_id": "Téma",
    "question": "Otázka",
}


def _czech_error(err: dict) -> str:
    field = str(err.get("loc", ["", ""])[-1])
    name = _FIELD_NAMES.get(field, field)
    typ = err.get("type", "")
    ctx = err.get("ctx") or {}
    if typ == "missing":
        return f"{name}: povinný údaj chybí."
    if typ == "string_too_short":
        return f"{name}: musí mít aspoň {ctx.get('min_length')} znaků."
    if typ == "string_too_long":
        return f"{name}: může mít nejvýš {ctx.get('max_length')} znaků."
    if field == "email" or "email" in typ:
        return "E-mail nemá platný tvar."
    if typ == "value_error":
        return f"{name}: {str(ctx.get('error', err.get('msg', '')))}"
    return f"{name}: neplatná hodnota."


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    errors = exc.errors()
    return JSONResponse(status_code=422, content={"detail": _czech_error(errors[0]) if errors else "Neplatný vstup."})


app.include_router(auth.router)
app.include_router(subjects.router)
app.include_router(quizzes.router)
app.include_router(review.router)
app.include_router(groups.router)
app.include_router(assignments.router)
app.include_router(stats.router)
app.include_router(admin.router)


@app.get("/api/health", tags=["Systém"])
def health():
    return {"status": "ok"}
