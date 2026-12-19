"""Úkoly pro třídu: učitel zadá třídě své téma, žáci ho začnou a učitel vidí, kdo ho splnil.

Učitel si téma nejdřív připraví sám (z názvu nebo ze svých podkladů) a pak ho zadá třídě. Když žák
úkol začne, dostane vlastní kopii tématu: podtémata, podklady a vstupní test. AI se při tom
nevolá – kopie je okamžitá a nespotřebuje kvótu. Výklady a procvičování si pak AI napíše každému
žákovi zvlášť podle toho, jak mu to jde (stejně jako u jeho vlastních témat).

Stav úkolu u žáka: „new“ (nezačal), „started“ (rozpracováno), „done“ (všechna podtémata
zvládnutá, tj. zvládnutí aspoň 80 %).
"""
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..access import get_membership, get_subject
from ..database import get_db
from ..deps import get_current_user
from ..models import Assignment, AssignmentStart, Group, GroupMember, Material, Question, Quiz, Subject, Subtopic, User
from ..progress import mastery_level
from ..schemas import AssignmentIn, AssignmentOut, AssignmentStarted, AssignmentStudent

router = APIRouter(tags=["Úkoly"])


def _progress(subject: Subject | None) -> tuple[str, int | None]:
    """(stav, průměrné zvládnutí) kopie tématu žáka. Bez kopie = úkol nezačatý."""
    if subject is None:
        return "new", None
    tested = [s.mastery for s in subject.subtopics if s.mastery is not None]
    mastery = round(sum(tested) / len(tested)) if tested else None
    done = bool(subject.subtopics) and all(mastery_level(s.mastery) == "strong" for s in subject.subtopics)
    return ("done" if done else "started"), mastery


def _starts(db: Session, assignments: list[Assignment]) -> dict[tuple[int, int], AssignmentStart]:
    """Všechna zahájení daných úkolů jedním dotazem: (id úkolu, id žáka) → záznam."""
    if not assignments:
        return {}
    rows = db.scalars(
        select(AssignmentStart).where(AssignmentStart.assignment_id.in_([a.id for a in assignments]))
    )
    return {(r.assignment_id, r.user_id): r for r in rows}


def _assignment_out(a: Assignment, me: GroupMember, starts: dict) -> AssignmentOut:
    out = AssignmentOut(
        id=a.id,
        group_id=a.group_id,
        group_name=a.group.name,
        title=a.subject.title,
        note=a.note,
        due_date=a.due_date,
        created_at=a.created_at,
        teacher_name=a.created_by.display_name if a.created_by else None,
        subtopic_count=len(a.subject.subtopics),
        from_materials=bool(a.subject.materials),
    )
    if me.role == "teacher":
        for m in a.group.members:
            if m.role != "student":
                continue
            start = starts.get((a.id, m.user_id))
            state, mastery = _progress(start.subject if start else None)
            out.students.append(
                AssignmentStudent(
                    user_id=m.user_id,
                    display_name=m.user.display_name,
                    status=state,
                    mastery=mastery,
                    subject_id=start.subject_id if start else None,
                )
            )
        # kdo je pozadu, nahoru – učitel hned vidí, komu připomenout úkol
        order = {"new": 0, "started": 1, "done": 2}
        out.students.sort(key=lambda s: (order[s.status], s.mastery or 0, s.display_name.lower()))
        out.done_count = sum(s.status == "done" for s in out.students)
        out.started_count = sum(s.status != "new" for s in out.students)
    else:
        start = starts.get((a.id, me.user_id))
        out.my_status, out.my_mastery = _progress(start.subject if start else None)
        out.my_subject_id = start.subject_id if start else None
    return out


def group_assignments(db: Session, group: Group, me: GroupMember) -> list[AssignmentOut]:
    """Úkoly třídy pro detail třídy (učitel se stavem žáků, žák se svým stavem)."""
    starts = _starts(db, group.assignments)
    return [_assignment_out(a, me, starts) for a in group.assignments]


def _get_assignment(db: Session, group: Group, assignment_id: int) -> Assignment:
    a = db.get(Assignment, assignment_id)
    if a is None or a.group_id != group.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Úkol neexistuje.")
    return a


