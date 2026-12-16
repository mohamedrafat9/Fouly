"""Academic domain models.

Design notes (see docs/academic-data.md):

* `institutions` separate the issuing body of a source from the institution it
  is applied at. The Assiut University AI regulation is an academic reference
  for the Assiut Ahliya University AI program; the regulation is never
  re-attributed to Ahliya.
* `departments` and `programs` are distinct. `programs.department_id` is
  nullable because a timetable source can name programs without naming their
  departments; no department is invented.
* `courses` are catalog entities. A code is only set when a regulation page and
  a reviewed mapping prove it (`code_status='verified'`). Title-only sources
  leave the code NULL.
* `course_programs` models a shared course taught to several programs without
  duplicating the course row.
* `course_aliases` records reviewed spelling variants from a source to a
  canonical course. Matching is explicit; there is no fuzzy auto-merge.
* `study_plan_entries` describe the curriculum (program + level + semester).
  `sections` + `section_meetings` describe what is actually offered in a term.
* `assessments` carry an explicit `verification_status`
  (`confirmed`/`tentative`/`unscheduled`/`needs_review`), the `date_basis` that
  explains any derived year, and the exact `source_quote`. An ambiguous date is
  never silently stored as a confirmed date.
* `documents` is the provenance record for every source. `document_scopes` says
  what a document applies to (department, program, course, term), so
  regulations, announcements, project instructions and lecture material all fit
  without a new table per category.
* Every structured record links back to `documents`, which carries provenance,
  effective dates, retrieval/source timestamps and a content hash.
"""

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from uniboot.db.base import Base

ASSESSMENT_KINDS = ("exam", "quiz", "project_discussion", "project_deadline", "other")
VERIFICATION_STATUSES = ("confirmed", "tentative", "unscheduled", "needs_review")
DATE_BASES = ("explicit", "derived_from_term", "derived_from_weekday", "unknown")
# Reconciliation state of an assessment against its source. This is not a
# verification status: an event can stay `confirmed` while the latest source
# snapshot no longer mentions it.
SOURCE_STATES = ("present", "source_removed", "superseded", "unmatched")
# Who set `verification_status`. A source statement must never silently
# downgrade a status the user or a reviewer confirmed.
VERIFICATION_SOURCES = ("source_statement", "user_confirmed", "reviewer")
CODE_STATUSES = ("unverified", "verified", "rejected")
RELATIONSHIP_TYPES = ("academic_reference", "supersedes", "derived_from")
MEETING_KINDS = ("lecture", "section", "lab", "tutorial", "other")
REQUIREMENT_TYPES = (
    "university",
    "faculty",
    "specialization",
    "elective",
    "project",
    "training",
)
SEMESTERS = ("fall", "spring", "summer")


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class Institution(TimestampMixin, Base):
    """An issuing or operating institution.

    Kept separate from `Department` because the academic reference (Assiut
    University) and the institution that applies it (Assiut Ahliya University)
    must never be conflated in provenance or in answers.
    """

    __tablename__ = "institutions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    name_ar: Mapped[str] = mapped_column(String(255), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(Text)


class Department(TimestampMixin, Base):
    __tablename__ = "departments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("institutions.id", ondelete="RESTRICT")
    )
    code: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    name_ar: Mapped[str] = mapped_column(String(255), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(255))

    programs: Mapped[list["Program"]] = relationship(back_populates="department")


