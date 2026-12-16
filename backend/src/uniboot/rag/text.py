"""Arabic text normalization.

PDF extraction from Arabic Word documents is inconsistent: some runs are
emitted in logical order, others in visual order (characters reversed), and
Arabic is often encoded with presentation forms. This module repairs the two
recoverable cases:

* presentation forms → base letters (Unicode NFKC);
* visually ordered text → logical order, using the positional forms
  (initial/medial/final) embedded in the presentation-form code points.

It also builds a normalized search form (diacritics and tatweel removed,
alef/yaa/taa-marbuta unified) used by the lexical retrieval path.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufefe]")
PRESENTATION_RE = re.compile(r"[\ufb50-\ufdff\ufe70-\ufeff]")
DOT_LEADER_RE = re.compile(r"\.{4,}")
SPACE_RE = re.compile(r"[ \t\u00a0]+")
# A token made only of digits (Western or Arabic-Indic). Such tokens carry no
# presentation-form clues, so visual-order repair has to handle them explicitly.
DIGITS_ONLY_RE = re.compile(r"^[0-9\u0660-\u0669]+$")
DIGIT_RUN_RE = re.compile(r"[0-9\u0660-\u0669]+(?:[.٫][0-9\u0660-\u0669]+)*")
ARABIC_DIGIT_RE = re.compile(r"[\u0660-\u0669]")
LATIN_LETTER_RE = re.compile(r"[A-Za-z]")

POSITION_CODES = {"ISOLATED": "O", "INITIAL": "I", "MEDIAL": "M", "FINAL": "F"}

# Function words and common academic terms used to orient text that carries no
# positional forms. Deliberately small: this only breaks ties.
COMMON_WORDS = {
    "من",
    "في",
    "على",
    "إلى",
    "الى",
    "أن",
    "ان",
    "لا",
    "ما",
    "هو",
    "هي",
    "هذا",
    "هذه",
    "التي",
    "الذي",
    "ذلك",
    "كل",
    "أو",
    "او",
    "عن",
    "مع",
    "بعد",
    "قبل",
    "بين",
    "حتى",
    "يجب",
    "يتم",
    "يكون",
    "تكون",
    "الطالب",
    "الطلاب",
    "المقرر",
    "المقررات",
    "مقرر",
    "مقررات",
    "البرنامج",
    "برنامج",
    "الدراسة",
    "الدراسي",
    "الدراسية",
    "الجامعة",
    "كلية",
    "الكلية",
    "مادة",
    "اللائحة",
    "لائحة",
    "القسم",
    "الساعات",
    "ساعة",
    "العلمية",
    "العام",
    "الفصل",
    "المستوى",
    "المشروع",
    "التخرج",
    "القبول",
    "المعلومات",
    "الحاسبات",
    "الاصطناعي",
    "الذكاء",
    "هيئة",
    "التدريس",
    "أعضاء",
}

DIACRITICS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
TATWEEL = "\u0640"


def _positions(word: str) -> list[str]:
    """Initial/medial/final codes of the presentation forms in `word`."""
    codes: list[str] = []
    for char in word:
        if not PRESENTATION_RE.match(char):
            continue
        name = unicodedata.name(char, "")
        for key, code in POSITION_CODES.items():
            if key in name:
                if code in {"I", "M", "F"}:
                    codes.append(code)
                break
    return codes


def _looks_visually_ordered(word: str) -> bool:
    """True when a presentation-form word starts with a final form or ends
    with a non-final one. Both are impossible in logical Arabic."""
    codes = _positions(word)
    if codes:
        return codes[0] == "F" or codes[-1] in {"I", "M"}
    reversed_word = word[::-1]
    return reversed_word in COMMON_WORDS and word not in COMMON_WORDS


def _reverse_arabic_runs(text: str) -> str:
    """Reverse Arabic character runs while keeping Latin/digit runs intact."""
    parts: list[tuple[bool, str]] = []
    for char in text:
        is_arabic = bool(ARABIC_RE.match(char))
        if parts and parts[-1][0] == is_arabic:
            parts[-1] = (is_arabic, parts[-1][1] + char)
        else:
            parts.append((is_arabic, char))
    return "".join(part[::-1] if is_arabic else part for is_arabic, part in reversed(parts))


def repair_visual_span(raw: str, *, visual_context: bool | None = None) -> str:
    """Convert one PDF span from visual order to logical order when needed.

    A span containing several words is assumed to be uniformly ordered: if any
    word looks visually ordered, the word order is reversed as well.

    Numeric tokens need special care. Arabic-Indic digits in a visually ordered
    bold Arabic run are stored reversed too (``١٤٤`` becomes ``٤٤١``), but a
    digit-only token has no presentation-form clue. When the surrounding line is
    visually ordered (``visual_context``), pure digit tokens are reversed as a
    whole. Latin/alphanumeric tokens such as a course code (``AI441``) are left
    untouched, and numbers on an all-Latin line are never reversed.
    """
    text = unicodedata.normalize("NFKC", raw)
    raw_words = raw.split()
    words = text.split()
    if len(raw_words) != len(words):
        # NFKC changed the token count (rare); treat it as a single token.
        raw_words, words = [raw], [text]
    flags = [_looks_visually_ordered(word) for word in raw_words]
    line_visual = any(flags) if visual_context is None else (visual_context or any(flags))
    if len(words) > 1 and any(flags):
        words = list(reversed(words))
        flags = list(reversed(flags))
    for index, (word, flag) in enumerate(zip(words, flags, strict=True)):
        if line_visual and not LATIN_LETTER_RE.search(word) and DIGIT_RUN_RE.search(word):
            # Numeric runs were written right-to-left in the PDF run. A token
            # that also contains Latin letters (a course code) is left alone.
            words[index] = DIGIT_RUN_RE.sub(lambda match: match.group(0)[::-1], word)
        elif flag and ARABIC_RE.search(word):
            words[index] = _reverse_arabic_runs(word)
    return " ".join(words)


def _join_span_texts(spans: Iterable[str]) -> str:
    """Join visual spans without gluing two words together.

    Spans often carry their own spaces, but Arabic runs frequently arrive
    without them; insert one only between two word characters.
    """
    text = ""
    for span in spans:
        if not span:
            continue
        if text and text[-1].isalnum() and span[0].isalnum():
            text += " "
        elif text and text[-1] == "." and ARABIC_DIGIT_RE.match(span[0]):
            # A list number ("٢.") and the following mark ("٢٠") arrive as
            # separate spans; without a space the pair reads as the decimal
            # 2.20, which is wrong for "20 marks".
            text += " "
        text += span
    return text


def reconstruct_line(spans: Iterable[str]) -> str:
    """Join the spans of one PDF line and clean the cosmetic noise."""
    materialized = list(spans)
    # Decide once per line so a standalone numeric span inherits the direction
    # of the Arabic words next to it.
    visual_context = any(
        _looks_visually_ordered(word) for span in materialized for word in span.split()
    )
    text = _join_span_texts(
        repair_visual_span(span, visual_context=visual_context) for span in materialized
    )
    text = DOT_LEADER_RE.sub(" ", text)
    text = SPACE_RE.sub(" ", text)
    return text.strip()


def normalize_search_text(text: str) -> str:
    """Lowercase, diacritic-free, alef/yaa/taa-marbuta unified form."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.replace(TATWEEL, "")
    text = DIACRITICS_RE.sub("", text)
    text = re.sub("[إأآٱ]", "ا", text)
    text = text.replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    text = text.replace("ة", "ه")
    return SPACE_RE.sub(" ", text).strip()
