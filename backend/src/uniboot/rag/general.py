"""Predefined answers for conversational questions about the assistant itself.

Greetings, identity and capability questions are not academic-data questions,
so they must never enter retrieval or be answered with a clarification prompt.
Keeping the answers here makes that boundary explicit and testable.
"""

from __future__ import annotations

import re

from uniboot.academic.catalog import normalize_arabic

IDENTITY_ANSWER = (
    "أنا Uniboot AI، مساعد أكاديمي لبرنامج الذكاء الاصطناعي في جامعة أسيوط الأهلية. "
    "أجيب عن مواعيد الامتحانات ومناقشات المشاريع، والجدول الأسبوعي، وبيانات المقررات، "
    "وأسئلة من اللائحة والوثائق المفهرسة."
)
CAPABILITY_ANSWER = (
    "أقدر أساعدك في مواعيد الامتحانات ومناقشات المشاريع، والجدول الأسبوعي والقاعات، "
    "وبيانات المقررات وأكوادها، والأسئلة المتعلقة باللائحة والوثائق المفهرسة. "
    "اسألني عن مقرر أو موعد أو وثيقة."
)
GREETING_ANSWER = (
    "أهلًا بيك! أنا Uniboot AI، أقدر أساعدك في مواعيد الامتحانات والمشاريع، "
    "والجدول والمقررات والوثائق الأكاديمية."
)

_IDENTITY_PATTERNS = tuple(
    normalize_arabic(pattern)
    for pattern in (
        "انت مين",
        "انتي مين",
        "مين انت",
        "مين انتي",
        "مين حضرتك",
        "من انت",
        "من حضرتك",
        "عرفني بنفسك",
        "عرف بنفسك",
        "ما اسمك",
        "اسمك ايه",
        "who are you",
        "what are you",
        "what is your name",
        "tell me about yourself",
        "introduce yourself",
    )
)
_CAPABILITY_PATTERNS = tuple(
    normalize_arabic(pattern)
    for pattern in (
        "بتقدر تساعدني في ايه",
        "تقدر تساعدني في ايه",
        "بتساعدني في ايه",
        "بتعرف تعمل ايه",
        "تقدر تعمل ايه",
        "بتعمل ايه",
        "امكانياتك",
        "ايه اللي بتعمله",
        "help me with",
        "what can you do",
        "how can you help",
        "what do you do",
        "what can i ask",
    )
)
_GREETING_PATTERNS = tuple(
    normalize_arabic(pattern)
    for pattern in (
        "اهلا",
        "اهلا وسهلا",
        "مرحبا",
        "السلام عليكم",
        "صباح الخير",
        "مساء الخير",
    )
)


def _contains(query: str, patterns: tuple[str, ...]) -> bool:
    normalized = normalize_arabic(query)
    for pattern in patterns:
        if pattern.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(pattern)}(?![a-z0-9])", normalized):
                return True
        elif pattern in normalized:
            return True
    return False


def detect_general_intent(query: str) -> str | None:
    """Return a conversational intent that does not need academic retrieval."""
    if _contains(query, _IDENTITY_PATTERNS):
        return "identity"
    if _contains(query, _CAPABILITY_PATTERNS):
        return "capability"
    greeting = normalize_arabic(query).strip(" \t\r\n.,!?؟،؛:")
    if greeting in _GREETING_PATTERNS:
        return "greeting"
    return None


def general_answer(kind: str) -> str:
    if kind == "identity":
        return IDENTITY_ANSWER
    if kind == "capability":
        return CAPABILITY_ANSWER
    if kind == "greeting":
        return GREETING_ANSWER
    return ""


__all__ = [
    "CAPABILITY_ANSWER",
    "GREETING_ANSWER",
    "IDENTITY_ANSWER",
    "detect_general_intent",
    "general_answer",
]