class Document(TimestampMixin, Base):
    """A source file or page, structured or unstructured.

    RAG chunking is intentionally not modelled yet; Phase 2 will add chunks and
    point them at this row. Keeping provenance in one place means structured
    facts and later answers can both cite the same source.
    """

    __tablename__ = "documents"
    __table_args__ = (
        # Identical bytes at two different URIs are two source records, so the
        # content hash is scoped by source URI and document type.
        UniqueConstraint(
            "content_hash",
            "source_uri",
            "document_type",
            name="uq_documents_content_hash_source",
        ),
        Index("ix_documents_source_uri_type", "source_uri", "document_type"),
        Index("ix_documents_content_hash", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("institutions.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str | None] = mapped_column(String(8))
    document_type: Mapped[str | None] = mapped_column(String(32))
    version_label: Mapped[str | None] = mapped_column(String(64))
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    # When the source itself was last modified, if the source exposes it.
    # `retrieved_at` is when we fetched it; they are deliberately separate.
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retrieved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    supersedes_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(Text)
    doc_metadata: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class DocumentScope(Base):
    """What a document applies to.

    A regulation applies to a program, an announcement to a department, lecture
    notes or project instructions to a course (optionally in one term). Scopes
    are rows rather than columns so a document can cover several entities
    without schema changes, and so no circular foreign keys are needed between
    `documents` and the entities that cite it.
    """

    __tablename__ = "document_scopes"
    __table_args__ = (
        CheckConstraint(
            "department_id IS NOT NULL OR program_id IS NOT NULL "
            "OR course_id IS NOT NULL OR term_id IS NOT NULL",
            name="has_scope",
        ),
        UniqueConstraint(
            "document_id",
            "department_id",
            "program_id",
            "course_id",
            "term_id",
            name="uq_document_scopes_target",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_document_scopes_course_id", "course_id"),
        Index("ix_document_scopes_department_id", "department_id"),
        Index("ix_document_scopes_program_id", "program_id"),
        Index("ix_document_scopes_term_id", "term_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("departments.id", ondelete="CASCADE")
    )
    program_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="CASCADE")
    )
    course_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE")
    )
    term_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("academic_terms.id", ondelete="CASCADE")
    )

    document: Mapped["Document"] = relationship()


class Program(TimestampMixin, Base):
    __tablename__ = "programs"
    __table_args__ = (
        # A program code is only unique within its institution. Both
        # institutions can legitimately run an `AI` program.
        UniqueConstraint(
            "institution_id",
            "code",
            name="uq_programs_institution_code",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    institution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("institutions.id", ondelete="RESTRICT")
    )
    # Nullable: the timetable names programs but not their departments, and we
    # do not copy another institution's department structure onto them.
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("departments.id", ondelete="RESTRICT")
    )
    code: Mapped[str] = mapped_column(String(24), nullable=False)
    name_ar: Mapped[str] = mapped_column(String(255), nullable=False)
    name_en: Mapped[str | None] = mapped_column(String(255))
    degree: Mapped[str | None] = mapped_column(String(64))
    regulation_year: Mapped[int | None] = mapped_column(SmallInteger)
    total_credit_hours: Mapped[int | None] = mapped_column(SmallInteger)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    department: Mapped["Department | None"] = relationship(back_populates="programs")
    study_plan_entries: Mapped[list["StudyPlanEntry"]] = relationship(
        back_populates="program", cascade="all, delete-orphan"
    )


class ProgramReference(TimestampMixin, Base):
    """A reviewed relationship between a program and a document.

    Used for the user-confirmed fact that the Assiut Ahliya AI program uses the
    Assiut University AI regulation as its academic reference. The relationship
    is explicit and attributable; it never changes the document's issuer.
    """

    __tablename__ = "program_references"
    __table_args__ = (
        CheckConstraint(
            "relationship_type IN ('academic_reference', 'supersedes', 'derived_from')",
            name="relationship_type_valid",
        ),
        CheckConstraint(
            "confirmation_status IN ('user_confirmed', 'pending_review', 'rejected')",
            name="confirmation_status_valid",
        ),
        UniqueConstraint(
            "program_id", "document_id", "relationship_type", name="uq_program_reference"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    program_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    relationship_type: Mapped[str] = mapped_column(String(32), nullable=False)
    confirmation_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending_review", server_default="pending_review"
    )
    confirmed_by: Mapped[str | None] = mapped_column(String(64))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)

    program: Mapped["Program"] = relationship()
    document: Mapped["Document"] = relationship()


class Course(TimestampMixin, Base):
    __tablename__ = "courses"
    __table_args__ = (
        CheckConstraint(
            "category IS NULL OR category IN "
            "('university', 'faculty', 'specialization', 'elective', 'project', 'training')",
            name="category_valid",
        ),
        CheckConstraint(
            "code_status IN ('unverified', 'verified', 'rejected')", name="code_status_valid"
        ),
        CheckConstraint(
            "code_status <> 'verified' OR code IS NOT NULL", name="verified_requires_code"
        ),
        Index("ix_courses_owner_program_id", "owner_program_id"),
        # One canonical codeless course per normalized title. This matches the
        # application's catalog resolution; program sharing is modelled through
        # `course_programs`, not by duplicating the course.
        Index(
            "uq_courses_title_without_code",
            "title_normalized",
            unique=True,
            postgresql_where=text("code IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    code: Mapped[str | None] = mapped_column(String(32), unique=True)
    owner_program_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="SET NULL")
    )
    title_ar: Mapped[str] = mapped_column(String(255), nullable=False)
    title_en: Mapped[str | None] = mapped_column(String(255))
    title_normalized: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    credits: Mapped[int | None] = mapped_column(SmallInteger)
    lecture_hours: Mapped[int | None] = mapped_column(SmallInteger)
    lab_hours: Mapped[int | None] = mapped_column(SmallInteger)
    tutorial_hours: Mapped[int | None] = mapped_column(SmallInteger)
    practical_hours: Mapped[int | None] = mapped_column(SmallInteger)
    category: Mapped[str | None] = mapped_column(String(24))
    prerequisite_text: Mapped[str | None] = mapped_column(Text)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))
    code_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unverified", server_default="unverified"
    )
    code_source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    code_source_locator: Mapped[str | None] = mapped_column(String(120))

    owner_program: Mapped["Program | None"] = relationship()
    study_plan_entries: Mapped[list["StudyPlanEntry"]] = relationship(back_populates="course")
    prerequisites: Mapped[list["CoursePrerequisite"]] = relationship(
        foreign_keys="CoursePrerequisite.course_id",
        cascade="all, delete-orphan",
    )


