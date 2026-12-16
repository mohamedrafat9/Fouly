"""Database behaviour of the ingesters, against a scratch PostgreSQL database.

These tests are skipped unless `UNIBOOT_TEST_DATABASE_URL` points at a database
that can be truncated. They never touch a developer database: the fixture
truncates every academic table before each test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from synthetic import ANNOUNCEMENT, build_schedule_rows, schedule_csv_bytes
from uniboot.academic.catalog import COURSE_SPECS
from uniboot.academic.models import (
    Assessment,
    Course,
    Document,
    Institution,
    Program,
    ProgramReference,
    SectionMeeting,
)
from uniboot.academic.schedule import parse_sheet
from uniboot.academic.sources.common import (
    SourceStats,
    ensure_course,
    ensure_institution,
    register_document,
)
from uniboot.academic.sources.regulation import apply_approved_codes
from uniboot.academic.sources.schedule_sheet import ingest_schedule
from uniboot.academic.sources.timeline import ingest_timeline
from uniboot.academic.timeline import report_payload
from uniboot.db.base import Base
from uniboot.rag.structured import assessments_for_query

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DATABASE_URL = os.environ.get("UNIBOOT_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="set UNIBOOT_TEST_DATABASE_URL to run scratch-database tests",
)


@pytest.fixture(scope="session", autouse=True)
def migrate_scratch_database() -> None:
    if not DATABASE_URL:
        return
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_ROOT,
        env={**os.environ, "DATABASE_URL": DATABASE_URL},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
async def session():
    engine = create_async_engine(DATABASE_URL)
    try:
        async with engine.begin() as connection:
            for table in reversed(Base.metadata.sorted_tables):
                await connection.execute(text(f'TRUNCATE TABLE "{table.name}" CASCADE'))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as database_session:
            yield database_session
            await database_session.commit()
    finally:
        await engine.dispose()


async def _regulation_document(session, stats: SourceStats):
    institution = await ensure_institution(
        session,
        code="AUNI",
        name_ar="جامعة أسيوط",
        name_en="Assiut University",
        stats=stats,
    )
    document, _ = await register_document(
        session,
        data=b"%PDF-1.7 synthetic regulation fixture",
        source_uri="fixture://regulation",
        source_type="pdf",
        document_type="academic_regulation",
        title="Synthetic regulation",
        institution=institution,
        stats=stats,
        source_updated_at=datetime(2022, 6, 26, 5, 47, 51, tzinfo=UTC),
    )
    return document, institution


async def test_schedule_ingest_is_idempotent_and_provenanced(session) -> None:
    rows = build_schedule_rows()
    parsed = parse_sheet(rows)
    data = schedule_csv_bytes()

    stats = await ingest_schedule(
        session,
        data=data,
        source_uri="fixture://schedule",
        parsed=parsed,
        regulation_document=None,
    )
    await session.commit()

    assert stats.meetings_created == len(parsed.meetings) == 6
    assert stats.sections_created == 6
    assert stats.courses_created == 6

    meetings = (await session.scalars(select(SectionMeeting))).all()
    assert len(meetings) == 6
    for meeting in meetings:
        assert meeting.source_document_id is not None
        assert meeting.source_locator
        assert meeting.day_of_week and meeting.start_time and meeting.end_time
        assert meeting.room
        assert meeting.instructor

    courses = (await session.scalars(select(Course))).all()
    assert all(course.code is None for course in courses)
    assert all(course.code_status == "unverified" for course in courses)

    institutions = (await session.scalars(select(Institution))).all()
    assert [institution.code for institution in institutions] == ["AHU"]
    programs = (await session.scalars(select(Program))).all()
    assert {program.code for program in programs} == {"CS", "IS", "AI", "SE"}
    assert all(program.institution_id == institutions[0].id for program in programs)
    assert all(program.department_id is None for program in programs)

    second = await ingest_schedule(
        session,
        data=data,
        source_uri="fixture://schedule",
        parsed=parsed,
        regulation_document=None,
    )
    await session.commit()

    assert second.documents_created == 0
    assert second.courses_created == 0
    assert second.sections_created == 0
    assert second.meetings_created == 0
    assert second.meetings_updated == 0
    assert await session.scalar(select(func.count()).select_from(SectionMeeting)) == 6


async def test_assessment_queries_distinguish_kind_and_missing_events(session) -> None:
    stats = SourceStats()
    regulation, _ = await _regulation_document(session, stats)
    await ingest_timeline(
        session,
        text=ANNOUNCEMENT,
        data=ANNOUNCEMENT.encode("utf-8"),
        source_uri="fixture://announcement",
        term_name="2026-2027-fall",
        regulation_document=regulation,
        stats=stats,
    )
    await session.commit()

    cv_exam = await assessments_for_query(session, query="امتحان CV امتى؟")
    assert [row["kind"] for row in cv_exam.rows] == ["exam"]
    assert cv_exam.rows[0]["code"] == "AI421"
    assert cv_exam.rows[0]["starts_at"] == "16:00"
    assert cv_exam.rows[0]["ends_at"] == "18:00"

    cv_project = await assessments_for_query(session, query="مناقشة مشروع CV")
    assert [row["kind"] for row in cv_project.rows] == ["project_discussion"]
    assert cv_project.rows[0]["code"] == "AI421"

    deadline = await assessments_for_query(session, query="ميعاد تسليم المشروع")
    assert deadline.rows == []
    assert "تسليم المشروع" in (deadline.note or "")
    assert "لم يذكر مواعيد تسليمها" in (deadline.note or "")

    no_events = await assessments_for_query(session, query="امتحان ضمان جودة البرمجيات")
    assert no_events.rows == []
    assert "ضمان جودة البرمجيات" in (no_events.note or "")
    assert "لا يوجد موعد" in (no_events.note or "")
    assert "لم يُستورد بعد" not in (no_events.note or "")


async def test_timeline_statuses_quotes_and_identity(session) -> None:
    stats = SourceStats()
    regulation, issuer = await _regulation_document(session, stats)

    ingest_stats, result = await ingest_timeline(
        session,
        text=ANNOUNCEMENT,
        data=ANNOUNCEMENT.encode("utf-8"),
        source_uri="fixture://announcement",
        term_name="2026-2027-fall",
        regulation_document=regulation,
    )
    await session.commit()

    # Stable occurrence identity lets both robotics discussions persist: they
    # share `event_key` but differ by `sequence`.
    assert len(result.events) == 11
    assert ingest_stats.assessments_created == 11
    assert ingest_stats.deferred_events == 0
    reconciliation = ingest_stats.reconciliation()
    assert reconciliation["balanced"]
    assert reconciliation["equation"] == ("11 = 11 + 0 + 0 + 0 + 0 + 0")

    counts = dict(
        (
            await session.execute(
                select(Assessment.verification_status, func.count()).group_by(
                    Assessment.verification_status
                )
            )
        ).all()
    )
    assert counts == {
        "confirmed": 4,
        "tentative": 3,
        "needs_review": 1,
        "unscheduled": 3,
    }

    assessments = (await session.scalars(select(Assessment))).all()
    for assessment in assessments:
        assert assessment.source_quote
        assert assessment.source_locator
        assert assessment.event_key
        assert assessment.sequence >= 1
        assert assessment.source_state == "present"
        assert assessment.verification_source == "source_statement"
        assert assessment.date_basis in {
            "explicit",
            "derived_from_term",
            "derived_from_weekday",
            "unknown",
        }
        assert assessment.source_document_id is not None

    tentative = (
        await session.scalars(
            select(Assessment).where(Assessment.verification_status == "tentative")
        )
    ).all()
    assert all(assessment.held_on is not None for assessment in tentative)
    assert all(assessment.date_basis == "derived_from_term" for assessment in tentative)

    undated = (await session.scalars(select(Assessment).where(Assessment.held_on.is_(None)))).all()
    assert len(undated) == 4
    assert all(assessment.date_basis == "unknown" for assessment in undated)

    # The two robotics occurrences keep distinct identities.
    robotics = (
        await session.scalars(
            select(Assessment)
            .where(Assessment.event_key == "project:cognitive_robotics")
            .order_by(Assessment.sequence)
        )
    ).all()
    assert [row.sequence for row in robotics] == [1, 2]
    assert {row.title for row in robotics} == {
        "مناقشة مشروع الروبوتات المعرفية (أيام العملي)",
        "مناقشة مشروع الروبوتات المعرفية (بعد الفاينل)",
    }

    # Institutions stay separate and the reference is explicit.
    announcement = await session.scalar(
        select(Document).where(Document.source_uri == "fixture://announcement")
    )
    assert announcement is not None
    assert announcement.institution_id != issuer.id
    assert announcement.institution_id is not None

    references = (await session.scalars(select(ProgramReference))).all()
    assert len(references) == 1
    assert references[0].document_id == regulation.id
    assert references[0].confirmation_status == "user_confirmed"
    assert references[0].relationship_type == "academic_reference"

    payload = report_payload(result, sha256="0" * 64, source_uri="fixture://announcement")
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "معلم" not in serialized
    assert payload["privacy"].startswith("instructor names are redacted")

    # Re-importing identical bytes changes nothing.
    second_stats, _ = await ingest_timeline(
        session,
        text=ANNOUNCEMENT,
        data=ANNOUNCEMENT.encode("utf-8"),
        source_uri="fixture://announcement",
        term_name="2026-2027-fall",
        regulation_document=regulation,
    )
    await session.commit()

    assert second_stats.assessments_created == 0
    assert second_stats.assessments_unchanged == 11
    assert second_stats.assessments_updated == 0
    assert second_stats.deferred_events == 0
    assert await session.scalar(select(func.count()).select_from(Assessment)) == 11


async def test_approved_codes_require_a_regulation_and_cover_existing_courses(session) -> None:
    stats = SourceStats()
    regulation, _issuer = await _regulation_document(session, stats)

    courses: dict[str, Course] = {}
    for spec in COURSE_SPECS:
        course, _ = await ensure_course(
            session,
            spec=spec,
            source_title=spec.title_ar,
            document=regulation,
            locator="fixture",
            stats=stats,
            regulation_document=None,
        )
        courses[spec.slug] = course

    # No regulation supplied: no code is applied, and the gap is reported.
    assert all(course.code is None for course in courses.values())
    assert any(item["code"] == "code_without_regulation" for item in stats.review)

    applied = await apply_approved_codes(session, regulation, stats)
    await session.commit()

    assert applied == 5
    coded = {course.code for course in courses.values() if course.code}
    assert coded == {"CS451", "AI421", "AI414", "AI431", "AI451"}
    for course in courses.values():
        if course.code:
            assert course.code_status == "verified"
            assert course.code_source_document_id == regulation.id
            assert course.code_source_locator
        else:
            assert course.code_status == "unverified"

    again = await apply_approved_codes(session, regulation, stats)
    assert again == 0


async def test_duplicate_document_bytes_reuse_the_same_row(session) -> None:
    stats = SourceStats()
    institution = await ensure_institution(
        session, code="AHU", name_ar="جامعة أسيوط الأهلية", stats=stats
    )
    first, created = await register_document(
        session,
        data=b"same bytes",
        source_uri="fixture://sheet",
        source_type="google_sheet",
        document_type="schedule",
        title="Synthetic sheet",
        institution=institution,
        stats=stats,
    )
    second, created_again = await register_document(
        session,
        data=b"same bytes",
        source_uri="fixture://sheet",
        source_type="google_sheet",
        document_type="schedule",
        title="Synthetic sheet",
        institution=institution,
        stats=stats,
    )
    assert created is True
    assert created_again is False
    assert first.id == second.id
    assert await session.scalar(select(func.count()).select_from(Document)) == 1


async def test_changed_document_bytes_supersede_the_previous_row(session) -> None:
    stats = SourceStats()
    institution = await ensure_institution(
        session, code="AHU", name_ar="جامعة أسيوط الأهلية", stats=stats
    )
    first, _ = await register_document(
        session,
        data=b"version one",
        source_uri="fixture://sheet",
        source_type="google_sheet",
        document_type="schedule",
        title="Synthetic sheet",
        institution=institution,
        stats=stats,
    )
    second, _ = await register_document(
        session,
        data=b"version two",
        source_uri="fixture://sheet",
        source_type="google_sheet",
        document_type="schedule",
        title="Synthetic sheet",
        institution=institution,
        stats=stats,
    )
    await session.commit()

    assert stats.documents_superseded == 1
    assert second.supersedes_document_id == first.id
    assert first.is_current is False
    assert second.is_current is True
    assert first.effective_to is not None


async def _ingest(session, text_value: str, *, uri: str = "fixture://announcement"):
    return await ingest_timeline(
        session,
        text=text_value,
        data=text_value.encode("utf-8"),
        source_uri=uri,
        term_name="2026-2027-fall",
    )


async def test_reimport_with_changed_title_updates_the_same_occurrence(session) -> None:
    first_stats, _ = await _ingest(session, "مشروع الرؤية بالحاسب يوم الخميس 17/12\n")
    await session.commit()
    original = await session.scalar(select(Assessment))
    assert original is not None
    original_id = original.id

    # Simulate a wording correction on an existing row: identity stays
    # (course, term, event_key, sequence), so the import must update, not insert.
    original.title = "old wording"
    await session.flush()

    stats, _ = await _ingest(session, "مشروع الرؤية بالحاسب يوم الخميس 17/12\n")
    await session.commit()

    assert stats.assessments_created == 0
    assert stats.assessments_updated == 1
    assert stats.reconciliation()["equation"] == "1 = 0 + 1 + 0 + 0 + 0 + 0"
    rows = (await session.scalars(select(Assessment))).all()
    assert len(rows) == 1
    assert rows[0].id == original_id
    assert rows[0].title == "مناقشة مشروع الرؤية بالحاسب"


async def test_date_correction_updates_the_same_occurrence(session) -> None:
    await _ingest(session, "مشروع الرؤية بالحاسب يوم الخميس 17/12\n")
    await session.commit()
    row = await session.scalar(select(Assessment))
    assert row is not None and row.held_on == date(2026, 12, 17)
    row_id = row.id

    stats, _ = await _ingest(session, "مشروع الرؤية بالحاسب يوم الجمعة 18/12\n")
    await session.commit()

    assert stats.assessments_created == 0
    assert stats.assessments_updated == 1
    rows = (await session.scalars(select(Assessment))).all()
    assert len(rows) == 1
    assert rows[0].id == row_id
    assert rows[0].held_on == date(2026, 12, 18)


async def test_tentative_becomes_confirmed_on_the_same_occurrence(session) -> None:
    await _ingest(session, "29/12 انيميشن\n")
    await session.commit()
    row = await session.scalar(select(Assessment))
    assert row is not None and row.verification_status == "tentative"
    row_id = row.id

    stats, _ = await _ingest(
        session,
        "29/12 انيميشن\nانيميشن يوم 29/12\nالشؤون بلغتني إن دول مش هينفع يتغيرو\n",
    )
    await session.commit()

    assert stats.assessments_created == 0
    assert stats.assessments_updated == 1
    rows = (await session.scalars(select(Assessment))).all()
    assert len(rows) == 1
    assert rows[0].id == row_id
    assert rows[0].verification_status == "confirmed"
    assert rows[0].is_confirmed is True


async def test_weaker_restatement_does_not_downgrade_confirmed(session) -> None:
    await _ingest(
        session,
        "29/12 انيميشن\nانيميشن يوم 29/12\nالشؤون بلغتني إن دول مش هينفع يتغيرو\n",
    )
    await session.commit()
    row = await session.scalar(select(Assessment))
    assert row is not None and row.verification_status == "confirmed"

    stats, _ = await _ingest(session, "29/12 انيميشن\n")
    await session.commit()

    rows = (await session.scalars(select(Assessment))).all()
    assert len(rows) == 1
    assert rows[0].verification_status == "confirmed"
    assert any(item["code"] == "status_downgrade_blocked" for item in stats.review)


async def test_disappeared_occurrence_is_retained_and_flagged(session) -> None:
    await _ingest(session, "29/12 انيميشن\n5/1 فيجن\n")
    await session.commit()
    assert await session.scalar(select(func.count()).select_from(Assessment)) == 2

    stats, result = await _ingest(session, "29/12 انيميشن\n")
    await session.commit()

    assert len(result.events) == 1
    assert stats.events_removed == 1
    rows = (await session.scalars(select(Assessment))).all()
    assert len(rows) == 2  # nothing is deleted
    removed = [row for row in rows if row.source_state == "source_removed"]
    assert len(removed) == 1
    assert removed[0].event_key == "exam:computer_vision"
    assert removed[0].source_quote  # provenance is retained
    assert any(item["code"] == "occurrence_missing_from_source" for item in stats.review)


async def test_unmatched_and_ambiguous_statements_are_accounted_for(session) -> None:
    stats, result = await _ingest(
        session,
        "29/12 مادة غير معروفة\n"
        "الروبوتات المعرفية والرؤية بالحاسب يوم 29/12\n"
        "مشروع الرؤية بالحاسب يوم الخميس 17/12\n",
    )
    await session.commit()

    codes = {diagnostic.code for diagnostic in result.diagnostics}
    assert codes == {"unresolved_course", "ambiguous_course"}
    assert stats.assessments_unresolved == 2
    assert stats.assessments_created == 1
    reconciliation = stats.reconciliation()
    assert reconciliation["balanced"]
    assert reconciliation["equation"] == "3 = 1 + 0 + 0 + 0 + 0 + 2"
    assert await session.scalar(select(func.count()).select_from(Assessment)) == 1
