from __future__ import annotations

from datetime import date, time

from synthetic import ANNOUNCEMENT
from uniboot.academic.timeline import (
    derive_year,
    extract_events,
    redact_instructor_names,
    report_payload,
    resolve_date,
)


def test_exam_confirmation_comes_from_a_later_backreference() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    exams = {event.course_slug: event for event in result.events if event.kind == "exam"}

    assert exams["advanced_ml"].verification_status == "confirmed"
    assert exams["advanced_ml"].held_on == date(2027, 1, 10)
    assert exams["cognitive_robotics"].verification_status == "confirmed"
    assert exams["cognitive_robotics"].held_on == date(2027, 1, 21)

    # The list after the tentative cue stays tentative.
    assert exams["computer_animation"].verification_status == "tentative"
    assert exams["computer_vision"].verification_status == "tentative"
    assert exams["nlp"].verification_status == "tentative"


def test_explicit_all_exam_time_is_saved_with_its_source_quote() -> None:
    text = f"{ANNOUNCEMENT}\nكل الامتحانات من ٤ ل ٦ مساء\n"
    result = extract_events(text, term_name="2026-2027-fall")
    exams = [event for event in result.events if event.kind == "exam"]

    assert len(exams) == 5
    assert all(event.starts_at == time(16, 0) for event in exams)
    assert all(event.ends_at == time(18, 0) for event in exams)
    assert all("exam time line" in event.source_locator for event in exams)
    assert all("٤ ل ٦ مساء" in event.source_quote for event in exams)


def test_exam_time_is_not_invented_when_source_omits_it() -> None:
    result = extract_events("29/12 انيميشن\n", term_name="2026-2027-fall")
    (event,) = result.events

    assert event.starts_at is None
    assert event.ends_at is None


def test_derived_year_is_never_presented_as_explicit() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    for event in result.events:
        if event.held_on is None:
            continue
        assert event.date_basis == "derived_from_term"
        assert "year derived" in (event.notes or "")


def test_quote_and_locator_are_preserved() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    for event in result.events:
        assert event.source_quote
        assert event.source_locator.startswith("line ")


def test_confirmed_project_dates() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    projects = {
        event.course_slug: event
        for event in result.events
        if event.kind == "project_discussion" and event.course_slug != "cognitive_robotics"
    }
    assert projects["computer_vision"].verification_status == "confirmed"
    assert projects["computer_vision"].held_on == date(2026, 12, 17)
    assert projects["nlp"].verification_status == "confirmed"


def test_report_includes_explicit_exam_time() -> None:
    text = f"{ANNOUNCEMENT}\nكل الامتحانات من ٤ ل ٦ مساء\n"
    result = extract_events(text, term_name="2026-2027-fall")
    payload = report_payload(result, sha256="0" * 64, source_uri="fixture.txt")
    exam = next(event for event in result.events if event.kind == "exam")
    occurrence = next(
        row for row in payload["occurrences"] if row["occurrence_id"] == exam.occurrence_id
    )

    assert occurrence["starts_at"] == "16:00"
    assert occurrence["ends_at"] == "18:00"


def test_two_candidate_days_are_not_collapsed_into_one() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    event = next(
        event
        for event in result.events
        if event.course_slug == "advanced_ml" and event.kind == "project_discussion"
    )

    assert event.held_on is None
    assert event.verification_status == "needs_review"
    assert event.date_basis == "unknown"
    assert "19" in event.review_reason and "20" in event.review_reason


def test_relative_window_is_unscheduled() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    event = next(
        event
        for event in result.events
        if event.course_slug == "computer_animation" and event.kind == "project_discussion"
    )
    assert event.held_on is None
    assert event.verification_status == "unscheduled"


def test_two_undated_discussions_are_kept_separate() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    robotics = [
        event
        for event in result.events
        if event.course_slug == "cognitive_robotics" and event.kind == "project_discussion"
    ]
    assert len(robotics) == 2
    assert {event.sequence for event in robotics} == {1, 2}
    assert all(event.verification_status == "unscheduled" for event in robotics)
    assert all(event.held_on is None for event in robotics)


def test_wrong_weekday_is_flagged_for_review() -> None:
    text = "مشروع الرؤية بالحاسب يوم الاثنين 17/12\n"
    result = extract_events(text, term_name="2026-2027-fall")
    (event,) = result.events
    assert event.verification_status == "needs_review"
    assert "weekday" in (event.review_reason or "")


def test_duplicate_exam_statements_keep_the_stronger_status() -> None:
    text = "29/12 انيميشن\nانيميشن يوم 29/12\nالشؤون بلغتني إن دول مش هينفع يتغيرو\n"
    result = extract_events(text, term_name="2026-2027-fall")
    (event,) = [item for item in result.events if item.kind == "exam"]
    assert event.verification_status == "confirmed"
    assert "line" in event.source_locator


def test_report_summarises_every_status() -> None:
    result = extract_events(ANNOUNCEMENT, term_name="2026-2027-fall")
    payload = report_payload(result, sha256="0" * 64, source_uri="fixture.txt")

    assert payload["summary"]["event_groups"] == len({event.event_key for event in result.events})
    assert payload["summary"]["dated"] + payload["summary"]["undated"] == len(result.events)
    assert set(payload["summary"]["statuses"]) <= {
        "confirmed",
        "tentative",
        "unscheduled",
        "needs_review",
    }

    assert payload["privacy"].startswith("instructor names are redacted")


def test_derive_year_uses_the_declared_academic_term() -> None:
    assert derive_year(10, 2026) == 2026
    assert derive_year(12, 2026) == 2026
    assert derive_year(1, 2026) == 2027
    assert derive_year(8, 2026) == 2027
    assert resolve_date(5, 1, 2026) == date(2027, 1, 5)


def test_unknown_text_produces_no_events() -> None:
    result = extract_events("لا يوجد أي موعد هنا\n", term_name="2026-2027-fall")
    assert result.events == []


def test_report_quotes_redact_honorific_names() -> None:
    text = "مشروع الرؤية بالحاسب يوم الخميس 17/12، دكتور شخص ما قال كذا\n"
    result = extract_events(text, term_name="2026-2027-fall")
    payload = report_payload(result, sha256="0" * 64, source_uri="fixture.txt")
    quote = payload["occurrences"][0]["source"]["quote"]
    assert "[الاسم محجوب]" in quote
    assert "شخص" not in quote
    assert payload["privacy"].startswith("instructor names are redacted")
    # Redaction is display-only; the in-memory event keeps the exact quote.
    assert result.events[0].source_quote == text.strip()


def test_redaction_leaves_plain_text_alone() -> None:
    assert redact_instructor_names("مشروع الرؤية بالحاسب") == "مشروع الرؤية بالحاسب"
