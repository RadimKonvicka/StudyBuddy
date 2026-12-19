"""Databázové tabulky (SQLAlchemy ORM).

Každá data patří konkrétnímu uživateli – přímo (user_id) nebo přes předmět (subject.user_id).

Struktura učení:
    User ─< Subject (téma, např. „Fotosyntéza“)
              ├─< Material (nahrané podklady – text ze zápisků/prezentace, ze kterého AI vychází)
              ├─< Subtopic (podtéma; mastery = jak dobře ho uživatel zvládá, 0–100)
              │     ├── Lesson (výklad od AI, nejvýš jeden)
              │     ├─< LessonQuestion (otázka studenta k výkladu a odpověď AI)
              │     └─< Flashcard (kartičky pro opakování, Leitnerův systém)
              ├─< Quiz (vstupní test „entry“ nebo procvičovací „practice“)
              │     └─< Question (otázka ABCD + odpověď uživatele)
              └─< MasteryPoint (průměrné zvládnutí tématu po každém testu – graf pokroku)

Statistiky po dnech (graf na přehledu):
    User ─< DailyStat (jeden řádek na den: získané XP, odevzdané testy, zopakované kartičky)

Třídy (učitel vidí výsledky svých žáků):
    Group (třída s kódem pro připojení) ─< GroupMember (uživatel + role "teacher" | "student")
Role patří k členství ve třídě, ne k účtu – v jedné třídě může být někdo učitel, v jiné žák.
    Group ─< Assignment (úkol: učitel zadá třídě své téma)
                └─< AssignmentStart (žák úkol začal = dostal vlastní kopii tématu, Subject)

Ochrana proti zneužití AI:
    User ─< AiCall (jeden záznam = jedno volání AI; podle nich se počítají limity v limits.py)
    User ── UnlimitedAccess (nejvýš jeden; existuje = uživatel nemá limity, přidělil ho admin)
Admin není v databázi – je to každý, jehož e-mail je v ADMIN_EMAILS (config.py).

Obnova zapomenutého hesla:
    User ─< PasswordReset (jednorázový odkaz z e-mailu; ukládá se jen otisk tokenu)
"""
from datetime import date, datetime, timezone

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .config import get_settings
from .database import Base
from .documents import format_materials


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Gamifikace
    xp: Mapped[int] = mapped_column(Integer, default=0)
    streak: Mapped[int] = mapped_column(Integer, default=0)
    longest_streak: Mapped[int] = mapped_column(Integer, default=0)
    last_active_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Neomezený přístup přidělený adminem (None = běžné limity)
    unlimited_access: Mapped["UnlimitedAccess | None"] = relationship(
        foreign_keys="UnlimitedAccess.user_id", cascade="all, delete-orphan", uselist=False
    )

    @property
    def is_admin(self) -> bool:
        """Admin = e-mail uvedený v ADMIN_EMAILS. Nedá se získat přes API, jen nastavením serveru."""
        return self.email.lower() in get_settings().admin_set

    @property
    def unlimited(self) -> bool:
        """Bez limitů AI a počtu témat: admin vždy, ostatní jen s přiděleným přístupem."""
        return self.is_admin or self.unlimited_access is not None


class Subject(Base):
    """Téma, které se chce uživatel naučit."""

    __tablename__ = "subjects"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    level: Mapped[str] = mapped_column(String(300), default="")  # volitelná poznámka: ročník, co už umí…
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # cascade="all, delete-orphan" = smazáním tématu se smaže i vše, co k němu patří
    subtopics: Mapped[list["Subtopic"]] = relationship(
        back_populates="subject", cascade="all, delete-orphan", order_by="Subtopic.position"
    )
    quizzes: Mapped[list["Quiz"]] = relationship(
        back_populates="subject", cascade="all, delete-orphan", order_by="Quiz.id"
    )
    materials: Mapped[list["Material"]] = relationship(
        back_populates="subject", cascade="all, delete-orphan", order_by="Material.id"
    )
    history: Mapped[list["MasteryPoint"]] = relationship(
        cascade="all, delete-orphan", order_by="MasteryPoint.id"
    )

    @property
    def material_text(self) -> str:
        """Text všech podkladů dohromady (prázdný, když téma vzniklo jen z názvu)."""
        return format_materials((m.filename, m.text) for m in self.materials)


