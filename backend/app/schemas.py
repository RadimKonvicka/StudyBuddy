"""Pydantic schémata – tvar dat, která API přijímá a vrací (a jejich validace)."""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=80)

    @field_validator("display_name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Jméno nesmí být prázdné.")
        return v


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ForgotIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=8, max_length=128)


class MessageOut(BaseModel):
    message: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    display_name: str
    xp: int
    streak: int
    longest_streak: int
    is_admin: bool = False  # frontend podle toho ukáže odkaz na /admin
    unlimited: bool = False


class AdminUserOut(BaseModel):
    """Řádek v přehledu uživatelů pro admina. Heslo (ani jeho hash) se nikdy neposílá."""

    id: int
    email: str
    display_name: str
    created_at: datetime
    xp: int
    streak: int
    subject_count: int
    ai_calls_today: int  # za posledních 24 hodin
    is_admin: bool
    unlimited: bool
    last_seen: datetime | None  # poslední požadavek od spuštění serveru
    online: bool  # aktivní v posledních 5 minutách


class UnlimitedIn(BaseModel):
    unlimited: bool


class UnlimitedEmailIn(BaseModel):
    email: EmailStr


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# --- Učení: témata, testy, výklad, kartičky -------------------------------------------------

class SubjectIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    level: str = Field(default="", max_length=300)
    skip_entry: bool = False  # student začíná od nuly – bez vstupního testu, rovnou výklad

    @field_validator("title", "level")
    @classmethod
    def _clean(cls, v: str) -> str:
        return v.strip()

    @field_validator("title")
    @classmethod
    def _title_not_empty(cls, v: str) -> str:
        if len(v) < 2:
            raise ValueError("Napiš téma alespoň dvěma znaky.")
        return v


class SubtopicOut(BaseModel):
    id: int
    name: str
    description: str
    mastery: int | None  # 0–100, None = ještě netestováno
    level: str | None  # "weak" | "mid" | "strong" | None
    has_lesson: bool
    cards: int


class QuizBrief(BaseModel):
    id: int
    kind: str  # "entry" | "practice"
    subtopic_name: str | None
    completed: bool
    score: int | None
    total: int
    created_at: datetime


class SubjectListItem(BaseModel):
    id: int
    title: str
    level: str
    created_at: datetime
    mastery: int | None  # průměr přes otestovaná podtémata
    entry_quiz_id: int | None
    entry_done: bool
    entry_skipped: bool = False  # téma bez vstupního testu (student začínal od nuly)
    subtopic_count: int
    from_materials: bool = False  # téma vzniklo z nahraných podkladů


class MaterialOut(BaseModel):
    id: int
    filename: str
    chars: int  # kolik znaků textu se ze souboru přečetlo


class MasteryPointOut(BaseModel):
    at: datetime
    mastery: int


class SubjectOut(SubjectListItem):
    subtopics: list[SubtopicOut]
    quizzes: list[QuizBrief]
    materials: list[MaterialOut] = []
    materials_truncated: bool = False  # podklady byly delší, než AI zvládne – část se nepoužila
    history: list[MasteryPointOut] = []  # zvládnutí tématu po každém testu (graf)


class DayStat(BaseModel):
    day: date
    xp: int
    quizzes: int
    cards: int


class StatsOut(BaseModel):
    """Pokrok uživatele za posledních `len(days)` dní (dny bez aktivity mají nuly)."""

    days: list[DayStat]
    xp: int
    active_days: int
    quizzes: int
    cards: int


class QuestionOut(BaseModel):
    id: int
    text: str
    options: list[str]
    subtopic_name: str


class QuestionResult(QuestionOut):
    chosen: int | None
    correct: int
    explanation: str
    is_correct: bool


class SubtopicScore(BaseModel):
    id: int
    name: str
    correct: int
    total: int
    before: int | None  # zvládnutí před testem (jen hned po odevzdání)
    mastery: int | None
    level: str | None


class QuizResultOut(BaseModel):
    score: int
    total: int
    xp_gained: int
    questions: list[QuestionResult]
    subtopics: list[SubtopicScore]
    user: UserOut | None = None


class QuizOut(BaseModel):
    id: int
    kind: str
    subject_id: int
    subject_title: str
    subtopic_id: int | None
    subtopic_name: str | None
    completed: bool
    questions: list[QuestionOut]  # bez správných odpovědí, dokud test není odevzdaný
    result: QuizResultOut | None


