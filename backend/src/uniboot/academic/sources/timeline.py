"""Ingest the cohort timeline / final-exam TXT announcement.

Identity is `(course_id, term_id, event_key, sequence)`. Title, date, time and
verification status are mutable attributes, so a wording or date correction
updates the same occurrence instead of inserting a second row. Every extracted
occurrence receives exactly one outcome:

    extracted = inserted + updated + unchanged + deferred + rejected + unresolved

Disappeared occurrences are never deleted: they keep their row and are marked
`source_state='source_removed'` for review.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select

from uniboot.academic.catalog import SPEC_BY_SLUG
from uniboot.academic.models import Assessment, Course, Document
from uniboot.academic.sources.common import (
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
from uniboot.academic.timeline import (
    TimelineEvent,
    extract_events,
    report_payload,
)

INSTITUTION_CODE = "AHU"
INSTITUTION_NAME_AR = "جامعة أسيوط الأهلية"
INSTITUTION_NAME_EN = "Assiut Ahliya University"
AI_PROGRAM_CODE = "AI"
AI_PROGRAM_NAME_AR = "الذكاء الاصطناعي"
DEFAULT_TERM = "2026-2027-fall"

_STATUS_RANK = {"confirmed": 3, "tentative": 2, "needs_review": 1, "unscheduled": 0}
# Mutable, source-derived fields. Never identity.
_UPDATABLE = (
    "title",
    "held_on",
    "starts_at",
    "ends_at",
    "date_basis",
    "review_reason",
    "notes",
    "source_quote",
)


class EventRejected(ValueError):
    """A resolved occurrence violates a domain rule and must not be stored."""


def validate_event(event: TimelineEvent) -> None:
    """Reject occurrences that would contradict the documented semantics."""
    if event.sequence < 1:
        raise EventRejected("sequence must be positive")
    if event.held_on is None and event.date_basis != "unknown":
        raise EventRejected("an undated occurrence must use date_basis='unknown'")
    if event.held_on is not None and event.date_basis == "unknown":
        raise EventRejected("a dated occurrence must state its date basis")
    if event.verification_status == "confirmed" and event.held_on is None:
        raise EventRejected("a confirmed occurrence must have a date")
    if event.verification_status == "unscheduled" and event.held_on is not None:
        raise EventRejected("an unscheduled occurrence must not have a date")
    if event.verification_status not in _STATUS_RANK:
        raise EventRejected(f"unknown verification status {event.verification_status!r}")


def decide_status(
    *, existing_status: str, existing_source: str, incoming_status: str
) -> tuple[str, str, str | None]:
    """Resolve the status a statement is allowed to set.

    Returns `(status, verification_source, note)`. A weaker statement never
    silently downgrades a confirmed or user-confirmed status.
    """
    existing_rank = _STATUS_RANK.get(existing_status, 0)
    incoming_rank = _STATUS_RANK.get(incoming_status, 0)

    if existing_source == "user_confirmed":
        if incoming_rank >= existing_rank:
            return incoming_status, "source_statement", None
        return (
            existing_status,
            "user_confirmed",
            "kept user-confirmed status; the new source statement is weaker",
        )
    if existing_status == "confirmed" and incoming_rank < existing_rank:
        return (
            existing_status,
            existing_source,
            "kept the confirmed status; the new source statement is weaker",
        )
    return incoming_status, "source_statement", None


async def _adopt_legacy_row(
    session: Any,
    *,
    event: TimelineEvent,
    course: Course,
    term: Any,
) -> Assessment | None:
    """Adopt a pre-identity row written before migration 0003.

    The migration marks such rows `legacy:<kind>:<short id>`. Adoption happens
    only when exactly one legacy row matches the occurrence by kind + title, so
    history is preserved without guessing.
    """
    candidates = list(
        (
            await session.scalars(
                select(Assessment).where(
                    Assessment.course_id == course.id,
                    Assessment.term_id == term.id,
                    Assessment.kind == event.kind,
                    Assessment.event_key.like("legacy:%"),
                    Assessment.title == event.title,
                )
            )
        ).all()
    )
    if len(candidates) != 1:
        return None
    row = candidates[0]
    row.event_key = event.event_key
    row.sequence = event.sequence
    return row


async def _upsert_event(
    session: Any,
    *,
    event: TimelineEvent,
    course: Course,
    term: Any,
    document: Document,
    stats: SourceStats,
) -> tuple[Assessment, str, list[str]]:
    """Insert or update one occurrence and return `(row, outcome, changed)`."""
    existing = await session.scalar(
        select(Assessment).where(
            Assessment.course_id == course.id,
            Assessment.term_id == term.id,
            Assessment.event_key == event.event_key,
            Assessment.sequence == event.sequence,
        )
    )

    if existing is None:
        adopted = await _adopt_legacy_row(session, event=event, course=course, term=term)
        if adopted is not None:
            existing = adopted
            stats.flag(
                "legacy_row_adopted",
                "adopted a pre-identity assessment row into the stable occurrence identity",
                occurrence_id=event.occurrence_id,
                assessment_id=str(adopted.id),
            )

    if existing is None:
        row = Assessment(
            course_id=course.id,
            term_id=term.id,
            kind=event.kind,
            event_key=event.event_key,
            sequence=event.sequence,
            title=event.title,
            held_on=event.held_on,
            starts_at=event.starts_at,
            ends_at=event.ends_at,
            verification_status=event.verification_status,
            verification_source="source_statement",
            date_basis=event.date_basis,
            source_state="present",
            review_reason=event.review_reason,
            notes=event.notes,
            source_quote=event.source_quote,
            source_document_id=document.id,
            source_locator=event.source_locator,
        )
        session.add(row)
        await session.flush()
        stats.assessments_created += 1
        return row, "inserted", []

    status, status_source, status_note = decide_status(
        existing_status=existing.verification_status,
        existing_source=existing.verification_source,
        incoming_status=event.verification_status,
    )

    changed_fields: list[str] = []
    for attribute in _UPDATABLE:
        value = getattr(event, attribute, None)
        if getattr(existing, attribute) != value:
            setattr(existing, attribute, value)
            changed_fields.append(attribute)
    if existing.verification_status != status:
        existing.verification_status = status
        changed_fields.append("verification_status")
    if existing.verification_source != status_source:
        existing.verification_source = status_source
        changed_fields.append("verification_source")
    if existing.source_state != "present":
        existing.source_state = "present"
        changed_fields.append("source_state")
    if existing.source_document_id != document.id:
        existing.source_document_id = document.id
        changed_fields.append("source_document_id")
    if existing.source_locator != event.source_locator:
        existing.source_locator = event.source_locator
        changed_fields.append("source_locator")

    if status_note:
        stats.flag(
            "status_downgrade_blocked",
            status_note,
            occurrence_id=event.occurrence_id,
            assessment_id=str(existing.id),
            kept_status=status,
            incoming_status=event.verification_status,
        )

    if changed_fields:
        stats.assessments_updated += 1
        return existing, "updated", changed_fields
    stats.assessments_unchanged += 1
    return existing, "unchanged", []


async def mark_disappeared(
    session: Any,
    *,
    source_uri: str,
    term: Any,
    seen: set[tuple[str, int]],
    stats: SourceStats,
) -> None:
    """Flag occurrences that an earlier snapshot of this source contained.

    Rows are never deleted. Only rows that came from the same source URI and
    term are considered, so a different announcement cannot mark unrelated
    events. The course is deliberately not used as a filter: when a course's
    only event disappears it is still absent from the new snapshot.

    Only rows that are still `present` are downgraded. A row already marked
    `source_removed` is not re-flagged, and a row whose identity is present in
    the new snapshot is restored by `_upsert_event`.
    """
    rows = list(
        (
            await session.scalars(
                select(Assessment)
                .join(Document, Assessment.source_document_id == Document.id)
                .where(
                    Document.source_uri == source_uri,
                    Assessment.term_id == term.id,
                )
            )
        ).all()
    )
    for row in rows:
        if (row.event_key, row.sequence) in seen:
            continue
        if row.source_state == "source_removed":
            continue
        row.source_state = "source_removed"
        row.review_reason = (
            "not present in the current snapshot of this announcement; the earlier "
            "statement and its provenance are retained for review"
        )
        stats.events_removed += 1
        stats.flag(
            "occurrence_missing_from_source",
            "an occurrence from an earlier snapshot is absent; kept and flagged",
            occurrence_id=f"{row.event_key}#{row.sequence}",
            assessment_id=str(row.id),
            verification_status=row.verification_status,
        )


async def ingest_timeline(
    session: Any,
    *,
    text: str,
    data: bytes,
    source_uri: str,
    term_name: str = DEFAULT_TERM,
    regulation_document: Document | None = None,
    current: bool = True,
    stats: SourceStats | None = None,
) -> tuple[SourceStats, Any]:
    stats = stats or SourceStats()
    result = extract_events(text, term_name=term_name)
    digest = hashlib.sha256(data).hexdigest()

    institution = await ensure_institution(
        session,
        code=INSTITUTION_CODE,
        name_ar=INSTITUTION_NAME_AR,
        name_en=INSTITUTION_NAME_EN,
        stats=stats,
    )
    document, _ = await register_document(
        session,
        data=data,
        source_uri=source_uri,
        source_type="txt",
        document_type="announcement",
        title="Projects timeline and final exams (cohort announcement)",
        institution=institution,
        stats=stats,
        source_updated_at=None,
        metadata={
            "sha256": digest,
            "term": term_name,
            "event_groups": result.groups,
            "occurrences": len(result.events),
            "public_last_modified_available": False,
        },
        notes=(
            "Informal cohort announcement. Classification is per statement; "
            "no year is invented and no general time range is attached per event."
        ),
    )
    term = await ensure_term(
        session,
        name=term_name,
        academic_year=term_name.rsplit("-", 1)[0],
        semester=term_name.rsplit("-", 1)[-1],
        is_current=current,
        stats=stats,
    )
    program = await ensure_program(
        session,
        code=AI_PROGRAM_CODE,
        name_ar=AI_PROGRAM_NAME_AR,
        institution=institution,
        stats=stats,
    )
    await ensure_scope(session, document=document, program=program, term=term, stats=stats)
    if regulation_document is not None:
        await ensure_program_reference(
            session,
            program=program,
            document=regulation_document,
            notes=(
                "User-approved academic reference: Assiut University AI regulation (2022) "
                "is used for the Ahliya AI program; issuer identity is unchanged."
            ),
            stats=stats,
        )

    seen: set[tuple[str, int]] = set()

    for event in result.events:
        spec = SPEC_BY_SLUG.get(event.course_slug)
        if spec is None:
            stats.assessments_unresolved += 1
            stats.record(
                "unresolved",
                occurrence_id=event.occurrence_id,
                event_key=event.event_key,
                sequence=event.sequence,
                document_id=str(document.id),
                persisted=False,
                assessment_id=None,
                existing_assessment_id=None,
                verification_source=None,
                source_state="unmatched",
                reason=f"no reviewed catalog course for slug {event.course_slug!r}",
            )
            stats.warn(f"unresolved occurrence {event.occurrence_id}: unknown course spec")
            continue

        if (event.event_key, event.sequence) in seen:
            stats.deferred_events += 1
            stats.record(
                "deferred",
                occurrence_id=event.occurrence_id,
                event_key=event.event_key,
                sequence=event.sequence,
                document_id=str(document.id),
                persisted=False,
                persisted_code=spec.code,
                assessment_id=None,
                existing_assessment_id=None,
                verification_source=None,
                source_state="unmatched",
                reason="the source produced the same occurrence identity twice",
            )
            stats.flag(
                "duplicate_occurrence_in_source",
                "two statements collapsed onto the same identity; only the first is stored",
                occurrence_id=event.occurrence_id,
                locator=event.source_locator,
            )
            continue

        try:
            validate_event(event)
        except EventRejected as exc:
            stats.assessments_rejected += 1
            stats.record(
                "rejected",
                occurrence_id=event.occurrence_id,
                event_key=event.event_key,
                sequence=event.sequence,
                document_id=str(document.id),
                persisted=False,
                persisted_code=spec.code,
                assessment_id=None,
                existing_assessment_id=None,
                verification_source=None,
                source_state="unmatched",
                reason=str(exc),
            )
            stats.warn(f"rejected occurrence {event.occurrence_id}: {exc}")
            continue

        course, _ = await ensure_course(
            session,
            spec=spec,
            source_title=spec.title_ar,
            document=document,
            locator=event.source_locator,
            stats=stats,
            regulation_document=regulation_document,
        )
        await ensure_course_program(
            session,
            course=course,
            program=program,
            document=document,
            locator=event.source_locator,
            stats=stats,
        )
        seen.add((event.event_key, event.sequence))

        row, outcome, changed_fields = await _upsert_event(
            session,
            event=event,
            course=course,
            term=term,
            document=document,
            stats=stats,
        )
        stats.record(
            outcome,
            occurrence_id=event.occurrence_id,
            event_key=event.event_key,
            sequence=event.sequence,
            document_id=str(document.id),
            persisted=True,
            persisted_code=course.code,
            assessment_id=str(row.id),
            existing_assessment_id=str(row.id),
            verification_source=row.verification_source,
            source_state=row.source_state,
            reason=None,
            changed_fields=changed_fields or None,
        )

    # Event-like statements that never became an occurrence (unknown or
    # ambiguous course, invalid date) are still accounted for, never dropped.
    for diagnostic in result.diagnostics:
        stats.assessments_unresolved += 1
        stats.record(
            "unresolved",
            occurrence_id=None,
            event_key=None,
            sequence=None,
            document_id=str(document.id),
            persisted=False,
            assessment_id=None,
            existing_assessment_id=None,
            verification_source=None,
            source_state="unmatched",
            reason=diagnostic.message,
            locator=diagnostic.source_locator,
            code=diagnostic.code,
        )
        stats.warn(f"unresolved statement at {diagnostic.source_locator}: {diagnostic.message}")

    await mark_disappeared(
        session,
        source_uri=source_uri,
        term=term,
        seen=seen,
        stats=stats,
    )

    return stats, result


def write_report(payload: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _outcome_map(stats: SourceStats) -> dict[str, dict]:
    return {
        item["occurrence_id"]: item
        for item in stats.outcomes
        if item.get("occurrence_id") is not None
    }


async def _run(args: argparse.Namespace) -> int:
    data = args.text.read_bytes()
    text = data.decode("utf-8-sig")
    source_uri = str(args.text.resolve())

    if args.dry_run:
        result = extract_events(text, term_name=args.term)
        payload = report_payload(
            result,
            sha256=hashlib.sha256(data).hexdigest(),
            source_uri=source_uri,
        )
        if args.report:
            write_report(payload, args.report)
        print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))
        return 0

    async with session_scope() as session:
        # One shared stats object so document registration and assessment counts
        # are reported together.
        stats = SourceStats()
        regulation_document = None
        if args.regulation:
            regulation_document, _ = await register_regulation(session, args.regulation, stats)
        stats, result = await ingest_timeline(
            session,
            text=text,
            data=data,
            source_uri=source_uri,
            term_name=args.term,
            regulation_document=regulation_document,
            current=args.current,
            stats=stats,
        )
        await session.commit()
        stats_payload = stats.as_dict()
        stats_payload["reconciliation"] = stats.reconciliation()
        payload = report_payload(
            result,
            sha256=hashlib.sha256(data).hexdigest(),
            source_uri=source_uri,
            outcomes=_outcome_map(stats),
            stats=stats_payload,
        )
        payload["retrieved_at"] = utcnow().isoformat()
        payload["strict"] = bool(args.strict)
        if args.report:
            write_report(payload, args.report)
        print(json.dumps(payload["summary"], ensure_ascii=False, indent=2))

        reconciliation = stats.reconciliation()
        incomplete = (
            reconciliation["deferred"] + reconciliation["rejected"] + reconciliation["unresolved"]
        )
        if not reconciliation["balanced"]:
            print("report does not balance", file=sys.stderr)
            return 2
        if args.strict and incomplete:
            print(
                f"strict mode: {incomplete} occurrence(s) were not persisted",
                file=sys.stderr,
            )
            return 2
        return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ingest the cohort timeline announcement")
    parser.add_argument("--text", type=Path, required=True)
    parser.add_argument("--term", default=DEFAULT_TERM)
    parser.add_argument("--regulation", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero if any occurrence is deferred, rejected or unresolved",
    )
    parser.add_argument("--no-current", dest="current", action="store_false")
    parser.set_defaults(current=True)
    return parser


def main() -> None:
    raise SystemExit(asyncio.run(_run(_build_parser().parse_args())))


if __name__ == "__main__":
    main()
