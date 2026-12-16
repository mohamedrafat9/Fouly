"""institutions, verification status, provenance and reviewed aliases

Additive Phase 1 corrections:

* `institutions` separates the issuer of a document from the institution that
  applies it.
* `documents` gains source-update metadata and a supersede link.
* `assessments` gains the explicit three-state verification model plus the date
  derivation basis and a review reason.
* `course_programs` / `course_aliases` model shared courses and reviewed source
  spellings without fuzzy auto-merges.
* `sections` gains the offering program and the printed section number.
* `programs.department_id` becomes nullable because the timetable names programs
  but not departments; no department is invented.

Deliberately NOT included here: changing the `uq_assessments_event` uniqueness
constraint. That change is prepared separately and requires explicit approval
(see `alembic/pending/` and `scripts/preflight_event_identity.sql`).

Revision ID: c4a9e21b6f07
Revises: 7eb1c7153709
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e21b6f07"
down_revision: str | None = "7eb1c7153709"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "institutions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=16), nullable=False),
        sa.Column("name_ar", sa.String(length=255), nullable=False),
        sa.Column("name_en", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutions")),
        sa.UniqueConstraint("code", name=op.f("uq_institutions_code")),
    )

    op.add_column("departments", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_departments_institution_id_institutions"),
        "departments",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column("documents", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.add_column(
        "documents", sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("documents", sa.Column("supersedes_document_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_documents_institution_id_institutions"),
        "documents",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_documents_supersedes_document_id_documents"),
        "documents",
        "documents",
        ["supersedes_document_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("programs", sa.Column("institution_id", sa.Uuid(), nullable=True))
    op.alter_column(
        "programs",
        "department_id",
        existing_type=sa.Uuid(),
        nullable=True,
    )
    op.create_foreign_key(
        op.f("fk_programs_institution_id_institutions"),
        "programs",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column(
        "courses",
        sa.Column(
            "code_status",
            sa.String(length=16),
            server_default=sa.text("'unverified'"),
            nullable=False,
        ),
    )
    op.add_column("courses", sa.Column("code_source_document_id", sa.Uuid(), nullable=True))
    op.add_column("courses", sa.Column("code_source_locator", sa.String(length=120), nullable=True))
    op.create_foreign_key(
        op.f("fk_courses_code_source_document_id_documents"),
        "courses",
        "documents",
        ["code_source_document_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_courses_code_status_valid"),
        "courses",
        "code_status IN ('unverified', 'verified', 'rejected')",
    )

    op.create_table(
        "program_references",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("program_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("relationship_type", sa.String(length=32), nullable=False),
        sa.Column(
            "confirmation_status",
            sa.String(length=16),
            server_default=sa.text("'pending_review'"),
            nullable=False,
        ),
        sa.Column("confirmed_by", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "relationship_type IN ('academic_reference', 'supersedes', 'derived_from')",
            name=op.f("ck_program_references_relationship_type_valid"),
        ),
        sa.CheckConstraint(
            "confirmation_status IN ('user_confirmed', 'pending_review', 'rejected')",
            name=op.f("ck_program_references_confirmation_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_program_references_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_program_references_program_id_programs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_program_references")),
        sa.UniqueConstraint(
            "program_id", "document_id", "relationship_type", name="uq_program_reference"
        ),
    )

    op.create_table(
        "course_programs",
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("program_id", sa.Uuid(), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=True),
        sa.Column("source_locator", sa.String(length=120), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_course_programs_course_id_courses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_course_programs_program_id_programs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
            name=op.f("fk_course_programs_source_document_id_documents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("course_id", "program_id", name=op.f("pk_course_programs")),
    )

    op.create_table(
        "course_aliases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("alias_text", sa.String(length=255), nullable=False),
        sa.Column("alias_normalized", sa.String(length=255), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=True),
        sa.Column("source_locator", sa.String(length=120), nullable=True),
        sa.Column("approved", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_course_aliases_course_id_courses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
            name=op.f("fk_course_aliases_source_document_id_documents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_course_aliases")),
        sa.UniqueConstraint("course_id", "alias_normalized", name="uq_course_alias"),
    )
    op.create_index(
        "ix_course_aliases_alias_normalized",
        "course_aliases",
        ["alias_normalized"],
        unique=False,
    )

    op.add_column("sections", sa.Column("program_id", sa.Uuid(), nullable=True))
    op.add_column("sections", sa.Column("raw_section_no", sa.String(length=16), nullable=True))
    op.create_foreign_key(
        op.f("fk_sections_program_id_programs"),
        "sections",
        "programs",
        ["program_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Preserve existing section labels as the printed number. No row is removed
    # or renamed here; the qualified `section_no` key is only used by new rows.
    op.execute("UPDATE sections SET raw_section_no = section_no WHERE raw_section_no IS NULL")

    op.add_column(
        "assessments",
        sa.Column(
            "verification_status",
            sa.String(length=16),
            server_default=sa.text("'tentative'"),
            nullable=False,
        ),
    )
    op.add_column(
        "assessments",
        sa.Column(
            "date_basis",
            sa.String(length=24),
            server_default=sa.text("'unknown'"),
            nullable=False,
        ),
    )
    op.add_column("assessments", sa.Column("review_reason", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_assessments_verification_status_valid"),
        "assessments",
        "verification_status IN ('confirmed', 'tentative', 'unscheduled', 'needs_review')",
    )
    op.create_check_constraint(
        op.f("ck_assessments_date_basis_valid"),
        "assessments",
        "date_basis IN ('explicit', 'derived_from_term', 'derived_from_weekday', 'unknown')",
    )
    op.create_index(
        "ix_assessments_verification_status",
        "assessments",
        ["verification_status"],
        unique=False,
    )
    # Legacy boolean -> explicit status. `is_confirmed` stays for compatibility
    # but new code must not write it.
    op.execute(
        "UPDATE assessments SET verification_status = 'confirmed' WHERE is_confirmed IS TRUE"
    )


def downgrade() -> None:
    print(
        "!! downgrade drops Phase 1 correction columns/tables and re-tightens programs.department_id"
    )
    op.drop_index("ix_assessments_verification_status", table_name="assessments")
    op.drop_constraint(op.f("ck_assessments_date_basis_valid"), "assessments", type_="check")
    op.drop_constraint(
        op.f("ck_assessments_verification_status_valid"), "assessments", type_="check"
    )
    op.drop_column("assessments", "review_reason")
    op.drop_column("assessments", "date_basis")
    op.drop_column("assessments", "verification_status")

    op.drop_constraint(op.f("fk_sections_program_id_programs"), "sections", type_="foreignkey")
    op.drop_column("sections", "raw_section_no")
    op.drop_column("sections", "program_id")

    op.drop_index("ix_course_aliases_alias_normalized", table_name="course_aliases")
    op.drop_table("course_aliases")
    op.drop_table("course_programs")
    op.drop_table("program_references")

    op.drop_constraint(op.f("ck_courses_code_status_valid"), "courses", type_="check")
    op.drop_constraint(
        op.f("fk_courses_code_source_document_id_documents"), "courses", type_="foreignkey"
    )
    op.drop_column("courses", "code_source_locator")
    op.drop_column("courses", "code_source_document_id")
    op.drop_column("courses", "code_status")

    # This fails if any program still has a NULL department; that is intentional:
    # the downgrade must not invent a department.
    op.alter_column("programs", "department_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint(
        op.f("fk_programs_institution_id_institutions"), "programs", type_="foreignkey"
    )
    op.drop_column("programs", "institution_id")

    op.drop_constraint(
        op.f("fk_documents_supersedes_document_id_documents"), "documents", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_documents_institution_id_institutions"), "documents", type_="foreignkey"
    )
    op.drop_column("documents", "supersedes_document_id")
    op.drop_column("documents", "source_updated_at")
    op.drop_column("documents", "institution_id")

    op.drop_constraint(
        op.f("fk_departments_institution_id_institutions"), "departments", type_="foreignkey"
    )
    op.drop_column("departments", "institution_id")

    op.drop_table("institutions")
