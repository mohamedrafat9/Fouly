"""Routing regressions for identity, course abbreviations and missing data.

These tests exercise the same `prepare` entry point the chat route uses, but
replace the SQL/retrieval boundary with fakes so they need no database.
"""

from __future__ import annotations

import pytest

from uniboot.academic.catalog import SPEC_BY_SLUG
from uniboot.core.config import Settings
from uniboot.rag import pipeline
from uniboot.rag.answer import PreparedAnswer, _format_structured, stream_answer
from uniboot.rag.general import (
    CAPABILITY_ANSWER,
    GREETING_ANSWER,
    IDENTITY_ANSWER,
    detect_general_intent,
)
from uniboot.rag.structured import (
    StructuredAnswer,
    _resolve_query_course,
    assessment_focus,
    detect_structured_intent,
    missing_assessment_note,
)


def _settings() -> Settings:
    return Settings(_env_file=None, llm_provider="dev-extractive", embedding_provider="hashing")


async def _prepare(query: str, *, history=None):
    return await pipeline.prepare(
        None,
        settings=_settings(),
        query=query,
        owner_id=None,
        history=history,
    )


def test_identity_and_capability_intents_are_detected() -> None:
    assert detect_general_intent("انت مين؟") == "identity"
    assert detect_general_intent("إنت بتقدر تساعدني في إيه؟") == "capability"


def test_greeting_is_not_an_academic_retrieval_question() -> None:
    assert detect_general_intent("السلام عليكم") == "greeting"


def test_short_greetings_are_detected_without_matching_longer_questions() -> None:
    assert detect_general_intent("أهلا") == "greeting"
    assert detect_general_intent("السلام عليكم") == "greeting"
    assert detect_general_intent("أهلا، عندي سؤال عن الامتحان") is None