class Material(Base):
    """Nahraný soubor s podklady. Ukládáme jen vytažený text, ne celý soubor."""

    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    subject: Mapped[Subject] = relationship(back_populates="materials")


class Subtopic(Base):
    """Část tématu. Podle `mastery` se řídí, jak podrobný výklad AI napíše."""

    __tablename__ = "subtopics"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(150))
    description: Mapped[str] = mapped_column(Text, default="")
    mastery: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = ještě netestováno

    subject: Mapped[Subject] = relationship(back_populates="subtopics")
    lesson: Mapped["Lesson | None"] = relationship(
        back_populates="subtopic", cascade="all, delete-orphan", uselist=False
    )
    flashcards: Mapped[list["Flashcard"]] = relationship(
        back_populates="subtopic", cascade="all, delete-orphan", order_by="Flashcard.id"
    )
    asked: Mapped[list["LessonQuestion"]] = relationship(
        cascade="all, delete-orphan", order_by="LessonQuestion.id"
    )


class Quiz(Base):
    __tablename__ = "quizzes"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    # u procvičovacího testu podtéma, ke kterému patří; vstupní test pokrývá všechna (None)
    subtopic_id: Mapped[int | None] = mapped_column(
        ForeignKey("subtopics.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20))  # "entry" | "practice"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # počet správných odpovědí

    subject: Mapped[Subject] = relationship(back_populates="quizzes")
    subtopic: Mapped[Subtopic | None] = relationship()
    questions: Mapped[list["Question"]] = relationship(
        back_populates="quiz", cascade="all, delete-orphan", order_by="Question.position"
    )


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id", ondelete="CASCADE"), index=True)
    subtopic_id: Mapped[int] = mapped_column(ForeignKey("subtopics.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[list[str]] = mapped_column(JSON)  # vždy 4 možnosti (A–D)
    correct: Mapped[int] = mapped_column(Integer)  # index správné možnosti 0–3
    explanation: Mapped[str] = mapped_column(Text, default="")
    chosen: Mapped[int | None] = mapped_column(Integer, nullable=True)  # odpověď uživatele

    quiz: Mapped[Quiz] = relationship(back_populates="questions")
    subtopic: Mapped[Subtopic] = relationship()


class LessonQuestion(Base):
    """Otázka studenta k výkladu podtématu („Zeptej se AI“) a odpověď AI."""

    __tablename__ = "lesson_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    subtopic_id: Mapped[int] = mapped_column(ForeignKey("subtopics.id", ondelete="CASCADE"), index=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MasteryPoint(Base):
    """Průměrné zvládnutí tématu v jednom okamžiku (zapíše se po každém odevzdaném testu)."""

    __tablename__ = "mastery_points"

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    mastery: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DailyStat(Base):
    """Co uživatel za jeden den udělal. Jeden řádek na den, ne na každou kartičku – tabulka
    tak roste nejvýš o řádek denně na uživatele."""

    __tablename__ = "daily_stats"
    __table_args__ = (UniqueConstraint("user_id", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    xp: Mapped[int] = mapped_column(Integer, default=0)
    quizzes: Mapped[int] = mapped_column(Integer, default=0)
    cards: Mapped[int] = mapped_column(Integer, default=0)


class Lesson(Base):
    """Výklad podtématu v Markdownu, napsaný AI na míru úrovni uživatele."""

    __tablename__ = "lessons"

    id: Mapped[int] = mapped_column(primary_key=True)
    subtopic_id: Mapped[int] = mapped_column(
        ForeignKey("subtopics.id", ondelete="CASCADE"), unique=True
    )
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    subtopic: Mapped[Subtopic] = relationship(back_populates="lesson")


class Flashcard(Base):
    """Kartička. `box` 1–5 = Leitnerova krabička, `due_date` = kdy ji znovu ukázat."""

    __tablename__ = "flashcards"

    id: Mapped[int] = mapped_column(primary_key=True)
    subtopic_id: Mapped[int] = mapped_column(ForeignKey("subtopics.id", ondelete="CASCADE"), index=True)
    front: Mapped[str] = mapped_column(Text)
    back: Mapped[str] = mapped_column(Text)
    box: Mapped[int] = mapped_column(Integer, default=1)
    due_date: Mapped[date] = mapped_column(Date, default=date.today)

    subtopic: Mapped[Subtopic] = relationship(back_populates="flashcards")


# --- Třídy ----------------------------------------------------------------------------------

class Group(Base):
    """Třída. Žáci se připojí kódem, učitelé pak vidí jejich témata a výsledky."""

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    join_code: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    members: Mapped[list["GroupMember"]] = relationship(
        back_populates="group", cascade="all, delete-orphan", order_by="GroupMember.id"
    )
    assignments: Mapped[list["Assignment"]] = relationship(
        back_populates="group", cascade="all, delete-orphan", order_by="Assignment.id.desc()"
    )


class GroupMember(Base):
    """Členství uživatele ve třídě. `role` = "teacher" (vidí výsledky, spravuje třídu) | "student"."""

    __tablename__ = "group_members"
    __table_args__ = (UniqueConstraint("group_id", "user_id"),)  # do jedné třídy jen jednou

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    group: Mapped[Group] = relationship(back_populates="members")
    user: Mapped[User] = relationship()


class Assignment(Base):
    """Úkol pro třídu: učitel zadá své téma (podtémata, podklady, vstupní test) a termín.

    Žák po kliknutí na „Začít“ dostane vlastní kopii tématu (AssignmentStart). Smazáním původního
    tématu učitele nebo třídy se smaže i úkol (ON DELETE CASCADE), kopie žáků zůstanou žákům.
    """

    __tablename__ = "assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"), index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")  # pokyny od učitele
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # termín (nepovinný)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    group: Mapped[Group] = relationship(back_populates="assignments")
    subject: Mapped[Subject] = relationship()
    created_by: Mapped[User | None] = relationship()
    starts: Mapped[list["AssignmentStart"]] = relationship(
        back_populates="assignment", cascade="all, delete-orphan"
    )


class AssignmentStart(Base):
    """Žák začal úkol: `subject_id` = jeho vlastní kopie tématu. Smaže-li ji, úkol je zase nezačatý."""

    __tablename__ = "assignment_starts"
    __table_args__ = (UniqueConstraint("assignment_id", "user_id"),)  # každý žák jen jednou

    id: Mapped[int] = mapped_column(primary_key=True)
    assignment_id: Mapped[int] = mapped_column(ForeignKey("assignments.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    assignment: Mapped[Assignment] = relationship(back_populates="starts")
    subject: Mapped[Subject] = relationship()


class AiCall(Base):
    """Záznam o jednom volání AI. Slouží jen k počítání limitů (viz limits.py).

    Je to samostatná tabulka (ne nový sloupec u uživatele), protože nemáme migrace: create_all
    při startu doplní do existující databáze jen nové tabulky, nové sloupce ne.
    """

    __tablename__ = "ai_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UnlimitedAccess(Base):
    """Uživatel, kterému admin vypnul limity. Řádek existuje = bez limitů, smazání = limity zpět.

    Opět samostatná tabulka místo sloupce v `users` – kvůli tomu, že nemáme migrace.
    """

    __tablename__ = "unlimited_access"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    # kdo přístup přidělil (když se jeho účet smaže, přístup zůstane, jen bez autora)
    granted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PasswordReset(Base):
    """Žádost o nové heslo. Uživatel dostane e-mailem odkaz s tokenem, platí 1 hodinu a jen jednou.

    V databázi je jen SHA-256 otisk tokenu, ne token samotný – kdo by databázi ukradl,
    odkazy z ní nesestaví (stejný princip jako u hesel).
    """

    __tablename__ = "password_resets"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TokenReset(Base):
    """Od kdy platí přihlášení uživatele. Tokeny (JWT) vydané dřív server odmítne.

    JWT si server nepamatuje, takže ho nejde „smazat“. Po změně hesla proto uložíme čas
    `valid_after` a `deps.get_current_user` odmítne každý token se starším časem vydání (`iat`).
    Nová tabulka (ne nový sloupec v `users`), aby ji `create_all` přidal i do existující DB.
    """

    __tablename__ = "token_resets"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    valid_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
