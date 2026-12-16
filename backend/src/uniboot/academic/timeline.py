"""Deterministic extraction of the cohort timeline / final-exam announcement.

The text is informal and mixes three kinds of statement:

* dates that cannot change ("الشؤون بلغتني ... مش هينفع يتغيرو") -> confirmed;
* a proposed list that still awaits confirmation ("بنسبة كبيرة", "أول ما
  الجدول يتأكد") -> tentative;
* project discussions with no date or with two candidate days -> unscheduled
  or needs_review.

The extractor classifies from the wording, preserves the exact quote and never
invents a missing year, month or time. A time window is applied to exams only
when the source explicitly states it applies to all exams. Derived years are
recorded with `date_basis`, so an answer can say the year was derived rather
than written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, time

from uniboot.academic.catalog import COURSE_SPECS, clean_text, normalize_arabic

MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
WEEKDAYS = {
    normalize_arabic(name): value
    for name, value in {
        "السبت": 5,
        "الأحد": 6,
        "الاحد": 6,
        "الاثنين": 0,
        "الإثنين": 0,
        "الثلاثاء": 1,
        "الأربعاء": 2,
        "الاربعاء": 2,
        "الخميس": 3,
        "الجمعة": 4,
    }.items()
}
CONFIRMED_CUES = tuple(
    normalize_arabic(text)
    for text in ("الشؤون بلغتني", "الشئون بلغتني", "مش هينفع يتغيرو", "مش هينفع يتغير")
)
TENTATIVE_CUES = tuple(
    normalize_arabic(text) for text in ("بنسبة كبيرة", "أول ما الجدول يتأكد", "اول ما الجدول يتأكد")
)
HEDGES = tuple(
    normalize_arabic(text) for text in ("تقريبا", "احتمال", "مش عارف", "مش متأكد", "مش متاكد")
)

EXAM_LINE_RE = re.compile(r"^\s*(\d{1,2})\s*/\s*(\d{1,2})\s+(.+?)\s*$")
INLINE_DATE_RE = re.compile(r"(?:يوم|فى|في)\s*(\d{1,2})\s*/\s*(\d{1,2})")
DAY_MONTH_RE = re.compile(
    r"(\d{1,2})\s*[-/]\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
    re.IGNORECASE,
)
NUMERIC_DAY_MONTH_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})(?!\s*[/\d])")
CANDIDATE_DAYS_RE = re.compile(r"(?:يوم|فى|في)\s*(\d{1,2})\s*(?:او|أو)\s*(\d{1,2})")
EXAM_TIME_RE = re.compile(
    r"الامتحانات\s+من\s*([0-9٠-٩]{1,2})\s*(?:ل|الى|[-–])\s*"
    r"([0-9٠-٩]{1,2})\s*(صباح|مساء)"
)
PROJECT_WORDS = ("بروجيكت", "مشروع", "مناقشه")
BACKREFERENCE_WORDS = tuple(
    normalize_arabic(text) for text in ("دول", "التعديلات", "المادتين", "دى", "دي")
)
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


@dataclass(frozen=True)
class TimelineDiagnostic:
    """An event-like source line that could not become complete occurrence.

    Diagnostics are never dropped: they are surfaced in the import report so a
    silent `continue` cannot hide a real statement.
    """

    code: str
    message: str
    source_locator: str
    excerpt: str


@dataclass(frozen=True)
class TimelineEvent:
    event_key: str
    sequence: int
    kind: str
    title: str
    course_slug: str
    held_on: date | None
    date_basis: str
    verification_status: str
    source_quote: str
    source_locator: str
    review_reason: str | None = None
    notes: str | None = None
    starts_at: time | None = None
    ends_at: time | None = None
    # Day-of-month candidates when the source names days but no month; they are
    # not dates and are never promoted to one without review.
    candidate_days: tuple[int, ...] = ()

    @property
    def occurrence_id(self) -> str:
        """Stable identity: `event_key#sequence`."""
        return f"{self.event_key}#{self.sequence}"

    @property
    def course_title_ar(self) -> str:
        return next(spec.title_ar for spec in COURSE_SPECS if spec.slug == self.course_slug)

    @property
    def course_code(self) -> str | None:
        return next(spec.code for spec in COURSE_SPECS if spec.slug == self.course_slug)


@dataclass
class TimelineParseResult:
    term_name: str
    events: list[TimelineEvent] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    diagnostics: list[TimelineDiagnostic] = field(default_factory=list)

    @property
    def groups(self) -> int:
        return len({event.event_key for event in self.events})


def _exam_time_window(lines: list[str], warnings: list[str]) -> tuple[time, time, int, str] | None:
    windows: list[tuple[time, time, int, str]] = []
    for line_no, raw in enumerate(lines, start=1):
        line = clean_text(raw)
        match = EXAM_TIME_RE.search(normalize_arabic(line))
        if match is None:
            continue
        start_hour, end_hour = (int(value.translate(ARABIC_DIGITS)) for value in match.group(1, 2))
        if not (1 <= start_hour <= 12 and 1 <= end_hour <= 12):
            warnings.append(f"ignored invalid all-exams time window at line {line_no}")
            continue
        period = match.group(3)

        def to_clock(hour: int, period: str) -> time:
            if period == "مساء":
                hour = hour % 12 + 12
            else:
                hour %= 12
            return time(hour, 0)

        starts_at, ends_at = to_clock(start_hour, period), to_clock(end_hour, period)
        if ends_at <= starts_at:
            warnings.append(f"ignored reversed all-exams time window at line {line_no}")
            continue
        windows.append((starts_at, ends_at, line_no, line))

    unique_windows = {(start, end) for start, end, _, _ in windows}
    if len(unique_windows) > 1:
        warnings.append("conflicting all-exams time windows; no exam times were stored")
        return None
    return windows[0] if windows else None


def derive_year(month: int, start_year: int) -> int:
    """Academic year 2026-2027: Sep-Dec belong to 2026, Jan-Aug to 2027."""
    return start_year if month >= 9 else start_year + 1


def resolve_date(day: int, month: int, start_year: int) -> date:
    return date(derive_year(month, start_year), month, day)


INSTRUCTOR_MENTION_RE = re.compile(
    r"((?:أ\.?\s*م\.?\s*د|أ\.?\s*د|م\.?\s*م)\s*/?\s*"
    r"|(?:دكتوره?|الدكتوره?|أستاذه?)\s+"
    r"|د\s*/\s*)"
    r"([^\s،,.:;()\[\]]+(?:\s+[^\s،,.:;()\[\]]+){0,1})"
)


def redact_instructor_names(text: str) -> str:
    """Redact honorific-prefixed names from report quotes.

    The database keeps the exact quote for provenance; a report is a shareable
    review artifact and must not repeat a person's name.
    """
    return INSTRUCTOR_MENTION_RE.sub(r"\1[الاسم محجوب]", text)


def _status_rank(status: str) -> int:
    return {"confirmed": 3, "tentative": 2, "needs_review": 1, "unscheduled": 0}[status]


def _course_from_line(line: str):
    normalized = normalize_arabic(line)
    best = None
    for spec in COURSE_SPECS:
        for alias in (spec.title_ar, *spec.aliases):
            key = normalize_arabic(alias)
            if not key:
                continue
            if key.isascii():
                matched = re.search(rf"(?<![a-z]){re.escape(key)}(?![a-z])", normalized) is not None
            else:
                matched = key in normalized
            if matched and (best is None or len(key) > best[0]):
                best = (len(key), spec)
    return best[1] if best else None


def _courses_in_line(line: str) -> list:
    """All distinct catalog courses mentioned in a line, for ambiguity checks."""
    normalized = normalize_arabic(line)
    found: dict[str, object] = {}
    for spec in COURSE_SPECS:
        for alias in (spec.title_ar, *spec.aliases):
            key = normalize_arabic(alias)
            if not key:
                continue
            if key.isascii():
                matched = re.search(rf"(?<![a-z]){re.escape(key)}(?![a-z])", normalized) is not None
            else:
                matched = key in normalized
            if matched:
                found[spec.slug] = spec
                break
    return list(found.values())


def _weekday_in_line(line: str) -> int | None:
    normalized = normalize_arabic(line)
    for name, value in WEEKDAYS.items():
        if name in normalized:
            return value
    return None


def _safe_date(
    *,
    day: int,
    month: int,
    start_year: int,
    locator: str,
    excerpt: str,
    diagnostics: list[TimelineDiagnostic],
) -> date | None:
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        diagnostics.append(
            TimelineDiagnostic(
                code="invalid_date",
                message=f"day/month {day}/{month} is out of range; no date was stored",
                source_locator=locator,
                excerpt=excerpt,
            )
        )
        return None
    try:
        return resolve_date(day, month, start_year)
    except ValueError:
        diagnostics.append(
            TimelineDiagnostic(
                code="invalid_date",
                message=f"{day}/{month} is not a real calendar date; no date was stored",
                source_locator=locator,
                excerpt=excerpt,
            )
        )
        return None


def _exam_event(
    *,
    spec,
    line: str,
    line_no: int,
    day: int,
    month: int,
    start_year: int,
    status: str,
    diagnostics: list[TimelineDiagnostic],
    exam_time: tuple[time, time, int, str] | None,
) -> TimelineEvent | None:
    locator = f"line {line_no}"
    resolved = _safe_date(
        day=day,
        month=month,
        start_year=start_year,
        locator=locator,
        excerpt=clean_text(line),
        diagnostics=diagnostics,
    )
    if resolved is None:
        return None
    review = None
    if status == "tentative":
        review = "listed in the proposed schedule; the announcement says it is not confirmed yet"
    source_quote = clean_text(line)
    source_locator = locator
    notes = "year derived from the declared 2026-2027 academic term; the source omits the year"
    starts_at = ends_at = None
    if exam_time is not None:
        starts_at, ends_at, time_line, time_quote = exam_time
        source_quote = f"{source_quote}\n{time_quote}"
        source_locator = f"{source_locator}, exam time line {time_line}"
        notes += f"; all-exams time is explicitly stated at line {time_line}"
    return TimelineEvent(
        event_key=f"exam:{spec.slug}",
        sequence=1,
        kind="exam",
        title=f"امتحان نهائي - {spec.title_ar}",
        course_slug=spec.slug,
        held_on=resolved,
        starts_at=starts_at,
        ends_at=ends_at,
        date_basis="derived_from_term",
        verification_status=status,
        source_quote=source_quote,
        source_locator=source_locator,
        review_reason=review,
        notes=notes,
    )


def _project_event(
    *,
    spec,
    line: str,
    line_no: int,
    start_year: int,
    diagnostics: list[TimelineDiagnostic],
) -> TimelineEvent | None:
    normalized = normalize_arabic(line)
    weekday = _weekday_in_line(line)
    hedged = any(hedge in normalized for hedge in HEDGES)
    locator = f"line {line_no}"

    match = DAY_MONTH_RE.search(line)
    numeric = NUMERIC_DAY_MONTH_RE.search(line) if match is None else None
    if match or numeric:
        if match:
            day = int(match.group(1))
            month = MONTHS[match.group(2).lower()]
        else:
            day = int(numeric.group(1))
            month = int(numeric.group(2))
        resolved = _safe_date(
            day=day,
            month=month,
            start_year=start_year,
            locator=locator,
            excerpt=clean_text(line),
            diagnostics=diagnostics,
        )
        if resolved is None:
            return None
        review = None
        status = "tentative" if hedged else "confirmed"
        if weekday is not None and resolved.weekday() != weekday:
            status = "needs_review"
            review = (
                f"weekday in the source does not match {resolved.isoformat()}; "
                "the date needs a human check"
            )
        elif hedged:
            review = "the source hedges the date"
        return TimelineEvent(
            event_key=f"project:{spec.slug}",
            sequence=1,
            kind="project_discussion",
            title=f"مناقشة مشروع {spec.title_ar}",
            course_slug=spec.slug,
            held_on=resolved,
            date_basis="derived_from_term",
            verification_status=status,
            source_quote=clean_text(line),
            source_locator=locator,
            review_reason=review,
            notes="year derived from the declared 2026-2027 academic term",
        )

    candidates = CANDIDATE_DAYS_RE.search(line)
    if candidates:
        # The two candidate days have no month, so they cannot be stored as a
        # date. They are kept as structured candidates for review.
        candidate_days = (int(candidates.group(1)), int(candidates.group(2)))
        return TimelineEvent(
            event_key=f"project:{spec.slug}",
            sequence=1,
            kind="project_discussion",
            title=f"مناقشة مشروع {spec.title_ar}",
            course_slug=spec.slug,
            held_on=None,
            date_basis="unknown",
            verification_status="needs_review",
            source_quote=clean_text(line),
            source_locator=locator,
            review_reason=(
                f"two candidate days ({candidates.group(1)} or {candidates.group(2)}) "
                "and no month is stated; no single date is stored"
            ),
            candidate_days=candidate_days,
        )

    if not any(word in normalized for word in PROJECT_WORDS):
        return None

    reason = "no calendar date is stated"
    if "الاسبوع" in normalized:
        reason = "only a relative window is stated ('this week' / 'last practical day'), not a date"
    return TimelineEvent(
        event_key=f"project:{spec.slug}",
        sequence=1,
        kind="project_discussion",
        title=f"مناقشة مشروع {spec.title_ar}",
        course_slug=spec.slug,
        held_on=None,
        date_basis="unknown",
        verification_status="unscheduled",
        source_quote=clean_text(line),
        source_locator=locator,
        review_reason=reason,
    )


def extract_events(text: str, *, term_name: str) -> TimelineParseResult:
    start_year = int(term_name.split("-", 1)[0])
    result = TimelineParseResult(term_name=term_name)
    exams: dict[tuple[str, date], TimelineEvent] = {}
    projects: list[TimelineEvent] = []
    lines = text.splitlines()
    exam_time = _exam_time_window(lines, result.warnings)

    # Cue positions are evaluated both forward and backward. In this source the
    # decisive sentence ("الشؤون بلغتني ... دول مش هينفع يتغيرو") comes *after*
    # the two dates it confirms and refers back to them.
    cues: list[tuple[int, str, bool]] = []
    blank_lines = {index for index, raw in enumerate(lines, start=1) if not clean_text(raw)}
    for index, raw in enumerate(lines, start=1):
        normalized = normalize_arabic(clean_text(raw))
        if not normalized:
            continue
        backreference = any(word in normalized for word in BACKREFERENCE_WORDS)
        if any(cue in normalized for cue in CONFIRMED_CUES):
            cues.append((index, "confirmed", backreference))
        if any(cue in normalized for cue in TENTATIVE_CUES):
            cues.append((index, "tentative", backreference))

    def exam_status(line_no: int) -> str:
        paragraph_end = next(
            (index for index in sorted(blank_lines) if index > line_no), len(lines) + 1
        )
        if any(
            kind == "confirmed" and backreference and line_no < index < paragraph_end
            for index, kind, backreference in cues
        ):
            return "confirmed"
        tentative_before = [
            index for index, kind, _ in cues if kind == "tentative" and index < line_no
        ]
        confirmed_before = [
            index for index, kind, _ in cues if kind == "confirmed" and index < line_no
        ]
        if confirmed_before and (
            not tentative_before or max(confirmed_before) > max(tentative_before)
        ):
            return "confirmed"
        return "tentative"

    for line_no, raw in enumerate(lines, start=1):
        line = clean_text(raw)
        if not line:
            continue
        normalized = normalize_arabic(line)
        locator = f"line {line_no}"

        # One-line exam list item: "29/12 انيميشن".
        list_item = EXAM_LINE_RE.match(line)
        if list_item:
            mentioned = _courses_in_line(list_item.group(3))
            if len(mentioned) > 1:
                result.diagnostics.append(
                    TimelineDiagnostic(
                        code="ambiguous_course",
                        message=(
                            "an exam line matches several catalog courses: "
                            + ", ".join(spec.title_ar for spec in mentioned)
                        ),
                        source_locator=locator,
                        excerpt=line,
                    )
                )
                continue
            spec = _course_from_line(list_item.group(3))
            if spec is None:
                result.diagnostics.append(
                    TimelineDiagnostic(
                        code="unresolved_course",
                        message="an exam line names a date but no reviewed catalog course",
                        source_locator=locator,
                        excerpt=line,
                    )
                )
                continue
            status = exam_status(line_no)
            event = _exam_event(
                spec=spec,
                line=line,
                line_no=line_no,
                day=int(list_item.group(1)),
                month=int(list_item.group(2)),
                start_year=start_year,
                status=status,
                diagnostics=result.diagnostics,
                exam_time=exam_time,
            )
            if event is not None:
                key = (spec.slug, event.held_on)  # type: ignore[arg-type]
                previous = exams.get(key)
                if previous is None:
                    exams[key] = event
                else:
                    stronger = (
                        event
                        if _status_rank(event.verification_status)
                        > _status_rank(previous.verification_status)
                        else previous
                    )
                    weaker = previous if stronger is event else event
                    exams[key] = TimelineEvent(
                        **{
                            **stronger.__dict__,
                            "source_locator": f"{stronger.source_locator}, {weaker.source_locator}",
                            "notes": (
                                f"{stronger.notes}; also stated at {weaker.source_locator} "
                                "with weaker confirmation"
                            ),
                        }
                    )
            continue

        # Inline confirmed line: "تعلم الاله المتقدم يوم 10/1".
        inline = INLINE_DATE_RE.search(line)
        if inline and "الجدول" not in normalized:
            mentioned = _courses_in_line(line)
            if len(mentioned) > 1:
                result.diagnostics.append(
                    TimelineDiagnostic(
                        code="ambiguous_course",
                        message=(
                            "an inline date matches several catalog courses: "
                            + ", ".join(spec.title_ar for spec in mentioned)
                        ),
                        source_locator=locator,
                        excerpt=line,
                    )
                )
                continue
            spec = _course_from_line(line)
            if spec is None:
                result.diagnostics.append(
                    TimelineDiagnostic(
                        code="unresolved_course",
                        message="an inline date names a course that is not in the reviewed catalog",
                        source_locator=locator,
                        excerpt=line,
                    )
                )
                continue
            status = exam_status(line_no)
            event = _exam_event(
                spec=spec,
                line=line,
                line_no=line_no,
                day=int(inline.group(1)),
                month=int(inline.group(2)),
                start_year=start_year,
                status=status,
                diagnostics=result.diagnostics,
                exam_time=exam_time,
            )
            if event is not None:
                key = (spec.slug, event.held_on)  # type: ignore[arg-type]
                previous = exams.get(key)
                if previous is None:
                    exams[key] = event
                elif _status_rank(event.verification_status) > _status_rank(
                    previous.verification_status
                ):
                    exams[key] = TimelineEvent(
                        **{
                            **event.__dict__,
                            "source_locator": f"{event.source_locator}, {previous.source_locator}",
                        }
                    )
            continue

        if not any(word in normalized for word in PROJECT_WORDS):
            continue
        spec = _course_from_line(line)
        if spec is None:
            continue

        # Robotics explicitly has two discussions: during the practical week and
        # after the final exam. Preserve them as two distinct occurrences.
        if "مناقشتين" in normalized:
            base_reason = (
                "the source says there are two discussions (during the practical week "
                "and after the final) but gives no date for either"
            )
            for sequence, phase in ((1, "أيام العملي"), (2, "بعد الفاينل")):
                projects.append(
                    TimelineEvent(
                        event_key="project:cognitive_robotics",
                        sequence=sequence,
                        kind="project_discussion",
                        title=f"مناقشة مشروع {spec.title_ar} ({phase})",
                        course_slug=spec.slug,
                        held_on=None,
                        date_basis="unknown",
                        verification_status="unscheduled",
                        source_quote=line,
                        source_locator=f"line {line_no}",
                        review_reason=base_reason,
                    )
                )
            continue

        event = _project_event(
            spec=spec,
            line=line,
            line_no=line_no,
            start_year=start_year,
            diagnostics=result.diagnostics,
        )
        if event is not None:
            projects.append(event)

    exam_events = sorted(exams.values(), key=lambda item: item.held_on or date.max)
    result.events = exam_events + projects

    # Surface duplicate occurrences the parser itself produced (the same
    # event_key + sequence twice) instead of silently keeping both.
    seen: dict[str, int] = {}
    for event in result.events:
        seen[event.occurrence_id] = seen.get(event.occurrence_id, 0) + 1
    for occurrence_id, count in seen.items():
        if count > 1:
            result.warnings.append(
                f"parser produced {count} occurrences for {occurrence_id}; "
                "the importer keeps one and reports the rest"
            )
    return result


def report_payload(
    result: TimelineParseResult,
    *,
    sha256: str,
    source_uri: str,
    outcomes: dict[str, dict] | None = None,
    stats: dict | None = None,
) -> dict:
    """Occurrence-level report.

    Without `outcomes` this is a pure parse report: every occurrence is listed
    with `outcome=None` because nothing has been written. The importer passes
    `outcomes` keyed by `event_key#sequence` and the summary then reconciles
    `extracted = inserted + updated + unchanged + deferred + rejected +
    unresolved`.
    """
    statuses: dict[str, int] = {}
    for event in result.events:
        statuses[event.verification_status] = statuses.get(event.verification_status, 0) + 1

    occurrences = []
    for event in result.events:
        outcome = (outcomes or {}).get(event.occurrence_id)
        occurrences.append(
            {
                "occurrence_id": event.occurrence_id,
                "event_key": event.event_key,
                "sequence": event.sequence,
                "kind": event.kind,
                "title": event.title,
                "course": {
                    "slug": event.course_slug,
                    "title_ar": event.course_title_ar,
                    "catalog_code": event.course_code,
                    "persisted_code": (outcome or {}).get("persisted_code"),
                },
                "held_on": event.held_on.isoformat() if event.held_on else None,
                "starts_at": event.starts_at.isoformat(timespec="minutes")
                if event.starts_at
                else None,
                "ends_at": event.ends_at.isoformat(timespec="minutes") if event.ends_at else None,
                "date_basis": event.date_basis,
                "verification_status": event.verification_status,
                "verification_source": (outcome or {}).get(
                    "verification_source", "source_statement"
                ),
                "source_state": (outcome or {}).get("source_state", "present"),
                "source": {
                    "document_id": (outcome or {}).get("document_id"),
                    "uri": source_uri,
                    "locator": event.source_locator,
                    "quote": redact_instructor_names(event.source_quote),
                },
                "review_reason": event.review_reason,
                "notes": event.notes,
                "candidate_days": list(event.candidate_days),
                "outcome": (outcome or {}).get("outcome"),
                "persisted": (outcome or {}).get("persisted"),
                "assessment_id": (outcome or {}).get("assessment_id"),
                "existing_assessment_id": (outcome or {}).get("existing_assessment_id"),
                "reason": (outcome or {}).get("reason"),
            }
        )

    summary: dict = {
        "event_groups": result.groups,
        "occurrences": len(result.events),
        # Every extracted statement (occurrence or unresolved line) gets one
        # outcome, so the reconciliation equation can balance.
        "extracted": len(result.events) + len(result.diagnostics),
        "unresolved_statements": len(result.diagnostics),
        "dated": sum(1 for event in result.events if event.held_on is not None),
        "undated": sum(1 for event in result.events if event.held_on is None),
        "statuses": statuses,
        "warnings": len(result.warnings),
        "diagnostics": len(result.diagnostics),
    }
    if stats is not None:
        summary["reconciliation"] = stats.get("reconciliation", stats)

    review_items = [
        {
            "occurrence_id": event.occurrence_id,
            "verification_status": event.verification_status,
            "review_reason": event.review_reason,
        }
        for event in result.events
        if event.verification_status in {"needs_review", "unscheduled"}
    ]

    return {
        "source": {
            "uri": source_uri,
            "sha256": sha256,
            "term": result.term_name,
            "source_last_modified_available": False,
        },
        "summary": summary,
        "occurrences": occurrences,
        "review_items": review_items,
        # True parse failures: an event-like line that became no occurrence.
        "unresolved_occurrences": [
            {
                "code": diagnostic.code,
                "message": diagnostic.message,
                "source_locator": diagnostic.source_locator,
                "excerpt": redact_instructor_names(diagnostic.excerpt),
            }
            for diagnostic in result.diagnostics
        ],
        "diagnostics": [
            {
                "code": diagnostic.code,
                "message": diagnostic.message,
                "source_locator": diagnostic.source_locator,
                "excerpt": redact_instructor_names(diagnostic.excerpt),
            }
            for diagnostic in result.diagnostics
        ],
        "warnings": result.warnings,
        "stats": stats,
        "privacy": "instructor names are redacted from source quotes in this report",
    }


__all__ = [
    "TimelineDiagnostic",
    "TimelineEvent",
    "TimelineParseResult",
    "derive_year",
    "extract_events",
    "redact_instructor_names",
    "report_payload",
    "resolve_date",
]
