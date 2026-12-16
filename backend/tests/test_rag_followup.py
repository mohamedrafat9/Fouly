"""Follow-up rewriting (pure functions, no database or network)."""

from __future__ import annotations

from uniboot.rag.pipeline import resolve_followup

ASSESSMENT_HISTORY = [{"role": "user", "content": "إمتى امتحان AI414 النهائي؟"}]


def test_followup_inherits_previous_intent_and_substitutes_code() -> None:
    rewritten = resolve_followup("What about AI451?", ASSESSMENT_HISTORY)

    assert "AI451" in rewritten
    assert "AI414" not in rewritten
    assert "امتحان" in rewritten


def test_followup_by_title_maps_to_approved_code() -> None:
    rewritten = resolve_followup("وماذا عن الرؤية بالحاسب؟", ASSESSMENT_HISTORY)

    assert "AI421" in rewritten
    assert "امتحان" in rewritten


def test_referential_followup_inherits_course_and_assessment_intent() -> None:
    history = [{"role": "user", "content": "امتحان الكمبيوتر فيجن امتى؟"}]

    rewritten = resolve_followup("هو امتى؟", history)

    assert "AI421" in rewritten
    assert "امتحان" in rewritten


def test_referential_followup_skips_a_short_course_alias_turn() -> None:
    history = [
        {"role": "user", "content": "امتحان الكمبيوتر فيجن امتى؟"},
        {"role": "assistant", "content": "لا توجد معلومات موثوقة بعد."},
        {"role": "user", "content": "CV"},
        {"role": "assistant", "content": "الرؤية بالحاسب — AI421"},
    ]

    rewritten = resolve_followup("هو امتى؟", history)

    assert "AI421" in rewritten
    assert "امتحان" in rewritten


def test_new_followup_intent_keeps_the_previous_course() -> None:
    history = [{"role": "user", "content": "امتحان الكمبيوتر فيجن امتى؟"}]

    rewritten = resolve_followup("والجدول؟", history)

    assert "AI421" in rewritten
    assert "جدول" in rewritten


def test_standalone_question_is_not_rewritten() -> None:
    query = "What is the capital of Australia?"

    assert resolve_followup(query, ASSESSMENT_HISTORY) == query


def test_question_without_history_is_not_rewritten() -> None:
    assert resolve_followup("What about AI451?", None) == "What about AI451?"


def test_chained_followup_anchors_on_last_self_contained_question() -> None:
    history = [
        {"role": "user", "content": "When is the AI414 final exam?"},
        {"role": "assistant", "content": "AI414 exam is on 2027-01-10."},
        {"role": "user", "content": "What about AI451?"},
        {"role": "assistant", "content": "AI451 exam is on 2027-01-21."},
    ]

    rewritten = resolve_followup("وماذا عن AI421؟", history)

    assert "AI421" in rewritten
    assert "AI414" not in rewritten
    assert "امتحان" in rewritten or "exam" in rewritten
