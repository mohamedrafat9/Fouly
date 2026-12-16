"""Hybrid retrieval over document chunks.

Semantic candidates come from Qdrant; lexical candidates come from PostgreSQL
full-text search over the same chunks. The two rankings are merged with
reciprocal rank fusion. Only current document versions are returned.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.academic.models import Document
from uniboot.core.config import Settings
from uniboot.rag.embeddings import get_embedding_provider
from uniboot.rag.models import DocumentChunk
from uniboot.rag.text import normalize_search_text
from uniboot.rag.vector_store import get_vector_store

RRF_K = 60
# Small enough not to override hybrid ranking, large enough to prefer a chunk
# that covers the whole question over one that shares a single common word.
COVERAGE_WEIGHT = 0.05
HEADING_WEIGHT = 0.03

# A semantic-only hit has no shared words with the question. Requiring a clearly
# strong similarity (well above the lexical-gate threshold) keeps off-topic
# questions from being answered out of an unrelated passage, while still
# allowing genuine paraphrases to pass. Deployments can raise it via
# SIMILARITY_THRESHOLD.
SEMANTIC_ONLY_THRESHOLD = 0.45

# Function words that would otherwise match almost every Arabic chunk when the
# query is OR-ed into a tsquery. Kept deliberately short.
ARABIC_STOPWORDS = {
    "من",
    "في",
    "على",
    "الى",
    "إلى",
    "عن",
    "ان",
    "أن",
    "إن",
    "ما",
    "هو",
    "هي",
    "هذا",
    "هذه",
    "ذلك",
    "تلك",
    "التي",
    "الذي",
    "هل",
    "ثم",
    "قد",
    "كان",
    "كانت",
    "يكون",
    "تكون",
    "مع",
    "او",
    "أو",
    "يا",
    "كل",
    "بعض",
    "غير",
    "بين",
    "بعد",
    "قبل",
    "حتى",
    "لم",
    "لن",
    "لا",
    "كما",
    "لكن",
    "عند",
    "منذ",
    "خلال",
    "دون",
    "سوى",
    "اذا",
    "إذا",
    "اي",
    "أي",
    "انه",
    "أنه",
    "انها",
    "أنها",
    "هناك",
    "هنا",
    "ايضا",
    "أيضا",
    "فقط",
    "جدا",
    # Question framing: verbs and particles that rarely appear verbatim in a
    # passage and would otherwise dilute the match requirement.
    "ماذا",
    "تقول",
    "يقول",
    "اذكر",
    "وضح",
    "اشرح",
    "اخبرني",
    "أخبرني",
    "اعطني",
    "أعطني",
    "اريد",
    "أريد",
    "ممكن",
    "لي",
    "لو",
    "سمحت",
    "كم",
}

# English function words. Without these, "the"/"of"/"is" would satisfy the
# lexical relevance gate for any English question, so an off-topic question
# could be answered from an unrelated academic passage.
ENGLISH_STOPWORDS = {
    "a",
    "an",
    "about",
    "according",
    "and",
    "are",
    "as",
    "at",
    "be",
    "been",
    "being",
    "but",
    "by",
    "can",
    "could",
    "did",
    "do",
    "does",
    "explain",
    "for",
    "from",
    "had",
    "has",
    "have",
    "he",
    "her",
    "here",
    "him",
    "his",
    "how",
    "i",
    "if",
    "in",
    "into",
    "is",
    "it",
    "its",
    "me",
    "my",
    "of",
    "on",
    "or",
    "our",
    "please",
    "regarding",
    "say",
    "she",
    "should",
    "so",
    "tell",
    "that",
    "the",
    "their",
    "them",
    "there",
    "these",
    "they",
    "this",
    "those",
    "to",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "whom",
    "why",
    "will",
    "with",
    "would",
    "you",
    "your",
}

STOPWORDS = ARABIC_STOPWORDS | ENGLISH_STOPWORDS


@dataclass
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    source_uri: str
    content: str
    page_number: int | None
    locator: str | None
    score: float
    heading: str | None = None
    semantic_rank: int | None = None
    lexical_rank: int | None = None
    semantic_score: float | None = None

    def citation(self) -> dict[str, Any]:
        location = []
        if self.page_number is not None:
            location.append(f"p. {self.page_number}")
        if self.locator:
            location.append(self.locator)
        return {
            "kind": "document",
            "document_id": str(self.document_id),
            "chunk_id": str(self.chunk_id),
            "title": self.title,
            "source_uri": self.source_uri,
            "locator": ", ".join(location) or None,
            "page_number": self.page_number,
            "quote": self.content[:400],
        }


def _owner_filter(owner_id: uuid.UUID | None, owner_is_admin: bool):
    if owner_is_admin:
        return None
    owner_text = Document.doc_metadata["owner_id"].astext
    if owner_id is None:
        return or_(owner_text.is_(None), owner_text == "")
    return or_(owner_text == str(owner_id), owner_text.is_(None), owner_text == "")


async def _semantic(
    session: AsyncSession,
    *,
    settings: Settings,
    query: str,
    limit: int,
    owner_id: uuid.UUID | None,
    owner_is_admin: bool,
) -> list[RetrievedChunk]:
    vector = await get_embedding_provider(settings).embed_query(query)
    hits = await get_vector_store(settings).search(
        vector=vector,
        limit=limit,
        owner_id=owner_id,
        owner_is_admin=owner_is_admin,
    )
    if not hits:
        return []
    by_id = {hit.chunk_id: hit for hit in hits}
    rows = (
        await session.execute(
            select(DocumentChunk, Document)
            .join(Document, DocumentChunk.document_id == Document.id)
            .where(
                DocumentChunk.id.in_(list(by_id)),
                Document.is_current.is_(True),
            )
        )
    ).all()
    results: list[RetrievedChunk] = []
    for chunk, document in rows:
        hit = by_id[chunk.id]
        results.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=document.id,
                title=document.title,
                source_uri=document.source_uri,
                content=chunk.content,
                page_number=chunk.page_number,
                locator=chunk.locator,
                heading=chunk.heading,
                score=hit.score,
                semantic_score=hit.score,
            )
        )
    results.sort(key=lambda item: item.score, reverse=True)
    return results


# Bilingual bridging for the Arabic regulation. English students ask
# "graduation requirements"; the regulation says "متطلبات التخرج". Without a
# bridge the lexical gate sees no overlap and the question is refused even
# though the source answers it. Only academic vocabulary is bridged.
QUERY_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "graduation requirements": ("متطلبات", "التخرج", "البكالوريوس", "الدرجة"),
    "graduation requirement": ("متطلبات", "التخرج", "البكالوريوس", "الدرجة"),
    "credit hours": ("الساعات", "المعتمدة"),
    "credit hour": ("الساعات", "المعتمدة"),
    "credit hours are required": ("البكالوريوس", "التخرج", "البرنامج"),
    "how many credit hours": ("البكالوريوس", "التخرج", "البرنامج"),
    "study plan": ("الخطة", "الدراسية", "توزيع", "المستويات"),
    "final exams": ("امتحانات", "نهائية"),
    "final exam": ("امتحان", "نهائي"),
    "project discussion": ("مناقشة", "مشروع"),
    "course code": ("كود", "مقرر"),
    "lecture schedule": ("جدول", "محاضرات"),
    "weekly schedule": ("جدول", "أسبوعي"),
    "timetable": ("جدول",),
    "regulation": ("اللائحة",),
    "requirements": ("متطلبات",),
    "graduation": ("التخرج",),
    "credits": ("الساعات", "المعتمدة"),
    "semester": ("فصل", "دراسي"),
    "attendance": ("المواظبة", "الغياب"),
    "attendance policy": ("المواظبة", "الغياب"),
    "absence": ("الغياب",),
    "withdrawal": ("الانسحاب",),
    "withdraw": ("الانسحاب",),
    "registration": ("التسجيل",),
    "add and drop": ("الحذف", "الإضافة"),
    "drop a course": ("الحذف", "الإضافة"),
    "drop": ("الحذف",),
    "grading": ("التقييم",),
    "grading system": ("نظام", "التقييم"),
    "admission requirements": ("شروط", "القبول"),
    "admission": ("القبول",),
    "academic advising": ("الإرشاد", "الأكاديمي"),
    "study duration": ("مدة", "الدراسة"),
    # Arabic phrasings that point at a section whose heading uses different
    # words. "متطلبات التخرج" is article 6 ("نظام الدراسة والتخرج"); the literal
    # string also appears in project-course tables, so the degree wording is
    # added to disambiguate.
    "متطلبات التخرج": ("البكالوريوس", "الدرجة"),
    "الحصول على الدرجة": ("البكالوريوس", "متطلبات"),
    "الخطة الدراسية": ("خطة", "دراسية", "توزيع", "المستويات"),
    "خطة دراسية": ("توزيع", "المستويات", "المقررات"),
}


# Light Arabic prefix stripping for matching only. It never rewrites stored
# text. `لخطة`, `الخطة` and `خطة` are the same concept for retrieval.
ARABIC_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال", "و", "ف", "ب", "ل")

# Expansion keys and values are normalised the same way as stored search text,
# otherwise `الخطة الدراسية` would never match a document containing `الخطه
# الدراسيه`.
NORMALIZED_EXPANSIONS: dict[str, tuple[tuple[str, ...], bool]] = {
    normalize_search_text(phrase): (
        tuple(normalize_search_text(addition) for addition in additions),
        bool(re.search("[a-z]", phrase)),
    )
    for phrase, additions in QUERY_EXPANSIONS.items()
}


def _stem(token: str) -> str:
    for prefix in ARABIC_PREFIXES:
        if token.startswith(prefix) and len(token) - len(prefix) >= 3:
            return token[len(prefix) :]
    return token


def _strip_article(token: str) -> str:
    """Drop the Arabic definite article so prefixed forms still compare."""
    return token[2:] if token.startswith("ال") and len(token) > 4 else token


def _query_terms(query: str) -> list[str]:
    """Search terms from a natural-language question.

    Arabic questions repeat stopwords and short particles; keeping only the
    content words (length >= 2) and OR-ing them gives useful recall without
    matching a whole question verbatim. English academic phrases are also
    expanded to the Arabic vocabulary the regulation actually uses, and each
    term's article-less form is added for lexical recall.
    """
    normalized = normalize_search_text(query)
    # Replace recognised English academic phrases with their Arabic equivalent
    # before tokenising. Leaving the English words in would let them match the
    # English course-description appendix and outrank the actual regulation
    # section that answers the question.
    remaining = normalized
    bridged: list[str] = []
    for phrase in sorted(NORMALIZED_EXPANSIONS, key=len, reverse=True):
        if phrase in remaining:
            additions, is_english = NORMALIZED_EXPANSIONS[phrase]
            bridged.extend(additions)
            # An English phrase is a bridge: its words would otherwise match
            # the English appendix. An Arabic phrase is already content, so
            # keep it and merely add the synonyms.
            if is_english:
                remaining = remaining.replace(phrase, " ")
    terms = [
        term
        for term in re.findall(r"[^\W_]+", remaining)
        if len(term) > 1 and term not in STOPWORDS
    ]
    terms.extend(bridged)
    # Preserve order, drop duplicates. Prefix handling happens in `_stem`,
    # which is used for concept matching; the lexical query adds the stemmed
    # forms separately so recall does not inflate the concept count.
    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        if term and term not in seen:
            seen.add(term)
            unique.append(term)
    return unique[:32]


def _lexical_terms(query: str) -> list[str]:
    """Terms for the PostgreSQL tsquery, including prefix-stripped variants."""
    seen: set[str] = set()
    expanded: list[str] = []
    for term in _query_terms(query):
        for candidate in (term, _strip_article(term), _stem(term)):
            if candidate and candidate not in seen:
                seen.add(candidate)
                expanded.append(candidate)
    return expanded[:48]


async def _lexical(
    session: AsyncSession,
    *,
    query: str,
    limit: int,
    owner_id: uuid.UUID | None,
    owner_is_admin: bool,
) -> list[RetrievedChunk]:
    terms = _lexical_terms(query)
    if not terms:
        return []
    tsquery = func.to_tsquery("simple", " | ".join(terms))
    document = func.to_tsvector("simple", DocumentChunk.search_text)
    rank = func.ts_rank(document, tsquery)
    statement = (
        select(DocumentChunk, Document, rank.label("rank"))
        .join(Document, DocumentChunk.document_id == Document.id)
        .where(Document.is_current.is_(True))
        .where(document.op("@@")(tsquery))
        .order_by(rank.desc())
        .limit(limit)
    )
    scope = _owner_filter(owner_id, owner_is_admin)
    if scope is not None:
        statement = statement.where(scope)
    rows = (await session.execute(statement)).all()
    return [
        RetrievedChunk(
            chunk_id=chunk.id,
            document_id=doc.id,
            title=doc.title,
            source_uri=doc.source_uri,
            content=chunk.content,
            page_number=chunk.page_number,
            locator=chunk.locator,
            heading=chunk.heading,
            score=float(score or 0.0),
        )
        for chunk, doc, score in rows
    ]


async def retrieve(
    session: AsyncSession,
    *,
    settings: Settings,
    query: str,
    owner_id: uuid.UUID | None,
    owner_is_admin: bool = False,
    top_k: int | None = None,
) -> list[RetrievedChunk]:
    """Return fused semantic + lexical results, best first."""
    clean = query.strip()
    if not clean:
        return []
    limit = top_k or settings.top_k
    candidate_limit = max(limit * 3, 10)

    semantic = await _semantic(
        session,
        settings=settings,
        query=clean,
        limit=candidate_limit,
        owner_id=owner_id,
        owner_is_admin=owner_is_admin,
    )
    lexical = await _lexical(
        session,
        query=clean,
        limit=candidate_limit,
        owner_id=owner_id,
        owner_is_admin=owner_is_admin,
    )

    fused: dict[uuid.UUID, RetrievedChunk] = {}
    for rank, item in enumerate(semantic, start=1):
        item.semantic_rank = rank
        item.score = 1.0 / (RRF_K + rank)
        fused[item.chunk_id] = item
    for rank, item in enumerate(lexical, start=1):
        item.lexical_rank = rank
        contribution = 1.0 / (RRF_K + rank)
        if item.chunk_id in fused:
            fused[item.chunk_id].score += contribution
            fused[item.chunk_id].lexical_rank = rank
        else:
            item.score = contribution
            fused[item.chunk_id] = item

    # RRF merges ranks but says nothing about how much of the question a chunk
    # actually covers. A table-of-contents page and the section that answers
    # the question can rank similarly; coverage breaks that tie in favour of
    # the passage that contains more of the asked terms.
    for item in fused.values():
        item.score += COVERAGE_WEIGHT * _coverage(query, item.content)
        if item.heading:
            # A section heading is the author's own summary of the passage.
            # "متطلبات التخرج" should prefer the article titled "نظام الدراسة
            # والتخرج" over an appendix table that merely repeats the words.
            item.score += HEADING_WEIGHT * _coverage(query, item.heading)

    ordered = sorted(fused.values(), key=lambda item: item.score, reverse=True)
    return ordered[:limit]


def _concept_terms(query: str) -> list[str]:
    """Distinct stemmed concepts in a question (for coverage and relevance)."""
    seen: set[str] = set()
    concepts: list[str] = []
    for term in _query_terms(query):
        stemmed = _stem(term)
        if len(stemmed) > 1 and stemmed not in seen:
            seen.add(stemmed)
            concepts.append(stemmed)
    return concepts


def _matched_terms(query: str, content: str) -> int:
    """How many distinct query concepts appear in a chunk."""
    concepts = _concept_terms(query)
    tokens = re.findall(r"[^\W_]+", normalize_search_text(content))
    stems = {_stem(token) for token in tokens}
    return sum(1 for concept in concepts if concept in stems)


def _coverage(query: str, content: str) -> float:
    """Fraction of the question's concepts present in a chunk."""
    concepts = _concept_terms(query)
    if not concepts:
        return 0.0
    return _matched_terms(query, content) / len(concepts)


def is_relevant(
    results: list[RetrievedChunk],
    threshold: float,
    query: str,
    *,
    allow_semantic_only: bool = True,
) -> bool:
    """Require real lexical overlap or a strong semantic similarity.

    A single shared content word is not evidence: off-topic questions often
    share one common noun with a long document. Short questions need every
    concept; longer ones need at least two, or a semantic score clearly above
    the threshold.

    `allow_semantic_only=False` is used with the offline hashing provider: its
    "similarity" is a token-hash overlap, not semantics, so it must never pass
    the gate on its own.
    """
    if not results:
        return False
    concepts = _concept_terms(query)
    if not concepts:
        return False
    required = 1 if len(concepts) == 1 else 2
    if any(_matched_terms(query, item.content) >= required for item in results):
        return True
    if not allow_semantic_only:
        return False
    best = results[0]
    floor = max(threshold, SEMANTIC_ONLY_THRESHOLD)
    if best.semantic_score is not None and best.semantic_score >= floor:
        return True
    return False
