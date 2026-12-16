"""Structured academic queries.

Exam dates, project discussions and timetable slots are answered from SQL, never
from vector similarity. Each row keeps its source document and locator so the
answer can cite it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.academic.catalog import (
    ALIAS_INDEX,
    SPEC_BY_SLUG,
    normalize_arabic,
    resolve_codes_in_text,
)
from uniboot.academic.models import (
    AcademicTerm,
    Assessment,
    Course,
    Document,
    Section,
    SectionMeeting,
)

ASSESSMENT_CUES = (
    "امتحان",
    "امتحانات",
    "فاينل",
    "نهائي",
    "مشروع",
    "مشاريع",
    "مناقشة",
    "مناقشه",
    "موعد",
    "مواعيد",
    "deadline",
    "exam",
    "project",
)
TIMETABLE_CUES = (
    "جدول",
    "محاضرة",
    "محاضرات",
    "معمل",
    "معامل",
    "سكشن",
    "سكاشن",
    "قاعة",
    "مدرج",
    "يوم",
    "توقيت",
    "ميعاد",
    "lecture",
    "lab",
    "timetable",
    "schedule",
)
COURSE_CUES = ("مقرر", "مقررات", "مادة", "مواد", "كود", "courses", "code", "codes")
DOCUMENT_CUES = (
    "لائحة",
    "سياسة",
    "وثيقة",
    "مستند",
    "ملف",
    "ملخص",
    "لخص",
    "تفاصيل",
    "شروط",
    "انسحاب",
    "الانسحاب",
    "سحب",
    "regulation",
    "policy",
    "document",
    "withdraw",
    "withdrawal",
    "drop",
)


EXAM_FOCUS_CUES = ("امتحان", "امتحانات", "فاينل", "نهائي", "exam", "final")
PROJECT_FOCUS_CUES = ("مشروع", "مشاريع", "مناقشة", "مناقشه", "project")
PROJECT_SUBMISSION_CUES = ("تسليم", "deadline", "submission", "submit")


def _has(query: str, cues: tuple[str, ...]) -> bool:
    lowered = query.lower()
    return any(cue in lowered for cue in cues)


def assessment_focus(query: str) -> str | None:
    """The kind of academic event the wording explicitly asks about."""
    if _has(query, PROJECT_SUBMISSION_CUES):
        return "project_deadline"
    if _has(query, PROJECT_FOCUS_CUES):
        return "project"
    if _has(query, EXAM_FOCUS_CUES):
        return "exam"
    return None


def _course_label(spec) -> str:
    return f"{spec.title_ar} ({spec.code})" if spec.code else spec.title_ar


def missing_assessment_note(
    *,
    query: str,
    spec,
    total_in_term: int,
    submission_events: int,
) -> str:
    """Explain why no assessment rows matched, without inventing a date.

    The note distinguishes a recognized course from a missing timeline source,
    so a genuine data gap never becomes an unrelated clarification question.
    """
    focus = assessment_focus(query)
    recognized = f"تم التعرف على المقرر {_course_label(spec)}، لكن " if spec is not None else ""

    if focus == "project_deadline" and submission_events == 0:
        if total_in_term == 0:
            return (
                recognized
                + "لا يتوفر حاليًا موعد لتسليم المشروع في المصادر المفهرسة. "
                + "كما أن الفهرس الحالي لا يحتوي على جدول امتحانات أو مشاريع لهذا الفصل؛ "
                + "يبدو أن ملف جدول الامتحانات والمشاريع لم يُستورد بعد."
            )
        return (
            recognized
            + "لا يتوفر موعد لتسليم المشروع في المصادر المفهرسة. "
            + "المصدر المفهرس يذكر مناقشات المشاريع ولم يذكر مواعيد تسليمها."
        )

    if total_in_term == 0:
        limitation = (
            "لا يحتوي الفهرس الحالي على جدول امتحانات أو مشاريع لهذا الفصل؛ "
            "يبدو أن ملف جدول الامتحانات والمشاريع لم يُستورد بعد."
        )
        if spec is not None:
            return recognized + "لا توجد مواعيد محفوظة له في المصادر الحالية. " + limitation
        if focus == "project":
            return "لا تتوفر حاليًا مواعيد مناقشة المشاريع في المصادر المفهرسة. " + limitation
        return "لا تتوفر حاليًا مواعيد الامتحانات في المصادر المفهرسة. " + limitation

    if spec is not None:
        return recognized + "لا يوجد موعد امتحان أو مشروع محفوظ له في المصادر المفهرسة حاليًا."
    if focus == "project":
        return "لا توجد مواعيد مشاريع مطابقة في المصادر المفهرسة حاليًا."
    return "لا توجد مواعيد مطابقة في المصادر المفهرسة حاليًا."


def detect_structured_intent(query: str) -> str | None:
    if _has(query, ASSESSMENT_CUES):
        return "assessments"
    if _has(query, TIMETABLE_CUES):
        return "timetable"
    if _has(query, COURSE_CUES):
        return "courses"
    return None


def mentions_documents(query: str) -> bool:
    return _has(query, DOCUMENT_CUES)


@dataclass
class StructuredAnswer:
    kind: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    note: str | None = None

    @property
    def empty(self) -> bool:
        return not self.rows


def _alias_in_query(alias: str, normalized: str) -> bool:
    """Whole-token match for Latin aliases; substring for Arabic."""
    if not alias:
        return False
    if alias.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", normalized) is not None
    return alias in normalized


def _resolve_query_course(query: str):
    """The catalog course named by an approved code or alias in a question.

    An approved code is the strongest identifier: `AI414` is a whole-token
    match, never a substring of `AI441`. Equal-length alias matches for
    different courses are ambiguous and return None rather than guessing.
    """
    normalized = normalize_arabic(query)
    if not normalized:
        return None
    coded = resolve_codes_in_text(query)
    if len(coded) == 1:
        return coded[0]
    if len(coded) > 1:
        # Two different approved codes: do not silently pick one.
        return None
    matches: list[tuple[int, object]] = []
    for alias, spec in ALIAS_INDEX.items():
        if _alias_in_query(alias, normalized):
            matches.append((len(alias), spec))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0], reverse=True)
    best_length, best_spec = matches[0]
    for length, spec in matches[1:]:
        if length == best_length and spec.slug != best_spec.slug:
            return None
    return best_spec


def _spec_slug(query: str, explicit_slug: str | None) -> str | None:
    if explicit_slug:
        return explicit_slug if explicit_slug in SPEC_BY_SLUG else None
    spec = _resolve_query_course(query)
    return spec.slug if spec else None


def _course_condition(spec):
    """Match a catalog course by its canonical title or (if approved) its code.

    The code branch is only added when the catalog actually has a code: comparing
    `Course.code == None` would otherwise match every unverified course.
    """
    condition = Course.title_normalized == normalize_arabic(spec.title_ar)
    if spec.code:
        condition = condition | (Course.code == spec.code)
    return condition


async def _current_term(session: AsyncSession) -> AcademicTerm | None:
    term = await session.scalar(select(AcademicTerm).where(AcademicTerm.is_current.is_(True)))
    if term is not None:
        return term
    return await session.scalar(
        select(AcademicTerm).order_by(AcademicTerm.created_at.desc()).limit(1)
    )


async def assessments_for_query(
    session: AsyncSession,
    *,
    query: str,
    course_slug: str | None = None,
) -> StructuredAnswer:
    slug = _spec_slug(query, course_slug)
    term = await _current_term(session)
    statement = (
        select(Assessment, Course, Document)
        .join(Course, Assessment.course_id == Course.id)
        .outerjoin(Document, Assessment.source_document_id == Document.id)
        .where(Assessment.source_state == "present")
        .order_by(Assessment.held_on.nulls_last(), Assessment.event_key, Assessment.sequence)
    )
    if term is not None:
        statement = statement.where(Assessment.term_id == term.id)
    spec = SPEC_BY_SLUG[slug] if slug else None
    if spec is not None:
        statement = statement.where(_course_condition(spec))

    # A question about an exam should not return project discussions, and a
    # project-deadline question must not be answered with exam dates.
    focus = assessment_focus(query)
    if focus == "project_deadline":
        statement = statement.where(Assessment.kind == "project_deadline")
    elif focus == "project":
        statement = statement.where(
            Assessment.kind.in_(("project_discussion", "project_deadline"))
        )
    elif focus == "exam":
        statement = statement.where(Assessment.kind == "exam")

    rows = (await session.execute(statement)).all()
    if not rows:
        scope = [Assessment.source_state == "present"]
        if term is not None:
            scope.append(Assessment.term_id == term.id)
        total_in_term = await session.scalar(
            select(func.count()).select_from(Assessment).where(*scope)
        )
        submission_events = await session.scalar(
            select(func.count())
            .select_from(Assessment)
            .where(*scope, Assessment.kind == "project_deadline")
        )
        return StructuredAnswer(
            kind="assessments",
            note=missing_assessment_note(
                query=query,
                spec=spec,
                total_in_term=total_in_term or 0,
                submission_events=submission_events or 0,
            ),
        )

    items: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    for assessment, course, document in rows:
        items.append(
            {
                "occurrence_id": f"{assessment.event_key}#{assessment.sequence}",
                "course": course.title_ar,
                "code": course.code,
                "kind": assessment.kind,
                "title": assessment.title,
                "held_on": assessment.held_on.isoformat() if assessment.held_on else None,
                "starts_at": assessment.starts_at.isoformat(timespec="minutes")
                if assessment.starts_at
                else None,
                "ends_at": assessment.ends_at.isoformat(timespec="minutes")
                if assessment.ends_at
                else None,
                "verification_status": assessment.verification_status,
                "date_basis": assessment.date_basis,
                "review_reason": assessment.review_reason,
                "source_locator": assessment.source_locator,
                "source_document_id": str(assessment.source_document_id)
                if assessment.source_document_id
                else None,
                "source_uri": document.source_uri if document else None,
            }
        )
        if document is not None:
            citations.append(
                {
                    "kind": "structured",
                    "document_id": str(document.id),
                    "title": document.title,
                    "source_uri": document.source_uri,
                    "locator": assessment.source_locator,
                    "verification_status": assessment.verification_status,
                    "occurrence_id": f"{assessment.event_key}#{assessment.sequence}",
                    "quote": (assessment.source_quote or "")[:400],
                }
            )
    return StructuredAnswer(kind="assessments", rows=items, citations=citations)


WEEKDAY_ORDER = {
    "السبت": 0,
    "الأحد": 1,
    "الاثنين": 2,
    "الثلاثاء": 3,
    "الأربعاء": 4,
    "الخميس": 5,
    "الجمعة": 6,
}
LAB_CUES = ("معمل", "معامل", "سكشن", "سكاشن", "lab")
LECTURE_CUES = ("محاضرة", "محاضرات", "نظري", "lecture", "theory")


def _meeting_kind(query: str) -> str | None:
    """Filter the timetable only when the question clearly asks for one kind."""
    lowered = query.lower()
    wants_lab = any(cue in lowered for cue in LAB_CUES)
    wants_lecture = any(cue in lowered for cue in LECTURE_CUES)
    if wants_lab and not wants_lecture:
        return "lab"
    if wants_lecture and not wants_lab:
        return "lecture"
    return None


async def timetable_for_query(
    session: AsyncSession,
    *,
    query: str,
    course_slug: str | None = None,
    day: str | None = None,
) -> StructuredAnswer:
    slug = _spec_slug(query, course_slug)
    statement = (
        select(SectionMeeting, Section, Course, Document)
        .join(Section, SectionMeeting.section_id == Section.id)
        .join(Course, Section.course_id == Course.id)
        .outerjoin(Document, SectionMeeting.source_document_id == Document.id)
        .order_by(SectionMeeting.day_of_week, SectionMeeting.start_time)
    )
    if slug:
        spec = SPEC_BY_SLUG[slug]
        statement = statement.where(_course_condition(spec))
    if day:
        statement = statement.where(SectionMeeting.day_of_week == day)
    kind = _meeting_kind(query)
    if kind:
        statement = statement.where(SectionMeeting.kind == kind)

    rows = (await session.execute(statement)).all()
    if not rows:
        return StructuredAnswer(kind="timetable", note="لا توجد محاضرات أو معامل مطابقة في الجدول.")

    items: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for meeting, section, course, document in rows:
        items.append(
            {
                "course": course.title_ar,
                "code": course.code,
                "kind": meeting.kind,
                "day_of_week": meeting.day_of_week,
                "start_time": meeting.start_time.isoformat(timespec="minutes"),
                "end_time": meeting.end_time.isoformat(timespec="minutes"),
                "room": meeting.room,
                "section_no": section.section_no,
                "source_locator": meeting.source_locator,
            }
        )
        if document is not None and str(document.id) not in seen:
            seen.add(str(document.id))
            citations.append(
                {
                    "kind": "structured",
                    "document_id": str(document.id),
                    "title": document.title,
                    "source_uri": document.source_uri,
                    "locator": meeting.source_locator,
                    "quote": None,
                }
            )
    items.sort(
        key=lambda row: (
            WEEKDAY_ORDER.get(row["day_of_week"], 9),
            row["start_time"],
        )
    )
    return StructuredAnswer(kind="timetable", rows=items, citations=citations)


async def courses_for_query(session: AsyncSession, *, query: str) -> StructuredAnswer:
    slug = _spec_slug(query, None)
    statement = (
        select(Course, Document)
        .outerjoin(Document, Course.code_source_document_id == Document.id)
        .order_by(Course.title_ar)
    )
    if slug:
        spec = SPEC_BY_SLUG[slug]
        statement = statement.where(_course_condition(spec))
    rows = list((await session.execute(statement)).all())
    if not rows:
        return StructuredAnswer(kind="courses", note="لا يوجد مقرر مطابق في الكتالوج المحفوظ.")
    items: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for course, document in rows:
        items.append(
            {
                "title": course.title_ar,
                "title_en": course.title_en,
                "code": course.code,
                "code_status": course.code_status,
                "credits": course.credits,
                "owner_program_id": str(course.owner_program_id)
                if course.owner_program_id
                else None,
            }
        )
        if document is not None and str(document.id) not in seen:
            seen.add(str(document.id))
            citations.append(
                {
                    "kind": "structured",
                    "document_id": str(document.id),
                    "title": document.title,
                    "source_uri": document.source_uri,
                    "locator": course.code_source_locator,
                    "quote": None,
                }
            )
    return StructuredAnswer(kind="courses", rows=items, citations=citations)


async def structured_answer(
    session: AsyncSession,
    *,
    query: str,
    intent: str,
    course_slug: str | None = None,
) -> StructuredAnswer:
    if intent == "assessments":
        return await assessments_for_query(session, query=query, course_slug=course_slug)
    if intent == "timetable":
        return await timetable_for_query(session, query=query, course_slug=course_slug)
    if intent == "courses":
        return await courses_for_query(session, query=query)
    return StructuredAnswer(kind=intent, note="نوع السؤال غير مدعوم.")


def next_occurrence(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The earliest dated row on or after today, for a direct answer."""
    today: date = date.today()
    dated = []
    for row in rows:
        if not row.get("held_on"):
            continue
        try:
            moment = date.fromisoformat(row["held_on"])
        except ValueError:
            continue
        if moment >= today:
            dated.append(row)
    return dated[0] if dated else None