class CourseProgram(TimestampMixin, Base):
    """A course offered by a program.

    Keeps one canonical `courses` row for a subject taught to several programs
    instead of duplicating it per program.
    """

    __tablename__ = "course_programs"

    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True
    )
    program_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="CASCADE"), primary_key=True
    )
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    course: Mapped["Course"] = relationship()
    program: Mapped["Program"] = relationship()


class CoursePrerequisite(Base):
    __tablename__ = "course_prerequisites"
    __table_args__ = (
        CheckConstraint("kind IN ('prerequisite', 'corequisite')", name="kind_valid"),
        CheckConstraint("course_id <> prerequisite_course_id", name="not_self"),
    )

    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True
    )
    prerequisite_course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="prerequisite", server_default="prerequisite"
    )
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))


class CourseAlias(TimestampMixin, Base):
    """A reviewed source spelling that resolves to one canonical course."""

    __tablename__ = "course_aliases"
    __table_args__ = (
        # One normalized spelling must resolve to exactly one course: the same
        # rule the Python catalog enforces at import time.
        UniqueConstraint("alias_normalized", name="uq_course_aliases_alias_normalized"),
        Index("ix_course_aliases_alias_normalized", "alias_normalized"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    alias_text: Mapped[str] = mapped_column(String(255), nullable=False)
    alias_normalized: Mapped[str] = mapped_column(String(255), nullable=False)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))
    approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)

    course: Mapped["Course"] = relationship()