def copy_subject(db: Session, source: Subject, user_id: int) -> Subject:
    """Kopie tématu pro žáka: podklady, podtémata a nevyplněný vstupní test. Bez výkladů a kartiček –
    ty si AI napíše každému žákovi podle jeho úrovně."""
    copy = Subject(user_id=user_id, title=source.title, level=source.level)
    copy.materials = [Material(filename=m.filename, text=m.text) for m in source.materials]
    new_sub = {}
    for s in source.subtopics:
        new_sub[s.id] = Subtopic(position=s.position, name=s.name, description=s.description)
    copy.subtopics = list(new_sub.values())
    entry = next((q for q in source.quizzes if q.kind == "entry"), None)
    if entry:
        quiz = Quiz(kind="entry")
        quiz.questions = [
            Question(
                position=q.position,
                subtopic=new_sub[q.subtopic_id],
                text=q.text,
                options=list(q.options),
                correct=q.correct,
                explanation=q.explanation,
            )
            for q in entry.questions
        ]
        copy.quizzes = [quiz]
    db.add(copy)
    return copy


# --- Učitel ---------------------------------------------------------------------------------

@router.post("/api/groups/{group_id}/assignments", response_model=AssignmentOut, status_code=201)
def create_assignment(
    group_id: int, body: AssignmentIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Učitel zadá třídě jedno ze svých témat."""
    me = get_membership(db, group_id, user, teacher=True)
    subject = get_subject(db, body.subject_id, user)  # jen vlastní téma, cizí → 404
    if any(a.subject_id == subject.id for a in me.group.assignments):
        raise HTTPException(status.HTTP_409_CONFLICT, "Tohle téma už má třída zadané.")
    a = Assignment(subject=subject, created_by_id=user.id, note=body.note, due_date=body.due_date)
    me.group.assignments.append(a)
    db.commit()
    return _assignment_out(a, me, {})


@router.delete("/api/groups/{group_id}/assignments/{assignment_id}", status_code=204)
def delete_assignment(
    group_id: int, assignment_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Zrušení úkolu. Kopie témat, které už žáci začali, jim zůstanou i s výsledky."""
    me = get_membership(db, group_id, user, teacher=True)
    db.delete(_get_assignment(db, me.group, assignment_id))
    db.commit()
    return Response(status_code=204)


# --- Žák ------------------------------------------------------------------------------------

@router.post("/api/groups/{group_id}/assignments/{assignment_id}/start", response_model=AssignmentStarted)
def start_assignment(
    group_id: int, assignment_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Žák začne úkol – dostane kopii tématu. Když ji už má, vrátí tu stávající (nic nezdvojí).

    Limit počtu témat se tu nekontroluje: kopie nevolá AI a každý úkol jde začít jen jednou.
    """
    me = get_membership(db, group_id, user)
    if me.role != "student":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Úkol plní žáci. Jako učitel máš téma ve svých tématech.")
    a = _get_assignment(db, me.group, assignment_id)
    start = db.scalar(
        select(AssignmentStart).where(AssignmentStart.assignment_id == a.id, AssignmentStart.user_id == user.id)
    )
    if start is None:
        start = AssignmentStart(assignment=a, user_id=user.id, subject=copy_subject(db, a.subject, user.id))
        db.add(start)
        try:
            db.commit()
        except IntegrityError:
            # Souběžný požadavek (dvojklik) už kopii vytvořil – naši zahodíme a vrátíme tu jeho.
            db.rollback()
            start = db.scalar(
                select(AssignmentStart).where(AssignmentStart.assignment_id == a.id, AssignmentStart.user_id == user.id)
            )
    entry = next((q for q in start.subject.quizzes if q.kind == "entry"), None)
    return AssignmentStarted(
        subject_id=start.subject_id,
        entry_quiz_id=entry.id if entry and entry.completed_at is None else None,
    )


@router.get("/api/assignments", response_model=list[AssignmentOut])
def my_assignments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Úkoly ze všech tříd, kde je uživatel žák – na přehled. Nesplněné nahoře, podle termínu."""
    members = db.scalars(
        select(GroupMember).where(GroupMember.user_id == user.id, GroupMember.role == "student")
    ).all()
    out = []
    for m in members:
        out += group_assignments(db, m.group, m)
    far = "9999-12-31"
    out.sort(key=lambda a: (a.my_status == "done", str(a.due_date or far), -a.id))
    return out
