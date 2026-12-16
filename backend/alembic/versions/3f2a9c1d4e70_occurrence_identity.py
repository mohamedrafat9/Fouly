"""Stable occurrence identity, reconciliation state and domain constraints.

Replaces the unapproved, title-based `alembic/pending/0003_event_identity.py`
with the design actually used by the application:

    identity = (course_id, term_id, event_key, sequence)

Title, date, time and verification status become mutable attributes, so a
wording or date correction updates one occurrence instead of creating a second
row. Nothing is deleted by this migration.

What changes
------------
* `assessments` gains `event_key`, `sequence`, `source_state`,
  `verification_source`; `term_id` becomes NOT NULL.
* `uq_assessments_event` (course, term, kind, date, time) is replaced by
  `uq_assessments_occurrence` (course, term, event_key, sequence).
* `is_confirmed` becomes a generated column derived from `verification_status`,
  so the deprecated name can never disagree with the authoritative field.
* Status/date consistency, time-range and sequence checks are added.
* Program codes become unique per institution instead of globally.
* Course title uniqueness and alias uniqueness match the application rules.
* One current academic term and valid weekday/time ranges are enforced.

Backfill
--------
Existing rows receive `event_key='legacy:<kind>:<id8>'`, `sequence=1`. The
timeline importer adopts exactly one matching legacy row (same course, term,
kind and title) into the stable identity on its next run, so history is kept
without hardcoding parser keys into SQL. No row is deleted or merged here.

Rollback
--------
The upgrade drops the legacy `is_confirmed` boolean and the old unique
constraint; the downgrade recreates both but cannot recover per-row occurrence
identities or `source_state`/`verification_source` values that the new columns
hold. Back up before downgrading.

Revision ID: 3f2a9c1d4e70
Revises: c4a9e21b6f07
Create Date: 2026-12-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f2a9c1d4e70"
down_revision: str | None = "c4a9e21b6f07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _guard_violations() -> None:
    """Abort before destructive DDL if existing rows cannot satisfy the rules."""
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM assessments WHERE term_id IS NULL) THEN
                RAISE EXCEPTION
                    'assessments with NULL term_id exist; assign a term before migrating';
            END IF;
            IF EXISTS (
                SELECT 1 FROM assessments
                WHERE (held_on IS NULL AND date_basis <> 'unknown')
                   OR (held_on IS NOT NULL AND date_basis = 'unknown')
                   OR (verification_status = 'confirmed' AND held_on IS NULL)
                   OR (verification_status = 'unscheduled' AND held_on IS NOT NULL)
                   OR (ends_at IS NOT NULL AND starts_at IS NULL)
                   OR (starts_at IS NOT NULL AND ends_at IS NOT NULL AND ends_at <= starts_at)
            ) THEN
                RAISE EXCEPTION
                    'existing assessments violate status/date rules; review them first';
            END IF;
            IF EXISTS (
                SELECT 1 FROM section_meetings WHERE end_time <= start_time
            ) THEN
                RAISE EXCEPTION 'existing section_meetings have end_time <= start_time';
            END IF;
            IF EXISTS (
                SELECT 1 FROM section_meetings
                WHERE day_of_week NOT IN (
                    'السبت', 'الأحد', 'الاثنين', 'الثلاثاء',
                    'الأربعاء', 'الخميس', 'الجمعة'
                )
            ) THEN
                RAISE EXCEPTION 'existing section_meetings use an unknown weekday';
            END IF;
            IF EXISTS (
                SELECT 1 FROM programs GROUP BY code HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION 'program codes collide; resolve duplicates before migrating';
            END IF;
            IF EXISTS (
                SELECT 1 FROM courses WHERE code IS NULL
                GROUP BY title_normalized HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'codeless courses share a normalized title; merge them first';
            END IF;
            IF EXISTS (
                SELECT 1 FROM course_aliases
                GROUP BY alias_normalized HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'an alias spelling points at more than one course; resolve it first';
            END IF;
            IF (SELECT count(*) FROM academic_terms WHERE is_current) > 1 THEN
                RAISE EXCEPTION 'more than one current academic term exists';
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    _guard_violations()

    # --- assessments: new identity + reconciliation state -------------------
    op.add_column("assessments", sa.Column("event_key", sa.String(length=96), nullable=True))
    op.add_column(
        "assessments",
        sa.Column("sequence", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column(
        "assessments",
        sa.Column(
            "source_state",
            sa.String(length=24),
            server_default="present",
            nullable=False,
        ),
    )
    op.add_column(
        "assessments",
        sa.Column(
            "verification_source",
            sa.String(length=24),
            server_default="source_statement",
            nullable=False,
        ),
    )

    # Deterministic placeholder identity for pre-migration rows. The importer
    # adopts them by exact title match; nothing is guessed here.
    op.execute(
        "UPDATE assessments SET event_key = 'legacy:' || kind || ':' || substr(id::text, 1, 8)"
    )
    op.alter_column("assessments", "event_key", existing_type=sa.String(length=96), nullable=False)

    op.drop_constraint("uq_assessments_event", "assessments", type_="unique")
    op.create_unique_constraint(
        "uq_assessments_occurrence",
        "assessments",
        ["course_id", "term_id", "event_key", "sequence"],
    )

    # term_id becomes required and deleting a term can no longer orphan events.
    op.drop_constraint(
        op.f("fk_assessments_term_id_academic_terms"), "assessments", type_="foreignkey"
    )
    op.alter_column("assessments", "term_id", existing_type=sa.Uuid(), nullable=False)
    op.create_foreign_key(
        op.f("fk_assessments_term_id_academic_terms"),
        "assessments",
        "academic_terms",
        ["term_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # is_confirmed is derived, never written by application code.
    op.drop_column("assessments", "is_confirmed")
    op.add_column(
        "assessments",
        sa.Column(
            "is_confirmed",
            sa.Boolean(),
            sa.Computed("verification_status = 'confirmed'", persisted=True),
            nullable=False,
        ),
    )

    # Check names are passed as suffixes: the naming convention expands them to
    # `ck_assessments_<suffix>`, matching the ORM metadata.
    op.create_check_constraint("sequence_positive", "assessments", "sequence > 0")
    op.create_check_constraint(
        "source_state_valid",
        "assessments",
        "source_state IN ('present', 'source_removed', 'superseded', 'unmatched')",
    )
    op.create_check_constraint(
        "verification_source_valid",
        "assessments",
        "verification_source IN ('source_statement', 'user_confirmed', 'reviewer')",
    )
    op.create_check_constraint(
        "missing_date_has_unknown_basis",
        "assessments",
        "held_on IS NOT NULL OR date_basis = 'unknown'",
    )
    op.create_check_constraint(
        "stored_date_has_basis",
        "assessments",
        "held_on IS NULL OR date_basis <> 'unknown'",
    )
    op.create_check_constraint(
        "unscheduled_has_no_date",
        "assessments",
        "verification_status <> 'unscheduled' OR held_on IS NULL",
    )
    op.create_check_constraint(
        "confirmed_has_date",
        "assessments",
        "verification_status <> 'confirmed' OR held_on IS NOT NULL",
    )
    op.create_check_constraint(
        "end_requires_start",
        "assessments",
        "ends_at IS NULL OR starts_at IS NOT NULL",
    )
    op.create_check_constraint(
        "time_range_ordered",
        "assessments",
        "starts_at IS NULL OR ends_at IS NULL OR ends_at > starts_at",
    )
    op.create_index("ix_assessments_term_held_on", "assessments", ["term_id", "held_on"])
    op.create_index("ix_assessments_course_term", "assessments", ["course_id", "term_id"])

    # --- documents: hash scoped by source, not global ----------------------
    op.drop_constraint("uq_documents_content_hash", "documents", type_="unique")
    op.create_unique_constraint(
        "uq_documents_content_hash_source",
        "documents",
        ["content_hash", "source_uri", "document_type"],
    )
    op.create_index("ix_documents_content_hash", "documents", ["content_hash"])
    op.create_index("ix_documents_source_uri_type", "documents", ["source_uri", "document_type"])

    # --- programs: code scoped per institution -----------------------------
    op.drop_constraint(op.f("uq_programs_code"), "programs", type_="unique")
    op.create_unique_constraint(
        "uq_programs_institution_code",
        "programs",
        ["institution_id", "code"],
        postgresql_nulls_not_distinct=True,
    )

    # --- courses: title uniqueness matches the application lookup ----------
    op.drop_index("uq_courses_owner_program_title_without_code", table_name="courses")
    op.create_index(
        "uq_courses_title_without_code",
        "courses",
        ["title_normalized"],
        unique=True,
        postgresql_where=sa.text("code IS NULL"),
    )
    op.create_check_constraint(
        "verified_requires_code",
        "courses",
        "code_status <> 'verified' OR code IS NOT NULL",
    )

    # --- course aliases: one spelling resolves to one course --------------
    op.drop_constraint("uq_course_alias", "course_aliases", type_="unique")
    op.create_unique_constraint(
        "uq_course_aliases_alias_normalized", "course_aliases", ["alias_normalized"]
    )

    # --- academic terms: one current term, ordered dates -------------------
    op.create_check_constraint(
        "date_range_ordered",
        "academic_terms",
        "starts_on IS NULL OR ends_on IS NULL OR ends_on >= starts_on",
    )
    op.create_index(
        "uq_academic_terms_current",
        "academic_terms",
        ["is_current"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )

    # --- section meetings: weekday and time-range validity ----------------
    op.create_check_constraint(
        "day_of_week_valid",
        "section_meetings",
        "day_of_week IN ('السبت', 'الأحد', 'الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة')",
    )
    op.create_check_constraint("time_range_ordered", "section_meetings", "end_time > start_time")
    op.create_index("ix_section_meetings_section_id", "section_meetings", ["section_id"])

    # --- document scopes: index the remaining scope columns ---------------
    op.create_index("ix_document_scopes_program_id", "document_scopes", ["program_id"])
    op.create_index("ix_document_scopes_term_id", "document_scopes", ["term_id"])


def downgrade() -> None:
    op.drop_index("ix_document_scopes_term_id", table_name="document_scopes")
    op.drop_index("ix_document_scopes_program_id", table_name="document_scopes")

    op.drop_index("ix_section_meetings_section_id", table_name="section_meetings")
    op.drop_constraint(
        op.f("ck_section_meetings_time_range_ordered"), "section_meetings", type_="check"
    )
    op.drop_constraint(
        op.f("ck_section_meetings_day_of_week_valid"), "section_meetings", type_="check"
    )

    op.drop_index("uq_academic_terms_current", table_name="academic_terms")
    op.drop_constraint(
        op.f("ck_academic_terms_date_range_ordered"), "academic_terms", type_="check"
    )

    op.drop_constraint("uq_course_aliases_alias_normalized", "course_aliases", type_="unique")
    op.create_unique_constraint(
        "uq_course_alias", "course_aliases", ["course_id", "alias_normalized"]
    )

    op.drop_constraint(op.f("ck_courses_verified_requires_code"), "courses", type_="check")
    op.drop_index("uq_courses_title_without_code", table_name="courses")
    op.create_index(
        "uq_courses_owner_program_title_without_code",
        "courses",
        ["owner_program_id", "title_normalized"],
        unique=True,
        postgresql_where=sa.text("code IS NULL"),
    )

    op.drop_constraint("uq_programs_institution_code", "programs", type_="unique")
    op.create_unique_constraint(op.f("uq_programs_code"), "programs", ["code"])

    op.drop_index("ix_documents_source_uri_type", table_name="documents")
    op.drop_index("ix_documents_content_hash", table_name="documents")
    op.drop_constraint("uq_documents_content_hash_source", "documents", type_="unique")
    op.create_unique_constraint("uq_documents_content_hash", "documents", ["content_hash"])

    op.drop_index("ix_assessments_course_term", table_name="assessments")
    op.drop_index("ix_assessments_term_held_on", table_name="assessments")
    for name in (
        "ck_assessments_time_range_ordered",
        "ck_assessments_end_requires_start",
        "ck_assessments_confirmed_has_date",
        "ck_assessments_unscheduled_has_no_date",
        "ck_assessments_stored_date_has_basis",
        "ck_assessments_missing_date_has_unknown_basis",
        "ck_assessments_verification_source_valid",
        "ck_assessments_source_state_valid",
        "ck_assessments_sequence_positive",
    ):
        op.drop_constraint(op.f(name), "assessments", type_="check")

    op.drop_column("assessments", "is_confirmed")
    op.add_column(
        "assessments",
        sa.Column("is_confirmed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute("UPDATE assessments SET is_confirmed = (verification_status = 'confirmed')")

    op.drop_constraint(
        op.f("fk_assessments_term_id_academic_terms"), "assessments", type_="foreignkey"
    )
    op.alter_column("assessments", "term_id", existing_type=sa.Uuid(), nullable=True)
    op.create_foreign_key(
        op.f("fk_assessments_term_id_academic_terms"),
        "assessments",
        "academic_terms",
        ["term_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint("uq_assessments_occurrence", "assessments", type_="unique")
    op.create_unique_constraint(
        "uq_assessments_event",
        "assessments",
        ["course_id", "term_id", "kind", "held_on", "starts_at"],
        postgresql_nulls_not_distinct=True,
    )

    op.drop_column("assessments", "verification_source")
    op.drop_column("assessments", "source_state")
    op.drop_column("assessments", "sequence")
    op.drop_column("assessments", "event_key")
