"""Ingest the level-4 timetable from the public Google Sheets export.

The sheet is the source for one cohort only (level 4, first semester,
2026-2027). It is never described as a university-wide timetable.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import urllib.request
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from uniboot.academic.catalog import (
    clean_text,
    normalize_arabic,
    resolve_course,
    strip_program_count,
)
from uniboot.academic.models import (
    Course,
    CourseProgram,
    Document,
    Program,
    Section,
    SectionMeeting,
)
from uniboot.academic.schedule import (
    SheetParseResult,
    parse_sheet,
)
from uniboot.academic.sources.common import (
    SourceError,
    SourceStats,
    ensure_course,
    ensure_course_program,
    ensure_institution,
    ensure_program,
    ensure_program_reference,
    ensure_scope,
    ensure_term,
    register_document,
    session_scope,
    utcnow,
)
from uniboot.academic.sources.regulation import register_regulation

INSTITUTION_CODE = "AHU"
INSTITUTION_NAME_AR = "جامعة أسيوط الأهلية"
INSTITUTION_NAME_EN = "Assiut Ahliya University"
SHEET_ID = "1ON3_FB1XIl8vDOcjWcdJI8vT0_fsaUQQzwxHFgCymJA"
DEFAULT_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv"
SOURCE_PAGE = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?usp=sharing"


def fetch_sheet(url: str, timeout: int = 40) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "uniboot-ai/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            content_type = response.headers.get("Content-Type", "")
            data = response.read()
    except OSError as exc:
        raise SourceError(f"could not fetch the timetable: {exc}") from exc
    if "csv" not in content_type.lower():
        raise SourceError(f"expected a CSV export, got {content_type!r}")
    if not data:
        raise SourceError("timetable export is empty")
    return data


def parse_csv(data: bytes) -> list[list[str]]:
    text = data.decode("utf-8-sig")
    return [row for row in csv.reader(io.StringIO(text))]


async def _get_or_create_course(
    session: Any,
    *,
    title: str,
    document: Document,
    locator: str,
    regulation_document: Document | None,
    stats: SourceStats,
) -> Course:
    spec = resolve_course(title)
    if spec is not None:
        course, _ = await ensure_course(
            session,
            spec=spec,
            source_title=title,
            document=document,
            locator=locator,
            stats=stats,
            regulation_document=regulation_document,
        )
        return course

    normalized = normalize_arabic(clean_text(title))
    course = await session.scalar(select(Course).where(Course.title_normalized == normalized))
    if course is not None:
        return course

    course = Course(
        title_ar=clean_text(title),
        title_normalized=normalized,
        code_status="unverified",
        source_document_id=document.id,
        source_locator=locator,
    )
    session.add(course)
    await session.flush()
    stats.courses_created += 1
    stats.flag(
        "unmapped_course_title",
        "course title is not in the reviewed catalog; created unverified, no code/credits",
        title=clean_text(title),
        locator=locator,
    )
    return course


async def _ensure_section(
    session: Any,
    *,
    course: Course,
    term: Any,
    program: Program,
    raw_section_no: str,
    document: Document,
    locator: str,
    stats: SourceStats,
) -> Section:
    section_no = f"{program.code}:{raw_section_no}"
    section = await session.scalar(
        select(Section).where(
            Section.course_id == course.id,
            Section.term_id == term.id,
            Section.section_no == section_no,
        )
    )
    if section is None:
        section = Section(
            course_id=course.id,
            term_id=term.id,
            program_id=program.id,
            raw_section_no=raw_section_no,
            section_no=section_no,
            source_document_id=document.id,
            source_locator=locator,
        )
        session.add(section)
        await session.flush()
        stats.sections_created += 1
    elif section.program_id is None:
        section.program_id = program.id
    return section


async def _upsert_meeting(
    session: Any,
    *,
    section: Section,
    meeting: Any,
    document: Document,
    locator: str,
    stats: SourceStats,
) -> None:
    existing = await session.scalar(
        select(SectionMeeting).where(
            SectionMeeting.section_id == section.id,
            SectionMeeting.day_of_week == meeting.day,
            SectionMeeting.start_time == meeting.start,
            SectionMeeting.kind == meeting.kind,
        )
    )
    if existing is None:
        session.add(
            SectionMeeting(
                section_id=section.id,
                day_of_week=meeting.day,
                start_time=meeting.start,
                end_time=meeting.end,
                room=meeting.room,
                instructor=meeting.instructor,
                kind=meeting.kind,
                source_document_id=document.id,
                source_locator=locator,
            )
        )
        stats.meetings_created += 1
        return

    changed = False
    for attribute, value in (
        ("end_time", meeting.end),
        ("room", meeting.room),
        ("instructor", meeting.instructor),
        ("source_document_id", document.id),
        ("source_locator", locator),
    ):
        if getattr(existing, attribute) != value:
            setattr(existing, attribute, value)
            changed = True
    if changed:
        stats.meetings_updated += 1


async def ingest_schedule(
    session: Any,
    *,
    data: bytes,
    source_uri: str,
    parsed: SheetParseResult,
    regulation_document: Document | None,
    current: bool = True,
    stats: SourceStats | None = None,
) -> SourceStats:
    stats = stats or SourceStats()
    institution = await ensure_institution(
        session,
        code=INSTITUTION_CODE,
        name_ar=parsed.institution_name or INSTITUTION_NAME_AR,
        name_en=INSTITUTION_NAME_EN,
        stats=stats,
    )
    document, _ = await register_document(
        session,
        data=data,
        source_uri=source_uri,
        source_type="google_sheet",
        document_type="schedule",
        title=(
            f"Level {parsed.level} timetable {parsed.academic_year} {parsed.semester} "
            f"({institution.name_ar})"
        ),
        institution=institution,
        stats=stats,
        version_label=None,
        source_updated_at=None,
        metadata={
            "sheet_id": SHEET_ID,
            "tab": "الفرقة الرابعة",
            "tab_count": 1,
            "scope": "level 4, first semester, Ahliya University",
            "academic_year": parsed.academic_year,
            "semester": parsed.semester,
            "level": parsed.level,
            "faculty": parsed.faculty_name,
            "export_format": "csv",
            "source_page": SOURCE_PAGE,
            "public_last_modified_available": False,
            "note": (
                "The public export does not expose a verified last-modified timestamp; "
                "only retrieval time and content hash are known."
            ),
        },
        notes="Single-cohort timetable, not a university-wide schedule.",
    )
    term = await ensure_term(
        session,
        name=parsed.term_name,
        academic_year=parsed.academic_year,
        semester=parsed.semester,
        is_current=current,
        stats=stats,
    )

    programs: dict[str, Program] = {}
    for code, header in parsed.programs.items():
        programs[code] = await ensure_program(
            session,
            code=code,
            name_ar=strip_program_count(header),
            institution=institution,
            stats=stats,
        )
        await ensure_scope(
            session, document=document, program=programs[code], term=term, stats=stats
        )

    if regulation_document is not None and "AI" in programs:
        await ensure_program_reference(
            session,
            program=programs["AI"],
            document=regulation_document,
            notes=(
                "User-approved: the Ahliya AI program uses the Assiut University AI "
                "regulation (2022) as its academic reference. The regulation remains "
                "an Assiut University document."
            ),
            stats=stats,
        )

    for meeting in parsed.meetings:
        program = programs[meeting.program]
        locator = f"row {meeting.row}, column {meeting.col}"
        course = await _get_or_create_course(
            session,
            title=meeting.title,
            document=document,
            locator=locator,
            regulation_document=regulation_document,
            stats=stats,
        )
        await ensure_course_program(
            session,
            course=course,
            program=program,
            document=document,
            locator=locator,
            stats=stats,
        )
        section = await _ensure_section(
            session,
            course=course,
            term=term,
            program=program,
            raw_section_no=meeting.section_no,
            document=document,
            locator=locator,
            stats=stats,
        )
        await _upsert_meeting(
            session,
            section=section,
            meeting=meeting,
            document=document,
            locator=locator,
            stats=stats,
        )

    # A course taught by one program keeps an owner; a shared course does not.
    counts = (
        await session.execute(
            select(CourseProgram.course_id, func.count()).group_by(CourseProgram.course_id)
        )
    ).all()
    for course_id, program_count in counts:
        course = await session.get(Course, course_id)
        if course is None:
            continue
        if program_count == 1:
            course.owner_program_id = await session.scalar(
                select(CourseProgram.program_id).where(CourseProgram.course_id == course_id)
            )
        else:
            course.owner_program_id = None

    stats.assembly_rows_skipped = parsed.assembly_rows
    for warning in parsed.warnings:
        stats.warn(warning)

    titles = {normalize_arabic(meeting.title) for meeting in parsed.meetings}
    if {"ضمان جوده البرمجيات", "ضمان جوده البرمجيات واختبارها"} <= titles:
        stats.flag(
            "possible_duplicate_courses",
            "two Software Quality course titles differ only by 'and testing'; kept separate",
            titles=["ضمان جودة البرمجيات", "ضمان جودة البرمجيات واختبارها"],
        )
    return stats


def build_report(
    *,
    parsed: SheetParseResult,
    stats: SourceStats | None,
    source_uri: str,
) -> dict[str, Any]:
    per_program: dict[str, int] = {}
    for meeting in parsed.meetings:
        per_program[meeting.program] = per_program.get(meeting.program, 0) + 1
    return {
        "source": {
            "uri": source_uri,
            "page": SOURCE_PAGE,
            "tab": "الفرقة الرابعة",
            "academic_year": parsed.academic_year,
            "semester": parsed.semester,
            "level": parsed.level,
            "institution": parsed.institution_name,
            "faculty": parsed.faculty_name,
            "source_last_modified": None,
            "source_last_modified_available": False,
            "retrieved_at": utcnow().isoformat(),
        },
        "summary": {
            "meetings": len(parsed.meetings),
            "assembly_rows": parsed.assembly_rows,
            "per_program": per_program,
            "warnings": len(parsed.warnings),
        },
        "warnings": parsed.warnings,
        "stats": stats.as_dict() if stats is not None else None,
        "review": stats.review if stats is not None else [],
        "privacy": "no instructor field is written to this report",
    }


def write_report(payload: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def _run(args: argparse.Namespace) -> None:
    data = args.csv.read_bytes() if args.csv else fetch_sheet(args.url)
    source_uri = str(args.csv.resolve()) if args.csv else args.url
    rows = parse_csv(data)
    parsed = parse_sheet(rows)

    if args.dry_run:
        report = build_report(parsed=parsed, stats=None, source_uri=source_uri)
        if args.report:
            write_report(report, args.report)
        print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
        return

    async with session_scope() as session:
        stats = SourceStats()
        regulation_document = None
        if args.regulation:
            regulation_document, _ = await register_regulation(session, args.regulation, stats)
        stats = await ingest_schedule(
            session,
            data=data,
            source_uri=source_uri,
            parsed=parsed,
            regulation_document=regulation_document,
            current=args.current,
            stats=stats,
        )
        await session.commit()
        report = build_report(parsed=parsed, stats=stats, source_uri=source_uri)
        if args.report:
            write_report(report, args.report)
        print(json.dumps(stats.as_dict(), ensure_ascii=False, indent=2))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingest the level-4 timetable")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--csv", type=Path, help="local CSV export (preferred for repeatable runs)")
    source.add_argument("--url", default=DEFAULT_URL, help="CSV export URL")
    parser.add_argument(
        "--regulation", type=Path, help="regulation PDF for approved code provenance"
    )
    parser.add_argument("--report", type=Path, help="write a review report (no instructor names)")
    parser.add_argument(
        "--dry-run", action="store_true", help="parse and report without a database"
    )
    parser.add_argument(
        "--no-current",
        dest="current",
        action="store_false",
        help="do not mark this term as current",
    )
    parser.set_defaults(current=True)
    return parser


def main() -> None:
    asyncio.run(_run(_build_parser().parse_args()))


if __name__ == "__main__":
    main()
