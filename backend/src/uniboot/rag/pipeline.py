"""Retrieval path selection and answer preparation.

Paths:
  structured → SQL only
  document   → hybrid retrieval only
  mixed      → both
  unclear    → a short clarification
  unsupported→ say reliable information is unavailable
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.academic.catalog import normalize_arabic, resolve_codes_in_text
from uniboot.core.config import Settings
from uniboot.core.exceptions import ProviderError
from uniboot.core.logging import get_logger
from uniboot.rag.answer import PreparedAnswer, _fallback_text, build_messages
from uniboot.rag.general import detect_general_intent, general_answer
from uniboot.rag.retrieval import RetrievedChunk, is_relevant, retrieve
from uniboot.rag.structured import (
    StructuredAnswer,
    _resolve_query_course,
    detect_structured_intent,
    mentions_documents,
    structured_answer,
)

logger = get_logger(__name__)
MIN_QUERY_CHARS = 3

# Follow-ups like "what about AI451?" carry no intent of their own. Resolving
# them against the previous user turn keeps the same kind of question instead
# of routing to a document search or asking for clarification.
FOLLOWUP_PREFIXES = (
    "what about",
    "how about",
    "and what",
    "and the",
    "also ",
    "وماذا عن",
    "و ماذا عن",
    "ماذا عن",
    "وإمتى",
    "وامتى",
    "وإيه",
    "وايه",
    "وكم",
    "وطيب",
)
INTENT_HINTS = {
    "assessments": "ما موعد الامتحان النهائي؟",
    "timetable": "ما جدول المحاضرات؟",
    "courses": "ما بيانات المقرر؟",
}
REFERENCE_TOKENS = {
    "هو",
    "هي",
    "ده",
    "دي",
    "دا",
    "بتاعه",
    "بتاعها",
    "معاده",
    "ميعاده",
    "ميعادها",
    "موعده",
    "موعدها",
    "امتى",
    "متى",
    "it",
    "its",
    "that",
    "when",
}
COURSE_INFO_CUES = (
    "ما هو",
    "ما هي",
    "ايه هو",
    "ايه هي",
    "اخبار",
    "معلومات",
    "what is",
    "what are",
    "tell me about",
)
BARE_ACRONYM_RE = re.compile(r"^[A-Za-z]{2,5}$")
UNKNOWN_ACRONYM_NOTE = (
    "لم أتعرف على هذا الاختصار في الكتالوج المعتمد. "
    "هل تقصد مقررًا دراسيًا معينًا؟ اذكر اسم المقرر أو كوده، مثل AI421."
)


def _has_course_info_cue(text: str) -> bool:
    normalized = normalize_arabic(text)
    return any(cue in normalized for cue in COURSE_INFO_CUES)


def _is_course_info_question(text: str, spec) -> bool:
    """A short course name or an explicit 'what is X?' asks for catalog facts."""
    if spec is None:
        return False
    if _has_course_info_cue(text):
        return True
    return len(re.findall(r"[^\W_]+", text)) <= 3


def _is_bare_acronym(text: str) -> bool:
    return BARE_ACRONYM_RE.fullmatch(text.strip(" .?؟!")) is not None


def _looks_like_followup(text: str) -> bool:
    lowered = text.strip().lower()
    stripped = text.strip()
    return lowered.startswith(FOLLOWUP_PREFIXES) or stripped.startswith(FOLLOWUP_PREFIXES)


def _last_user_text(history: list[dict[str, str]] | None) -> str | None:
    """Most recent self-contained user question (skip short follow-up aliases)."""
    fallback: str | None = None
    for item in reversed(history or []):
        if item.get("role") != "user":
            continue
        text = (item.get("content") or "").strip()
        if not text:
            continue
        if fallback is None:
            fallback = text
        if _looks_like_followup(text):
            continue
        if _is_bare_course_reference(text):
            continue
        return text
    return fallback


def _is_short(text: str) -> bool:
    return len(re.findall(r"[^\W_]+", text)) <= 4


def _is_bare_course_reference(text: str) -> bool:
    return len(re.findall(r"[^\W_]+", text)) <= 2 and _resolve_query_course(text) is not None


def _is_referential_followup(text: str) -> bool:
    words = set(re.findall(r"[^\W_]+", normalize_arabic(text)))
    return bool(words & REFERENCE_TOKENS)


def resolve_followup(query: str, history: list[dict[str, str]] | None) -> str:
    """Turn a context-dependent follow-up into a self-contained question."""
    previous = _last_user_text(history)
    if not previous:
        return query
    text = query.strip()
    is_followup = _looks_like_followup(text)
    if not (is_followup or _is_short(text)):
        return query
    target = _resolve_query_course(text)
    if target is not None and _has_course_info_cue(text):
        # "What is CV?" is a self-contained course-info question, not a
        # follow-up that should inherit the previous exam/timetable intent.
        return text
    if target is None:
        previous_course = _resolve_query_course(previous)
        current_intent = detect_structured_intent(text)
        if current_intent is not None:
            # Keep the new intent, but carry the prior course when the user
            # asks "and the exam?" or "what is its date?".
            if previous_course is not None and previous_course.code:
                previous_intent = detect_structured_intent(previous)
                hint = (
                    INTENT_HINTS.get(previous_intent, "")
                    if previous_intent == current_intent
                    else ""
                )
                return f"{text} {previous_course.code} {hint}".strip()
            return text
        previous_intent = detect_structured_intent(previous)
        if (
            previous_course is not None
            and previous_intent is not None
            and (_looks_like_followup(text) or _is_referential_followup(text))
        ):
            course = previous_course.code or previous_course.title_ar
            hint = INTENT_HINTS.get(previous_intent, "")
            return f"{text} {course} {hint}".strip()
        return text
    if detect_structured_intent(text):
        return text
    # A new course named with a follow-up marker: substitute it into the
    # previous question so the intent (exam, timetable, ...) is preserved.
    previous_specs = resolve_codes_in_text(previous)
    if target.code and previous_specs:
        rewritten = previous
        for spec in previous_specs:
            if spec.code:
                rewritten = rewritten.replace(spec.code, target.code)
        if rewritten != previous:
            return rewritten
    hint = INTENT_HINTS.get(detect_structured_intent(previous) or "", "")
    if hint:
        return f"{text} {hint}"
    return text


@dataclass
class PipelineResult:
    prepared: PreparedAnswer
    mode: str


async def _safe_retrieve(
    session: AsyncSession,
    *,
    settings: Settings,
    query: str,
    owner_id: uuid.UUID | None,
    owner_is_admin: bool,
) -> tuple[list[RetrievedChunk], str | None]:
    try:
        chunks = await retrieve(
            session,
            settings=settings,
            query=query,
            owner_id=owner_id,
            owner_is_admin=owner_is_admin,
        )
    except ProviderError as exc:
        logger.warning("document retrieval unavailable: %s", exc.message)
        return [], "تعذر البحث في الوثائق حاليًا؛ الإجابة تعتمد على البيانات المنظمة فقط."
    return chunks, None


async def prepare(
    session: AsyncSession,
    *,
    settings: Settings,
    query: str,
    owner_id: uuid.UUID | None,
    owner_is_admin: bool = False,
    history: list[dict[str, str]] | None = None,
) -> PreparedAnswer:
    clean = query.strip()
    if history:
        clean = resolve_followup(clean, history)

    general_kind = detect_general_intent(clean)
    if general_kind is not None:
        # Conversational questions describe the assistant, not the indexed
        # academic sources. Answer them directly, with no retrieval.
        return PreparedAnswer(
            mode="general",
            confidence="high",
            fallback_text=general_answer(general_kind),
            messages=build_messages(query=clean, structured=None, chunks=[], history=history),
        )

    if _is_bare_acronym(clean) and _resolve_query_course(clean) is None:
        # A bare acronym with no approved mapping is genuinely ambiguous; do
        # not guess an expansion and do not send it through document search.
        return PreparedAnswer(
            mode="clarification",
            confidence="low",
            fallback_text=UNKNOWN_ACRONYM_NOTE,
            messages=build_messages(query=clean, structured=None, chunks=[], history=history),
        )

    intent = detect_structured_intent(clean)
    wants_documents = mentions_documents(clean)
    catalog_spec = _resolve_query_course(clean)
    if intent is None and not wants_documents and _is_course_info_question(clean, catalog_spec):
        # "CV", "Computer Vision" and "What is CV?" ask about a catalog
        # course, so answer from `courses` instead of document retrieval.
        intent = "courses"

    if len(clean) < MIN_QUERY_CHARS and intent is None:
        prepared = PreparedAnswer(mode="clarification", confidence="low")
        prepared.fallback_text = _fallback_text(
            mode="clarification", structured=None, chunks=[], query=clean
        )
        prepared.messages = build_messages(query=clean, structured=None, chunks=[], history=history)
        return prepared

    structured: StructuredAnswer | None = None
    if intent:
        structured = await structured_answer(session, query=clean, intent=intent)

    chunks: list[RetrievedChunk] = []
    retrieval_note: str | None = None
    # A structured question that finds no rows must not silently turn into a
    # document search: unrelated regulation pages would then be quoted as if
    # they answered "what is the timetable". Documents are searched only when
    # the question is genuinely document-based (no structured intent) or asks
    # for them explicitly (mixed question).
    need_docs = wants_documents or intent is None
    if need_docs:
        chunks, retrieval_note = await _safe_retrieve(
            session,
            settings=settings,
            query=clean,
            owner_id=owner_id,
            owner_is_admin=owner_is_admin,
        )
        if not is_relevant(
            chunks,
            settings.similarity_threshold,
            clean,
            allow_semantic_only=settings.embedding_provider != "hashing",
        ):
            chunks = []

    structured_has_rows = structured is not None and bool(structured.rows)
    if intent and structured_has_rows and wants_documents and chunks:
        mode = "mixed"
    elif intent and structured_has_rows:
        mode = "structured"
    elif structured is not None and structured.rows and chunks:
        mode = "mixed"
    elif chunks:
        mode = "document"
    elif structured is not None:
        # A recognized structured question with no rows is a missing-data
        # situation, not an ambiguous prompt: keep the explicit note instead
        # of turning it into a clarification question.
        mode = "unsupported"
    elif len(clean) < 12:
        mode = "clarification"
    else:
        # Nothing reliable was found for a real question: answer honestly.
        mode = "unsupported"

    citations: list[dict] = []
    if structured is not None:
        citations.extend(structured.citations)
    citations.extend(chunk.citation() for chunk in chunks)
    if retrieval_note:
        citations.append({"kind": "status", "note": retrieval_note})

    fallback = _fallback_text(mode=mode, structured=structured, chunks=chunks, query=clean)
    if structured is not None and structured.note and mode in {"unsupported", "clarification"}:
        fallback = structured.note

    confidence = "high" if mode == "structured" and structured_has_rows else "medium"
    if mode in {"clarification", "unsupported"}:
        confidence = "low"

    return PreparedAnswer(
        mode=mode,
        citations=citations,
        messages=build_messages(query=clean, structured=structured, chunks=chunks, history=history),
        fallback_text=fallback,
        confidence=confidence,
        structured=structured,
        chunks=chunks,
        note=retrieval_note,
    )
