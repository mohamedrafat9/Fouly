"""Pure parser for the level-4 timetable Google Sheet export.

The sheet is a side-by-side block layout: each program has its own section
columns, while the day and time columns can be shared by two blocks.

Column positions are validated against the sheet header before any row is read.
If the layout changes, parsing fails loudly instead of assigning meetings to the
wrong program. Merged day cells are carried forward per block, which is why the
input must be the CSV export (where merged cells appear as empty strings).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import time

from uniboot.academic.catalog import clean_text

DAY_ALIASES = {
    "السبت": "السبت",
    "الاحد": "الأحد",
    "الأحد": "الأحد",
    "الاثنين": "الاثنين",
    "الإثنين": "الاثنين",
    "الثلاثاء": "الثلاثاء",
    "الأربعاء": "الأربعاء",
    "الاربعاء": "الأربعاء",
    "الخميس": "الخميس",
    "الجمعة": "الجمعة",
}

LOCATION_WORDS = ("معمل", "قاعة", "مدرج", "فصل", "مبنى")
INSTRUCTOR_RE = re.compile(r"^[أا]?\.?\s*[مد][\.\s]*[مد]?\s*\.?\s*/")
SLOT_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*$")
MAX_SLOT_MINUTES = 6 * 60
YEAR_RE = re.compile(r"(\d{4})\s*-\s*(\d{4})")
LEVEL_WORDS = {"الاول": "1", "الثاني": "2", "الثالث": "3", "الرابع": "4"}


@dataclass(frozen=True)
class Block:
    code: str
    header: str
    day_col: int
    time_col: int
    section_cols: tuple[int, ...]


BLOCKS: tuple[Block, ...] = (
    Block("CS", "علوم الحاسب", day_col=0, time_col=1, section_cols=(2, 3, 4, 5, 6)),
    Block("IS", "نظم المعلومات", day_col=8, time_col=9, section_cols=(7,)),
    Block("AI", "ذكاء اصطناعي", day_col=8, time_col=9, section_cols=(10, 11, 12, 13, 14)),
    Block(
        "SE",
        "هندسة البرمجيات",
        day_col=15,
        time_col=16,
        section_cols=(17, 18, 19, 20, 21, 22, 23, 24),
    ),
)

HEADER_ROW = 3
SECTION_ROW = 4
FIRST_DATA_ROW = 5


@dataclass
class ParsedMeeting:
    program: str
    section_no: str
    day: str
    start: time
    end: time
    title: str
    instructor: str | None
    room: str | None
    kind: str
    row: int
    col: int


@dataclass
class SheetParseResult:
    institution_name: str
    faculty_name: str
    academic_year: str
    semester: str
    level: str
    term_name: str
    programs: dict[str, str] = field(default_factory=dict)
    meetings: list[ParsedMeeting] = field(default_factory=list)
    assembly_rows: int = 0
    warnings: list[str] = field(default_factory=list)


class SheetFormatError(ValueError):
    """Raised when the sheet no longer matches the validated layout."""


def normalize_day(value: str) -> str:
    day = clean_text(value)
    if day not in DAY_ALIASES:
        raise SheetFormatError(f"unknown weekday {value!r}")
    return DAY_ALIASES[day]


def _to_hour(raw: str) -> int:
    hour = int(raw)
    if not 1 <= hour <= 12:
        raise SheetFormatError(f"invalid 12-hour clock value {raw!r}")
    return hour if 8 <= hour <= 12 else hour + 12


def parse_slot(value: str) -> tuple[time, time]:
    """Parse a timetable slot such as `08 - 09` or `12 - 01`.

    The sheet uses a wall-clock 12-hour grid without AM/PM. Teaching starts at
    08:00, so 8..12 are morning/noon and 1..7 are afternoon. `12 - 01` therefore
    means 12:00-13:00.
    """
    match = SLOT_RE.match(clean_text(value))
    if not match:
        raise SheetFormatError(f"invalid time slot {value!r}")
    start_hour, start_minute, end_hour, end_minute = match.groups()
    start = time(_to_hour(start_hour), int(start_minute or 0))
    end_hour_value = _to_hour(end_hour)
    # The grid runs 08:00 ... 12:00, 01:00 ... 08:00. `07 - 08` therefore means
    # 19:00-20:00, not 19:00-08:00.
    if end_hour_value <= start.hour:
        end_hour_value += 12
    end = time(end_hour_value, int(end_minute or 0))
    if end <= start:
        raise SheetFormatError(f"time slot does not advance: {value!r}")
    duration = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if duration > MAX_SLOT_MINUTES:
        raise SheetFormatError(f"time slot is implausibly long ({duration} min): {value!r}")
    return start, end


def parse_cell(value: str) -> tuple[str, str | None, str | None, str]:
    """Split a lesson cell into (title, instructor, room, kind).

    Two layouts occur. Some cells put the title on its own line and the room on
    the next; others put them on one line joined by ` - `, e.g.
    `قواعد البيانات المتقدمة - قاعة درس C113`. The inline form must not be read
    as a title containing a room.
    """
    lines = [clean_text(line) for line in value.splitlines() if clean_text(line)]
    title_parts: list[str] = []
    instructor: str | None = None
    room: str | None = None

    for line in lines:
        if INSTRUCTOR_RE.match(line):
            instructor = line if instructor is None else f"{instructor} {line}"
            continue
        if any(word in line for word in LOCATION_WORDS):
            head, separator, tail = line.partition(" - ")
            if separator and any(word in tail for word in LOCATION_WORDS):
                if head:
                    title_parts.append(head)
                room = tail if room is None else f"{room} {tail}"
            else:
                room = line if room is None else f"{room} {line}"
            continue
        title_parts.append(line)

    title = " ".join(part for part in title_parts if part).strip(" -")
    kind = "lab" if "معمل" in (room or "") else "lecture"
    return title, instructor, room, kind


def _cell(row: list[str], col: int) -> str:
    return row[col] if col < len(row) else ""


def _parse_metadata(rows: list[list[str]]) -> tuple[str, str, str, str, str, str]:
    if len(rows) <= FIRST_DATA_ROW:
        raise SheetFormatError("sheet is too short to contain a timetable")
    institution_line = clean_text(_cell(rows[0], 2))
    subtitle = clean_text(_cell(rows[1], 2))

    institution_name = institution_line
    faculty_name = ""
    if " - " in institution_line:
        institution_name, faculty_name = (part.strip() for part in institution_line.split(" - ", 1))

    year_match = YEAR_RE.search(subtitle)
    if not year_match:
        raise SheetFormatError("academic year is missing from the sheet title")
    academic_year = f"{year_match.group(1)}-{year_match.group(2)}"

    if "الفصل الدراسي الاول" in subtitle:
        semester = "fall"
    elif "الفصل الدراسي الثاني" in subtitle:
        semester = "spring"
    elif "الصيفي" in subtitle:
        semester = "summer"
    else:
        raise SheetFormatError("semester is missing from the sheet title")

    level = ""
    for word, number in LEVEL_WORDS.items():
        if f"المستوى {word}" in subtitle:
            level = number
            break
    if not level:
        raise SheetFormatError("level is missing from the sheet title")

    term_name = f"{academic_year}-{semester}"
    return institution_name, faculty_name, academic_year, semester, level, term_name


def _validate_layout(rows: list[list[str]]) -> None:
    for block in BLOCKS:
        header_cell = clean_text(_cell(rows[HEADER_ROW], block.section_cols[0]))
        if block.header not in header_cell:
            raise SheetFormatError(
                f"expected {block.header!r} at row {HEADER_ROW + 1}, "
                f"column {block.section_cols[0] + 1}; found {header_cell!r}"
            )
        for index, col in enumerate(block.section_cols, start=1):
            label = clean_text(_cell(rows[SECTION_ROW], col))
            if label != str(index):
                raise SheetFormatError(
                    f"{block.code} section column {col + 1} should be {index}, found {label!r}"
                )


def parse_sheet(rows: list[list[str]]) -> SheetParseResult:
    _validate_layout(rows)
    institution, faculty, year, semester, level, term = _parse_metadata(rows)

    result = SheetParseResult(
        institution_name=institution,
        faculty_name=faculty,
        academic_year=year,
        semester=semester,
        level=level,
        term_name=term,
    )
    for block in BLOCKS:
        result.programs[block.code] = clean_text(_cell(rows[HEADER_ROW], block.section_cols[0]))

    for block in BLOCKS:
        current_day: str | None = None
        for row_index in range(FIRST_DATA_ROW, len(rows)):
            row = rows[row_index]
            day_cell = clean_text(_cell(row, block.day_col))
            if day_cell:
                try:
                    current_day = normalize_day(day_cell)
                except SheetFormatError as exc:
                    result.warnings.append(f"row {row_index + 1}, {block.code}: {exc}")
                    current_day = None
                    continue

            time_cell = clean_text(_cell(row, block.time_col))
            if not time_cell:
                continue
            try:
                start, end = parse_slot(time_cell)
            except SheetFormatError as exc:
                result.warnings.append(f"row {row_index + 1}, {block.code}: {exc}")
                continue
            if current_day is None:
                result.warnings.append(
                    f"row {row_index + 1}, {block.code}: slot without a carried-forward day"
                )
                continue

            for section_index, col in enumerate(block.section_cols, start=1):
                cell = _cell(row, col)
                if not cell.strip():
                    continue
                if "الحضور في مبنى" in cell:
                    result.assembly_rows += 1
                    continue
                title, instructor, room, kind = parse_cell(cell)
                if not title:
                    result.warnings.append(
                        f"row {row_index + 1}, {block.code} section {section_index}: "
                        "cell has no course title"
                    )
                    continue
                result.meetings.append(
                    ParsedMeeting(
                        program=block.code,
                        section_no=str(section_index),
                        day=current_day,
                        start=start,
                        end=end,
                        title=title,
                        instructor=instructor,
                        room=room,
                        kind=kind,
                        row=row_index + 1,
                        col=col + 1,
                    )
                )
    return result
