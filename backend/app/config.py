"""Centrální nastavení aplikace načítané z proměnných prostředí / souboru .env.

Žádný tajný údaj (API klíč, heslo k DB, SECRET_KEY) není v kódu – vše přichází z .env.
"""
import os
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "zmen-me-na-dlouhy-nahodny-retezec"


class Settings(BaseSettings):
    # Testy (ENVIRONMENT=test nastavuje conftest.py) soubor .env nečtou – musí dopadnout stejně
    # na každém počítači i v GitHub Actions, ať má vývojář v .env cokoli.
    model_config = SettingsConfigDict(
        env_file=None if os.environ.get("ENVIRONMENT") == "test" else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"
    database_url: str = "sqlite:///./studybuddy.db"
    secret_key: str = DEV_SECRET
    access_token_minutes: int = 60 * 24 * 7

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    # Záložní modely oddělené čárkou (zkouší se popořadě, prázdné = bez zálohy). Každý model má
    # u Googlu vlastní bezplatnou kvótu, takže další model = víc požadavků za den.
    gemini_fallback_model: str = "gemini-3.6-flash"
    ai_request_timeout: int = 50  # max. sekund na jeden pokus
    ai_total_timeout: int = 110  # max. sekund na všechny pokusy dohromady (frontend čeká 120 s)
    ai_retries: int = 3  # kolikrát zkusit jeden model při přetížení (429, 5xx)
    # Výklad k tématu bez podkladů si AI ověří vyhledáváním Google a připojí odkazy na zdroje.
    # Vyhledávání má v Gemini vlastní denní kvótu – když dojde, jde vypnout (AI_WEB_SEARCH=false).
    ai_web_search: bool = True

    cors_origins: str = "http://localhost:4321,http://127.0.0.1:4321"
    # Kolik proxy serverů je před backendem (Render = 1). Skutečná IP uživatele je v hlavičce
    # X-Forwarded-For na tolikáté pozici od konce – položky víc vlevo může podvrhnout kdokoli.
    proxy_hops: int = 1

    max_text_chars: int = 200_000

    # Tvrdé stropy pro VŠECHNY (i Premium) – chrání server (Render má 512 MB RAM) a kvótu AI.
    hard_max_files: int = 20  # souborů najednou
    hard_max_upload_mb: int = 25  # MB na jeden soubor
    max_request_mb: int = 60  # celý požadavek; větší se odmítne podle Content-Length hned na začátku
    ai_max_output_tokens: int = 16_384  # nejdelší odpověď AI (výklad s kartičkami má pár tisíc)
    # Kolik volání AI smí udělat CELÁ aplikace za 24 h (všichni uživatelé dohromady, kromě admina).
    # Pojistka, aby nikdo s více účty nevyčerpal sdílenou kvótu Gemini ostatním.
    ai_global_per_day: int = 1000

    # Tarify: „Základ“ (každý uživatel) a „Premium“ (admin a ti, kterým ho admin dal – v DB
    # tabulka unlimited_access). Základ šetří kvótu AI hlavně na drahých věcech (velké podklady,
    # dlouhé testy, chat), ale učit se dá normálně. Premium nemá žádné z těchto omezení.
    max_files: int = 3  # Základ: max. souborů najednou
    max_upload_mb: int = 5  # Základ: max. velikost jednoho souboru
    quiz_questions: int = 5  # Základ: otázek v procvičovacím testu
    premium_quiz_questions: int = 10  # Premium: otázek v procvičovacím testu
    ask_limit_per_day: int = 10  # Základ: otázek „Zeptej se AI“ za 24 hodin

    # Ochrana proti zneužití AI (každé volání Gemini spotřebuje kvótu API klíče) – jen Základ
    ai_limit_per_minute: int = 5  # max. volání AI jednoho uživatele za poslední minutu
    ai_limit_per_day: int = 30  # max. volání AI jednoho uživatele za posledních 24 hodin
    max_subjects_per_user: int = 20  # max. počet témat na uživatele

    # E-maily administrátorů oddělené čárkou. Admin nemá limity, vidí seznam uživatelů
    # a může ostatním dát neomezený přístup. V kódu ani v databázi není nikdo admin natvrdo.
    admin_emails: str = ""

    # Odesílání e-mailů (odkaz na nové heslo). Pro Gmail: SMTP_USER = adresa Gmailu,
    # SMTP_PASSWORD = „heslo aplikace“ (ne běžné heslo k Gmailu). Prázdné = e-maily se
    # neposílají a odkaz se jen vypíše do logu serveru (hodí se pro vývoj na vlastním počítači).
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    # Brevo (brevo.com) – posílá e-maily přes HTTPS. Render na bezplatném plánu SMTP blokuje,
    # proto se online používá tohle. Když je klíč vyplněný, má přednost před SMTP.
    brevo_api_key: str = ""
    mail_from: str = ""  # odesílatel ověřený v Brevo (prázdné = SMTP_USER)
    # Adresa frontendu pro odkaz v e-mailu. Prázdné = první adresa z CORS_ORIGINS.
    frontend_url: str = ""

    @model_validator(mode="after")
    def _check_production(self):
        # V produkci nesmí běžet s ukázkovým klíčem – kdokoli by si mohl podepsat vlastní token.
        if self.environment == "production" and (self.secret_key == DEV_SECRET or len(self.secret_key) < 32):
            raise ValueError("V produkci nastav SECRET_KEY na náhodný řetězec (min. 32 znaků).")
        return self

    @property
    def sqlalchemy_url(self) -> str:
        """Render/Supabase dávají URL ve tvaru postgres://… – SQLAlchemy chce ovladač psycopg."""
        url = self.database_url
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url

    @property
    def admin_set(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    @property
    def frontend_base(self) -> str:
        url = self.frontend_url or (self.cors_list[0] if self.cors_list else "http://localhost:4321")
        return url.rstrip("/")

    @property
    def cors_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
