"""Retrieval relevance gate (pure functions, no database or network)."""

from __future__ import annotations

import uuid

import pytest

from uniboot.rag.retrieval import RetrievedChunk, _query_terms, is_relevant


def _chunk(content: str, *, semantic_score: float = 0.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        title="مستند",
        source_uri="memory://doc",
        content=content,
        page_number=1,
        locator=None,
        score=0.0,
        semantic_score=semantic_score,
    )


def test_query_terms_drop_stopwords_and_duplicates() -> None:
    terms = _query_terms("ما هي شروط القبول في البرنامج؟")

    assert "ما" not in terms
    assert "هي" not in terms
    assert "في" not in terms
    assert terms == ["شروط", "القبول", "البرنامج"]


def test_single_common_word_is_not_enough() -> None:
    # Off-topic question sharing one noun with the document.
    results = [_chunk("يحق للملك تعديل اللائحة بعد موافقة المجلس.")]

    assert not is_relevant(results, threshold=0.2, query="من هو ملك إنجلترا؟")


def test_majority_lexical_overlap_is_relevant() -> None:
    results = [_chunk("يشترط البرنامج شروط القبول الموضحة في اللائحة.")]

    assert is_relevant(results, threshold=0.2, query="ما هي شروط القبول في البرنامج؟")


def test_long_question_needs_two_shared_terms() -> None:
    # "ماذا" and "تقول" are framing words and do not count.
    assert not is_relevant(
        [_chunk("اللائحة تنظم شؤون الطلاب.")], 0.2, "ماذا تقول اللائحة عن متطلبات التخرج؟"
    )
    assert is_relevant(
        [_chunk("متطلبات التخرج مذكورة في اللائحة.")],
        0.2,
        "ماذا تقول اللائحة عن متطلبات التخرج؟",
    )


def test_two_term_query_needs_both_terms() -> None:
    assert not is_relevant([_chunk("متطلبات كثيرة")], 0.2, "متطلبات التخرج")
    assert is_relevant([_chunk("متطلبات التخرج مذكورة")], 0.2, "متطلبات التخرج")


def test_strong_semantic_score_passes_without_lexical_overlap() -> None:
    results = [_chunk("نص لا يشارك كلمات السؤال", semantic_score=0.9)]

    assert is_relevant(results, threshold=0.2, query="كم عدد الساعات المطلوبة؟")


def test_moderate_semantic_score_alone_is_not_enough() -> None:
    # A hashing-style similarity around 0.23 must not answer an off-topic query.
    results = [_chunk("نص لا يشارك كلمات السؤال", semantic_score=0.23)]

    assert not is_relevant(results, threshold=0.2, query="من هو ملك إنجلترا؟")


def test_semantic_score_below_threshold_does_not_pass() -> None:
    results = [_chunk("نص لا يشارك كلمات السؤال", semantic_score=0.05)]

    assert not is_relevant(results, threshold=0.2, query="كم عدد الساعات المطلوبة؟")


def test_empty_results_are_not_relevant() -> None:
    assert not is_relevant([], threshold=0.2, query="أي سؤال")


@pytest.mark.parametrize("content", ["", "   "])
def test_pipeline_does_not_call_retrieval_for_blankish(content: str) -> None:
    # Guard the helper's contract: no query terms means no relevance either.
    assert not is_relevant([_chunk(content)], threshold=0.2, query="؟")
