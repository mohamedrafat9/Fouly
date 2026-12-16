"""Shared plumbing for the source-specific ingesters.

Every ingester follows the same rules:

* it never infers a term, a department or a code that its source does not prove;
* it records the exact source, retrieval time and (when the source exposes it)
  the source's own last-modified time;
* it is idempotent: re-running the same bytes creates nothing twice;
* it reports what it could not map instead of guessing.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from uniboot.academic.catalog import CourseSpec, normalize_arabic
from uniboot.academic.models import (
    AcademicTerm,
    Course,
    CourseAlias,
    CourseProgram,
    Document,
    DocumentScope,
    Institution,
    Program,
    ProgramReference,
)
from uniboot.core.config import get_settings


class SourceError(ValueError):
    """Raised when a source cannot be interpreted safely. Never swallowed."""


@dataclass
class SourceStats:
    documents_created: int = 0
    documents_superseded: int = 0
    institutions_created: int = 0
    programs_created: int = 0
    terms_created: int = 0
    courses_created: int = 0
    course_programs_created: int = 0
    aliases_created: int = 0
    sections_created: int = 0
    meetings_created: int = 0
    meetings_updated: int = 0
    assessments_created: int = 0
    assessments_updated: int = 0
    assessments_unchanged: int = 0
    assessments_rejected: int = 0
    assessments_unresolved: int = 0
    events_removed: int = 0
    rows_skipped: int = 0
    assembly_rows_skipped: int = 0
    deferred_events: int = 0
    warnings: list[str] = field(default_factory=list)
    review: list[dict[str, Any]] = field(default_factory=list)
    outcomes: list[dict[str, Any]] = field(default_factory=list)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def flag(self, code: str, message: str, **context: Any) -> None:
        self.review.append({"code": code, "message": message, **context})

    def record(self, outcome: str, **fields: Any) -> None:
        """Record exactly one primary outcome for an extracted occurrence."""
        self.outcomes.append({"outcome": outcome, **fields})

    def outcome_counts(self) -> dict[str, int]:
        counts = {
            "inserted": 0,
            "updated": 0,
            "unchanged": 0,
            "deferred": 0,
            "rejected": 0,
            "unresolved": 0,
        }
        for item in self.outcomes:
            counts[item["outcome"]] = counts.get(item["outcome"], 0) + 1
        return counts

    def reconciliation(self) -> dict[str, Any]:
        counts = self.outcome_counts()
        extracted = len(self.outcomes)
        accounted = sum(counts.values())
        persisted = counts["inserted"] + counts["updated"] + counts["unchanged"]
        return {
            **counts,
            "extracted": extracted,
            "persisted": persisted,
            "balanced": extracted == accounted,
            "equation": (
                f"{extracted} = {counts['inserted']} + {counts['updated']} + "
                f"{counts['unchanged']} + {counts['deferred']} + "
                f"{counts['rejected']} + {counts['unresolved']}"
            ),
        }

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(get_settings().database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            yield session
    finally:
        await engine.dispose()


async def register_document(
    session: AsyncSession,
    *,
    data: bytes,
    source_uri: str,
    source_type: str,
    document_type: str,
    title: str,
    institution: Institution | None,
    stats: SourceStats,
    retrieved_at: datetime | None = None,
    source_updated_at: datetime | None = None,
    version_label: str | None = None,
    metadata: dict[str, Any] | None = None,
    language: str | None = "ar",
    notes: str | None = None,
) -> tuple[Document, bool]:
    """Register a source snapshot, superseding the previous one if it changed."""
    digest = hashlib.sha256(data).hexdigest()
    existing = await session.scalar(
        select(Document).where(
            Document.content_hash == digest,
            Document.source_uri == source_uri,
            Document.document_type == document_type,
        )
    )
    if existing is not None:
        if not existing.is_current:
            stats.warn(
                f"content {digest[:12]} matches a superseded document; facts will cite the old row"
            )
        return existing, False

    previous = await session.scalar(
        select(Document)
        .where(
            Document.source_uri == source_uri,
            Document.document_type == document_type,
            Document.is_current.is_(True),
        )
        .order_by(Document.retrieved_at.desc().nullslast())
    )
    if previous is not None:
        previous.is_current = False
        previous.effective_to = date.today()
        stats.documents_superseded += 1

    document = Document(
        title=title,
        source_type=source_type,
        source_uri=source_uri,
        content_hash=digest,
        language=language,
        document_type=document_type,
        version_label=version_label,
        is_current=True,
        retrieved_at=retrieved_at or utcnow(),
        source_updated_at=source_updated_at,
        supersedes_document_id=previous.id if previous is not None else None,
        institution_id=institution.id if institution is not None else None,
        notes=notes,
        doc_metadata=metadata or {},
    )
    session.add(document)
    await session.flush()
    stats.documents_created += 1
    return document, True


async def ensure_institution(
    session: AsyncSession,
    *,
    code: str,
    name_ar: str,
    name_en: str | None = None,
    stats: SourceStats,
) -> Institution:
    institution = await session.scalar(select(Institution).where(Institution.code == code))
    if institution is None:
        institution = Institution(code=code, name_ar=name_ar, name_en=name_en)
        session.add(institution)
        await session.flush()
        stats.institutions_created += 1
    return institution


async def ensure_program(
    session: AsyncSession,
    *,
    code: str,
    name_ar: str,
    institution: Institution,
    stats: SourceStats,
    name_en: str | None = None,
) -> Program:
    """Return the program for (institution, code), creating it if absent.

    Program codes are scoped per institution: both institutions may run an `AI`
    program without colliding.
    """
    program = await session.scalar(
        select(Program).where(
            Program.code == code,
            Program.institution_id == institution.id,
        )
    )
    if program is None:
        # A legacy row for the same code with no institution can be adopted.
        program = await session.scalar(
            select(Program).where(Program.code == code, Program.institution_id.is_(None))
        )
        if program is not None:
            program.institution_id = institution.id
            return program
        program = Program(
            institution_id=institution.id,
            department_id=None,
            code=code,
            name_ar=name_ar,
            name_en=name_en,
        )
        session.add(program)
        await session.flush()
        stats.programs_created += 1
    return program


async def ensure_term(
    session: AsyncSession,
    *,
    name: str,
    academic_year: str | None,
    semester: str | None,
    is_current: bool,
    stats: SourceStats,
) -> AcademicTerm:
    term = await session.scalar(select(AcademicTerm).where(AcademicTerm.name == name))
    if term is None:
        term = AcademicTerm(
            name=name,
            academic_year=academic_year,
            semester=semester,
            is_current=False,
        )
        session.add(term)
        await session.flush()
        stats.terms_created += 1

    if is_current:
        # Clear the previous current term first: the database enforces a single
        # current term with a partial unique index, so the order matters.
        await session.execute(
            update(AcademicTerm)
            .where(AcademicTerm.id != term.id, AcademicTerm.is_current.is_(True))
            .values(is_current=False)
        )
        term.is_current = True
        await session.flush()
    return term


async def ensure_scope(
    session: AsyncSession,
    *,
    document: Document,
    program: Program | None = None,
    term: AcademicTerm | None = None,
    stats: SourceStats,
) -> None:
    program_id = program.id if program else None
    term_id = term.id if term else None

    query = select(DocumentScope).where(
        DocumentScope.document_id == document.id,
        DocumentScope.department_id.is_(None),
        DocumentScope.course_id.is_(None),
        (
            DocumentScope.program_id == program_id
            if program_id
            else DocumentScope.program_id.is_(None)
        ),
        DocumentScope.term_id == term_id if term_id else DocumentScope.term_id.is_(None),
    )
    if await session.scalar(query) is not None:
        return

    session.add(
        DocumentScope(
            document_id=document.id,
            program_id=program_id,
            term_id=term_id,
        )
    )
    await session.flush()


async def ensure_course(
    session: AsyncSession,
    *,
    spec: CourseSpec,
    source_title: str,
    document: Document,
    locator: str,
    stats: SourceStats,
    regulation_document: Document | None = None,
) -> tuple[Course, bool]:
    """Return (course, created) for a reviewed canonical course."""
    normalized = normalize_arabic(spec.title_ar)
    course = await session.scalar(select(Course).where(Course.title_normalized == normalized))
    created = False
    if course is None:
        course = Course(
            title_ar=spec.title_ar,
            title_en=spec.title_en,
            title_normalized=normalized,
            source_document_id=document.id,
            source_locator=locator,
        )
        session.add(course)
        await session.flush()
        stats.courses_created += 1
        created = True

    await apply_code(
        session,
        course=course,
        spec=spec,
        regulation_document=regulation_document,
        stats=stats,
    )
    await ensure_alias(
        session,
        course=course,
        source_title=source_title,
        document=document,
        locator=locator,
        stats=stats,
    )
    return course, created


async def apply_code(
    session: AsyncSession,
    *,
    course: Course,
    spec: CourseSpec,
    regulation_document: Document | None,
    stats: SourceStats,
) -> None:
    if spec.code is None:
        return
    if course.code == spec.code and course.code_status == "verified":
        return
    if regulation_document is None:
        stats.flag(
            "code_without_regulation",
            f"{spec.code} is approved but no regulation document was supplied; code not applied",
            course=spec.title_ar,
        )
        return
    if course.code is not None and course.code != spec.code:
        stats.warn(f"course {course.title_ar!r} already has code {course.code}; kept it")
        return
    course.code = spec.code
    course.code_status = "verified"
    course.code_source_document_id = regulation_document.id
    course.code_source_locator = spec.code_locator


async def ensure_alias(
    session: AsyncSession,
    *,
    course: Course,
    source_title: str,
    document: Document,
    locator: str,
    stats: SourceStats,
) -> None:
    alias_text = source_title.strip()
    normalized = normalize_arabic(alias_text)
    if not normalized or normalized == course.title_normalized:
        return
    existing = await session.scalar(
        select(CourseAlias).where(
            CourseAlias.course_id == course.id,
            CourseAlias.alias_normalized == normalized,
        )
    )
    if existing is not None:
        return
    session.add(
        CourseAlias(
            course_id=course.id,
            alias_text=alias_text,
            alias_normalized=normalized,
            source_document_id=document.id,
            source_locator=locator,
            approved=True,
            approved_at=utcnow(),
            notes="explicit mapping in uniboot.academic.catalog",
        )
    )
    await session.flush()
    stats.aliases_created += 1


async def ensure_course_program(
    session: AsyncSession,
    *,
    course: Course,
    program: Program,
    document: Document,
    locator: str,
    stats: SourceStats,
) -> None:
    link = await session.get(CourseProgram, (course.id, program.id))
    if link is None:
        session.add(
            CourseProgram(
                course_id=course.id,
                program_id=program.id,
                source_document_id=document.id,
                source_locator=locator,
            )
        )
        await session.flush()
        stats.course_programs_created += 1


async def ensure_program_reference(
    session: AsyncSession,
    *,
    program: Program,
    document: Document,
    relationship_type: str = "academic_reference",
    confirmation_status: str = "user_confirmed",
    confirmed_by: str = "user",
    notes: str,
    stats: SourceStats,
) -> ProgramReference:
    reference = await session.scalar(
        select(ProgramReference).where(
            ProgramReference.program_id == program.id,
            ProgramReference.document_id == document.id,
            ProgramReference.relationship_type == relationship_type,
        )
    )
    if reference is None:
        reference = ProgramReference(
            program_id=program.id,
            document_id=document.id,
            relationship_type=relationship_type,
            confirmation_status=confirmation_status,
            confirmed_by=confirmed_by,
            confirmed_at=utcnow(),
            notes=notes,
        )
        session.add(reference)
        await session.flush()
    return reference