class SubmitIn(BaseModel):
    # {id otázky: index zvolené možnosti 0–3}; test má nejvýš pár desítek otázek
    answers: dict[int, int] = Field(max_length=100)


class FlashcardOut(BaseModel):
    id: int
    front: str
    back: str
    box: int


class PlanOut(BaseModel):
    """Tarif uživatele a kolik z něj dnes využil. U Premium jsou limity None (= bez omezení)."""

    premium: bool
    ai_used_today: int
    ai_limit_per_day: int | None
    asked_today: int
    ask_limit_per_day: int | None
    quiz_questions: int
    max_files: int | None
    max_upload_mb: int | None


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)

    @field_validator("question")
    @classmethod
    def _strip_question(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("napiš aspoň pár slov.")
        return v


class AskedOut(BaseModel):
    id: int
    question: str
    answer: str  # Markdown
    created_at: datetime


class LessonOut(BaseModel):
    subject_id: int
    subject_title: str
    subtopic: SubtopicOut
    from_materials: bool = False
    content: str | None  # None = výklad ještě nebyl vytvořen
    flashcards: list[FlashcardOut]
    asked: list[AskedOut] = []  # otázky studenta k výkladu a odpovědi AI


class ReviewCard(FlashcardOut):
    subject_title: str
    subtopic_name: str


class ReviewSubject(BaseModel):
    """Téma ve výběru u opakování – kolik kartiček z něj je dnes potřeba zopakovat."""
    id: int
    title: str
    due: int


class ReviewOut(BaseModel):
    cards: list[ReviewCard]
    due_total: int  # počet zaplých kartiček ve vybraných tématech
    subjects: list[ReviewSubject] = []  # všechna témata uživatele s počty (pro zaškrtávátka)


class ReviewIn(BaseModel):
    known: bool


class ReviewResult(BaseModel):
    box: int
    due_date: date
    xp_gained: int
    user: UserOut


class QuizCreated(BaseModel):
    quiz_id: int


# --- Třídy ----------------------------------------------------------------------------------

class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("nesmí být prázdný.")
        return v


class JoinIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)


class RoleIn(BaseModel):
    role: Literal["teacher", "student"]


class MemberBrief(BaseModel):
    user_id: int
    display_name: str


class GroupListItem(BaseModel):
    id: int
    name: str
    role: str  # moje role v této třídě: "teacher" | "student"
    teachers: list[MemberBrief]
    student_count: int
    join_code: str | None  # kód vidí jen učitelé


class StudentRow(BaseModel):
    """Řádek v učitelském přehledu třídy."""

    user_id: int
    display_name: str
    email: str
    joined_at: datetime
    xp: int
    streak: int
    last_active_date: date | None
    subject_count: int
    quizzes_done: int
    mastery: int | None  # průměr přes všechna otestovaná podtémata žáka


class AssignmentIn(BaseModel):
    subject_id: int
    note: str = Field(default="", max_length=300)
    due_date: date | None = None

    @field_validator("note")
    @classmethod
    def _strip_note(cls, v: str) -> str:
        return v.strip()


class AssignmentStudent(BaseModel):
    """Jak je na tom s úkolem jeden žák (pro učitele)."""

    user_id: int
    display_name: str
    status: Literal["new", "started", "done"]  # nezačal / rozpracováno / splněno
    mastery: int | None
    subject_id: int | None  # kopie tématu žáka


class AssignmentOut(BaseModel):
    id: int
    group_id: int
    group_name: str
    title: str
    note: str
    due_date: date | None
    created_at: datetime
    teacher_name: str | None
    subtopic_count: int
    from_materials: bool
    # pro žáka: jeho stav; pro učitele None
    my_status: Literal["new", "started", "done"] | None = None
    my_mastery: int | None = None
    my_subject_id: int | None = None
    # pro učitele: stav všech žáků třídy; pro žáka prázdné
    students: list[AssignmentStudent] = []
    done_count: int = 0
    started_count: int = 0


class AssignmentStarted(BaseModel):
    subject_id: int
    entry_quiz_id: int | None  # kam žáka poslat: vstupní test, nebo rovnou studijní plán


class GroupOut(GroupListItem):
    students: list[StudentRow]  # jen pro učitele, žák dostane prázdný seznam
    assignments: list[AssignmentOut] = []


class StudentDetail(StudentRow):
    group_id: int
    group_name: str
    subjects: list[SubjectOut]
