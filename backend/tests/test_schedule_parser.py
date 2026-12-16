from __future__ import annotations

import csv
import io

import pytest

from synthetic import build_schedule_rows
from uniboot.academic.schedule import (
    SheetFormatError,
    normalize_day,
    parse_cell,
    parse_sheet,
    parse_slot,
)

# The synthetic sheet mirrors the real layout: four side-by-side program blocks,
# shared day/time columns, merged day cells and an assembly row.


def test_parse_sheet_reads_layout_and_metadata() -> None:
    result = parse_sheet(build_schedule_rows())

    assert result.institution_name == "جامعة الاختبار"
    assert result.faculty_name == "كلية الاختبار"
    assert result.academic_year == "2026-2027"
    assert result.semester == "fall"
    assert result.level == "4"
    assert result.term_name == "2026-2027-fall"
    assert result.programs == {
        "CS": "علوم الحاسب (100)",
        "IS": "نظم المعلومات (4)",
        "AI": "ذكاء اصطناعي (116)",
        "SE": "هندسة البرمجيات (160)",
    }


def test_parse_sheet_assigns_each_meeting_to_its_block() -> None:
    result = parse_sheet(build_schedule_rows())

    cs_first = next(
        meeting
        for meeting in result.meetings
        if meeting.program == "CS" and meeting.title == "مادة أ"
    )
    assert cs_first.day == "السبت"
    assert cs_first.start.hour == 9
    assert cs_first.room == "قاعة C1"

    # The blank-day continuation row still belongs to Saturday.
    continuation = next(meeting for meeting in result.meetings if meeting.title == "مادة و")
    assert continuation.day == "السبت"
    assert continuation.start.hour == 10


def test_parse_sheet_inline_room_is_not_part_of_title() -> None:
    result = parse_sheet(build_schedule_rows())
    meeting = next(meeting for meeting in result.meetings if meeting.title == "مادة ه")
    assert meeting.room == "قاعة C5"
    assert meeting.kind == "lecture"

    lab = next(meeting for meeting in result.meetings if meeting.title == "مادة د")
    assert lab.room == "معمل C4"
    assert lab.kind == "lab"


def test_parse_sheet_skips_assembly_rows() -> None:
    result = parse_sheet(build_schedule_rows())
    assert result.assembly_rows == 1
    assert all("الحضور" not in meeting.title for meeting in result.meetings)


def test_parse_sheet_rejects_a_moved_block() -> None:
    rows = build_schedule_rows()
    rows[3][2] = "برنامج آخر"
    with pytest.raises(SheetFormatError):
        parse_sheet(rows)


def test_parse_sheet_rejects_missing_term() -> None:
    rows = build_schedule_rows()
    rows[1][2] = "بدون سنة"
    with pytest.raises(SheetFormatError):
        parse_sheet(rows)


@pytest.mark.parametrize(
    ("cell", "title", "room", "kind"),
    [
        ("مادة\nم/ معلم أ\nمعمل C1", "مادة", "معمل C1", "lab"),
        ("مادة - قاعة C2\nم/ معلم ب", "مادة", "قاعة C2", "lecture"),
        ("مادة - مدرج C3", "مادة", "مدرج C3", "lecture"),
        ("مادة\nثانية", "مادة ثانية", None, "lecture"),
    ],
)
def test_parse_cell(cell: str, title: str, room: str | None, kind: str) -> None:
    parsed_title, _instructor, parsed_room, parsed_kind = parse_cell(cell)
    assert parsed_title == title
    assert parsed_room == room
    assert parsed_kind == kind


@pytest.mark.parametrize(
    ("value", "start", "end"),
    [
        ("08 - 09", (8, 0), (9, 0)),
        ("12 - 01", (12, 0), (13, 0)),
        ("01 - 02", (13, 0), (14, 0)),
        ("07 - 08", (19, 0), (20, 0)),
        ("09:30 - 10:30", (9, 30), (10, 30)),
    ],
)
def test_parse_slot(value: str, start: tuple[int, int], end: tuple[int, int]) -> None:
    parsed_start, parsed_end = parse_slot(value)
    assert (parsed_start.hour, parsed_start.minute) == start
    assert (parsed_end.hour, parsed_end.minute) == end


@pytest.mark.parametrize("value", ["25 - 26", "10 - 09", "abc", "08"])
def test_parse_slot_rejects_invalid_values(value: str) -> None:
    with pytest.raises(SheetFormatError):
        parse_slot(value)


def test_normalize_day_accepts_spelling_variants() -> None:
    assert normalize_day("الاحد") == "الأحد"
    assert normalize_day("الاربعاء") == "الأربعاء"
    with pytest.raises(SheetFormatError):
        normalize_day("يوم آخر")


def test_parse_sheet_of_csv_bytes_matches_direct_rows() -> None:
    rows = build_schedule_rows()
    buffer = io.StringIO()
    csv.writer(buffer).writerows(rows)
    reread = list(csv.reader(io.StringIO(buffer.getvalue())))
    assert parse_sheet(reread).meetings == parse_sheet(rows).meetings