async def test_identity_question_gets_predefined_answer_without_retrieval(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise AssertionError("retrieval must not run for an identity question")

    monkeypatch.setattr(pipeline, "_safe_retrieve", fail)
    prepared = await _prepare("انت مين؟")

    assert prepared.mode == "general"
    assert prepared.fallback_text == IDENTITY_ANSWER
    assert prepared.structured is None
    assert prepared.chunks == []


async def test_greeting_gets_predefined_answer_without_retrieval(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise AssertionError("retrieval must not run for a greeting")

    monkeypatch.setattr(pipeline, "_safe_retrieve", fail)
    prepared = await _prepare("أهلا")

    assert prepared.mode == "general"
    assert prepared.fallback_text == GREETING_ANSWER


async def test_capability_question_gets_predefined_answer_without_retrieval(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise AssertionError("retrieval must not run for a capability question")

    monkeypatch.setattr(pipeline, "_safe_retrieve", fail)
    prepared = await _prepare("إنت بتقدر تساعدني في إيه؟")

    assert prepared.mode == "general"
    assert prepared.fallback_text == CAPABILITY_ANSWER


@pytest.mark.parametrize(
    "query",
    ["امتحان الكمبيوتر فيجن امتى؟", "امتحان AI421 امتى؟"],
)
def test_computer_vision_exam_questions_resolve_to_ai421(query: str) -> None:
    spec = _resolve_query_course(query)

    assert spec is not None
    assert spec.code == "AI421"
    assert detect_structured_intent(query) == "assessments"


@pytest.mark.parametrize(
    "query",
    ["امتحان الكمبيوتر فيجن امتى؟", "امتحان AI421 امتى؟"],
)
def test_recognized_course_without_timeline_explains_the_gap(query: str) -> None:
    note = missing_assessment_note(
        query=query,
        spec=SPEC_BY_SLUG["computer_vision"],
        total_in_term=0,
        submission_events=0,
    )

    assert "الرؤية بالحاسب" in note
    assert "AI421" in note
    assert "لم يُستورد بعد" in note
    assert "هل تقصد" not in note


async def test_missing_assessment_is_unsupported_not_clarification(monkeypatch) -> None:
    query = "امتحان CV"
    note = missing_assessment_note(
        query=query,
        spec=SPEC_BY_SLUG["computer_vision"],
        total_in_term=0,
        submission_events=0,
    )

    async def fake_structured(session, *, query: str, intent: str, course_slug=None):
        assert intent == "assessments"
        return StructuredAnswer(kind="assessments", note=note)

    monkeypatch.setattr(pipeline, "structured_answer", fake_structured)
    prepared = await _prepare(query)

    assert prepared.mode == "unsupported"
    assert prepared.fallback_text == note
    assert "AI421" in prepared.fallback_text


@pytest.mark.parametrize("query", ["CV", "What is CV?"])
def test_cv_is_an_approved_computer_vision_alias(query: str) -> None:
    spec = _resolve_query_course(query)

    assert spec is not None
    assert spec.code == "AI421"


@pytest.mark.parametrize("query", ["CV", "What is CV?"])
async def test_cv_routes_to_course_catalog(monkeypatch, query: str) -> None:
    captured: dict[str, str] = {}

    async def fake_structured(session, *, query: str, intent: str, course_slug=None):
        captured["intent"] = intent
        captured["query"] = query
        return StructuredAnswer(
            kind="courses",
            rows=[
                {
                    "title": "الرؤية بالحاسب",
                    "title_en": "Computer Vision",
                    "code": "AI421",
                    "code_status": "verified",
                    "credits": None,
                    "owner_program_id": None,
                }
            ],
        )

    monkeypatch.setattr(pipeline, "structured_answer", fake_structured)
    prepared = await _prepare(query)

    assert captured == {"intent": "courses", "query": query}
    assert prepared.mode == "structured"
    assert prepared.structured is not None
    assert prepared.structured.rows[0]["code"] == "AI421"


async def test_bare_cv_followup_keeps_the_previous_exam_intent(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def fake_structured(session, *, query: str, intent: str, course_slug=None):
        captured["intent"] = intent
        captured["query"] = query
        return StructuredAnswer(kind="assessments", note="لا توجد مواعيد محفوظة.")

    monkeypatch.setattr(pipeline, "structured_answer", fake_structured)
    history = [{"role": "user", "content": "امتحان الكمبيوتر فيجن امتى؟"}]

    await _prepare("CV", history=history)

    assert captured["intent"] == "assessments"
    assert "CV" in captured["query"]
    assert "امتحان" in captured["query"]


async def test_course_info_question_is_not_rewritten_from_history(monkeypatch) -> None:
    captured: dict[str, str] = {}

    async def fake_structured(session, *, query: str, intent: str, course_slug=None):
        captured["intent"] = intent
        captured["query"] = query
        return StructuredAnswer(kind="courses", rows=[{"title": "الرؤية بالحاسب", "code": "AI421"}])

    monkeypatch.setattr(pipeline, "structured_answer", fake_structured)
    history = [{"role": "user", "content": "امتحان AI414 امتى؟"}]

    prepared = await _prepare("What is CV?", history=history)

    assert captured == {"intent": "courses", "query": "What is CV?"}
    assert prepared.mode == "structured"


def test_course_catalog_answer_includes_english_title_and_code() -> None:
    text = _format_structured(
        StructuredAnswer(
            kind="courses",
            rows=[
                {
                    "title": "الرؤية بالحاسب",
                    "title_en": "Computer Vision",
                    "code": "AI421",
                }
            ],
        )
    )

    assert "Computer Vision" in text
    assert "AI421" in text


async def test_course_catalog_answer_does_not_need_the_llm() -> None:
    settings = Settings(_env_file=None, llm_provider="groq", groq_api_key="test-key")
    fallback = _format_structured(
        StructuredAnswer(
            kind="courses",
            rows=[{"title": "الرؤية بالحاسب", "title_en": "Computer Vision", "code": "AI421"}],
        )
    )
    prepared = PreparedAnswer(
        mode="structured",
        structured=StructuredAnswer(
            kind="courses",
            rows=[{"title": "الرؤية بالحاسب", "title_en": "Computer Vision", "code": "AI421"}],
        ),
        fallback_text=fallback,
    )

    answer = "".join([token async for token in stream_answer(prepared, settings)])

    assert answer == fallback


async def test_structured_exam_answer_keeps_exact_time_and_status_without_llm(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise AssertionError("verified SQL facts must not be rewritten by the LLM")

    monkeypatch.setattr("uniboot.rag.answer.stream_completion", fail)
    structured = StructuredAnswer(
        kind="assessments",
        rows=[
            {
                "course": "الرؤية بالحاسب",
                "code": "AI421",
                "kind": "exam",
                "held_on": "2027-01-05",
                "starts_at": "16:00",
                "ends_at": "18:00",
                "verification_status": "tentative",
                "date_basis": "derived_from_term",
            }
        ],
    )
    fallback = _format_structured(structured)
    prepared = PreparedAnswer(
        mode="structured",
        structured=structured,
        fallback_text=fallback,
    )
    settings = Settings(_env_file=None, llm_provider="groq", groq_api_key="test-key")

    answer = "".join([token async for token in stream_answer(prepared, settings)])

    assert answer == fallback
    assert "2027-01-05" in answer
    assert "16:00" in answer and "18:00" in answer
    assert "مبدئي" in answer


def test_project_submission_deadline_is_reported_as_missing() -> None:
    assert assessment_focus("ميعاد تسليم المشروع") == "project_deadline"

    note = missing_assessment_note(
        query="ميعاد تسليم المشروع",
        spec=None,
        total_in_term=0,
        submission_events=0,
    )

    assert "تسليم المشروع" in note
    assert "لم يُستورد بعد" in note
    assert "هل تقصد" not in note


async def test_project_deadline_missing_data_is_not_a_clarification(monkeypatch) -> None:
    query = "تسليم مشروع"
    note = missing_assessment_note(
        query=query,
        spec=None,
        total_in_term=0,
        submission_events=0,
    )

    async def fake_structured(session, *, query: str, intent: str, course_slug=None):
        return StructuredAnswer(kind="assessments", note=note)

    monkeypatch.setattr(pipeline, "structured_answer", fake_structured)
    prepared = await _prepare(query)

    assert prepared.mode == "unsupported"
    assert prepared.fallback_text == note


def test_recognized_course_with_timeline_but_no_matching_event() -> None:
    note = missing_assessment_note(
        query="امتحان AI421",
        spec=SPEC_BY_SLUG["computer_vision"],
        total_in_term=5,
        submission_events=2,
    )

    assert "AI421" in note
    assert "لا يوجد موعد" in note
    assert "لم يُستورد بعد" not in note


@pytest.mark.parametrize("query", ["SE", "OS"])
def test_unapproved_abbreviation_is_not_guessed(query: str) -> None:
    assert _resolve_query_course(query) is None
    assert assessment_focus(query) is None


@pytest.mark.parametrize("query", ["SE", "OS"])
async def test_unapproved_abbreviation_asks_for_clarification(query: str) -> None:
    prepared = await _prepare(query)

    assert prepared.mode == "clarification"
    assert "اختصار" in prepared.fallback_text