class AcademicTerm(TimestampMixin, Base):
    __tablename__ = "academic_terms"
    __table_args__ = (
        CheckConstraint("semester IN ('fall', 'spring', 'summer')", name="semester_valid"),
        CheckConstraint(
            "starts_on IS NULL OR ends_on IS NULL OR ends_on >= starts_on",
            name="date_range_ordered",
        ),
        UniqueConstraint("name", name="uq_academic_terms_name"),
        # At most one current term, enforced by the database rather than only by
        # application code.
        Index(
            "uq_academic_terms_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    academic_year: Mapped[str | None] = mapped_column(String(16))
    semester: Mapped[str | None] = mapped_column(String(16))
    starts_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )


class StudyPlanEntry(TimestampMixin, Base):
    """One curriculum slot: a required course or an elective placeholder."""

    __tablename__ = "study_plan_entries"
    __table_args__ = (
        CheckConstraint("level > 0", name="level_valid"),
        CheckConstraint("semester IN ('fall', 'spring', 'summer')", name="semester_valid"),
        CheckConstraint(
            "requirement_type IN "
            "('university', 'faculty', 'specialization', 'elective', 'project', 'training')",
            name="requirement_type_valid",
        ),
        CheckConstraint(
            "course_id IS NOT NULL OR placeholder_label IS NOT NULL",
            name="course_or_placeholder",
        ),
        UniqueConstraint(
            "program_id", "level", "semester", "sort_order", name="uq_study_plan_slot"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    program_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    semester: Mapped[str] = mapped_column(String(16), nullable=False)
    course_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="SET NULL")
    )
    placeholder_label: Mapped[str | None] = mapped_column(String(255))
    credits: Mapped[int | None] = mapped_column(SmallInteger)
    requirement_type: Mapped[str] = mapped_column(String(24), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    program: Mapped["Program"] = relationship(back_populates="study_plan_entries")
    course: Mapped["Course | None"] = relationship(back_populates="study_plan_entries")


class Section(TimestampMixin, Base):
    """An offered section of a course in a specific academic term."""

    __tablename__ = "sections"
    __table_args__ = (
        UniqueConstraint("course_id", "term_id", "section_no", name="uq_sections_offering"),
        Index("ix_sections_term_id", "term_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("academic_terms.id", ondelete="CASCADE"), nullable=False
    )
    program_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("programs.id", ondelete="SET NULL")
    )
    # Printed number as it appears in the source ("4").
    raw_section_no: Mapped[str | None] = mapped_column(String(16))
    # Unique key across programs: "CS:4". Section numbers are per program, so a
    # bare "4" would collide for a course shared by two programs.
    section_no: Mapped[str] = mapped_column(String(16), nullable=False)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    course: Mapped["Course"] = relationship()
    term: Mapped["AcademicTerm"] = relationship()
    program: Mapped["Program | None"] = relationship()
    meetings: Mapped[list["SectionMeeting"]] = relationship(
        back_populates="section", cascade="all, delete-orphan"
    )


class SectionMeeting(TimestampMixin, Base):
    """A recurring weekly meeting (lecture, section, lab) for a section."""

    __tablename__ = "section_meetings"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('lecture', 'section', 'lab', 'tutorial', 'other')",
            name="kind_valid",
        ),
        CheckConstraint(
            "day_of_week IN ('السبت', 'الأحد', 'الاثنين', 'الثلاثاء', "
            "'الأربعاء', 'الخميس', 'الجمعة')",
            name="day_of_week_valid",
        ),
        CheckConstraint("end_time > start_time", name="time_range_ordered"),
        UniqueConstraint("section_id", "day_of_week", "start_time", "kind", name="uq_meeting_slot"),
        Index("ix_section_meetings_section_id", "section_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    section_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sections.id", ondelete="CASCADE"), nullable=False
    )
    day_of_week: Mapped[str] = mapped_column(String(16), nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    room: Mapped[str | None] = mapped_column(String(64))
    instructor: Mapped[str | None] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    section: Mapped["Section"] = relationship(back_populates="meetings")


class Assessment(TimestampMixin, Base):
    """An academic event occurrence with an explicit verification status.

    Identity is `(course_id, term_id, event_key, sequence)`. `event_key` names
    the logical event (for example `exam:cognitive_robotics`) and `sequence`
    distinguishes occurrences of it. Title, date, time and status are mutable
    attributes: a wording or date correction updates the same occurrence instead
    of creating a second one.

    `held_on` may be NULL when the source gives no date; such an occurrence is
    `unscheduled` or `needs_review`, never dropped and never given an invented
    date.
    """

    __tablename__ = "assessments"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('exam', 'quiz', 'project_discussion', 'project_deadline', 'other')",
            name="kind_valid",
        ),
        CheckConstraint(
            "verification_status IN ('confirmed', 'tentative', 'unscheduled', 'needs_review')",
            name="verification_status_valid",
        ),
        CheckConstraint(
            "date_basis IN ('explicit', 'derived_from_term', 'derived_from_weekday', 'unknown')",
            name="date_basis_valid",
        ),
        CheckConstraint(
            "source_state IN ('present', 'source_removed', 'superseded', 'unmatched')",
            name="source_state_valid",
        ),
        CheckConstraint(
            "verification_source IN ('source_statement', 'user_confirmed', 'reviewer')",
            name="verification_source_valid",
        ),
        CheckConstraint("sequence > 0", name="sequence_positive"),
        UniqueConstraint(
            "course_id",
            "term_id",
            "event_key",
            "sequence",
            name="uq_assessments_occurrence",
        ),
        CheckConstraint("held_on IS NOT NULL OR starts_at IS NULL", name="time_requires_date"),
        # A stored date always has a basis; a missing date never claims one.
        CheckConstraint(
            "held_on IS NOT NULL OR date_basis = 'unknown'", name="missing_date_has_unknown_basis"
        ),
        CheckConstraint("held_on IS NULL OR date_basis <> 'unknown'", name="stored_date_has_basis"),
        CheckConstraint(
            "verification_status <> 'unscheduled' OR held_on IS NULL",
            name="unscheduled_has_no_date",
        ),
        CheckConstraint(
            "verification_status <> 'confirmed' OR held_on IS NOT NULL",
            name="confirmed_has_date",
        ),
        CheckConstraint("ends_at IS NULL OR starts_at IS NOT NULL", name="end_requires_start"),
        CheckConstraint(
            "starts_at IS NULL OR ends_at IS NULL OR ends_at > starts_at",
            name="time_range_ordered",
        ),
        Index("ix_assessments_verification_status", "verification_status"),
        Index("ix_assessments_term_held_on", "term_id", "held_on"),
        Index("ix_assessments_course_term", "course_id", "term_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    # Required: an assessment without a term has no stable scope.
    term_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("academic_terms.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    event_key: Mapped[str] = mapped_column(String(96), nullable=False)
    sequence: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )
    title: Mapped[str | None] = mapped_column(String(255))
    held_on: Mapped[date | None] = mapped_column(Date)
    starts_at: Mapped[time | None] = mapped_column(Time)
    ends_at: Mapped[time | None] = mapped_column(Time)
    room: Mapped[str | None] = mapped_column(String(64))
    # Derived from `verification_status` so the legacy name can never disagree
    # with the authoritative column.
    is_confirmed: Mapped[bool] = mapped_column(
        Boolean,
        Computed("verification_status = 'confirmed'", persisted=True),
        nullable=False,
    )
    verification_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="tentative", server_default="tentative"
    )
    verification_source: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="source_statement",
        server_default="source_statement",
    )
    date_basis: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unknown", server_default="unknown"
    )
    source_state: Mapped[str] = mapped_column(
        String(24), nullable=False, default="present", server_default="present"
    )
    review_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    source_quote: Mapped[str | None] = mapped_column(Text)
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL")
    )
    source_locator: Mapped[str | None] = mapped_column(String(120))

    course: Mapped["Course"] = relationship()
    term: Mapped["AcademicTerm"] = relationship()

    @property
    def occurrence_key(self) -> str:
        return f"{self.event_key}#{self.sequence}"
