"""Arabic normalization and the reviewed course catalog.

Two rules drive this module:

1. Matching is explicit. A source spelling resolves to a canonical course only
   through the alias table below. There is no fuzzy auto-merge, because a wrong
   merge silently corrupts credits, prerequisites and exam associations.
2. Codes are opt-in. Only the five mappings approved from the regulation carry
   a code. Every other course keeps `code = NULL` and `code_status =
   'unverified'`.

Course titles and codes are public curriculum facts. Real source files,
instructor names and student data never live in this repository.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
WHITESPACE = re.compile(r"\s+")
INVISIBLE_CHARS = (
    "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
INVISIBLE = dict.fromkeys(map(ord, INVISIBLE_CHARS), None)


def clean_text(value: str) -> str:
    """Remove directionality marks and normalize spacing, preserving meaning."""
    value = unicodedata.normalize("NFKC", value).translate(INVISIBLE)
    return WHITESPACE.sub(" ", value).strip()


def normalize_arabic(value: str) -> str:
    """Normalize Arabic for matching only (never for display)."""
    normalized = clean_text(value)
    normalized = ARABIC_DIACRITICS.sub("", normalized)
    normalized = re.sub("[إأآٱ]", "ا", normalized)
    normalized = normalized.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return WHITESPACE.sub(" ", normalized).strip().casefold()


@dataclass(frozen=True)
class CourseSpec:
    slug: str
    title_ar: str
    title_en: str
    aliases: tuple[str, ...] = ()
    code: str | None = None
    code_locator: str | None = None
    programs: tuple[str, ...] = ()
    review_note: str | None = None
    extra: dict[str, str] = field(default_factory=dict, compare=False)


# The five codes below are the only mappings approved against the regulation
# (PDF pages 19 and 22). Everything else stays unverified on purpose.
COURSE_SPECS: tuple[CourseSpec, ...] = (
    CourseSpec(
        slug="data_mining",
        title_ar="استخلاص البيانات وذكاء الأعمال",
        title_en="Data Mining and Business Intelligence",
        aliases=("استخلاص البيانات وذكاء الاعمال",),
        programs=("CS", "IS"),
    ),
    CourseSpec(
        slug="embedded_systems",
        title_ar="الأنظمة المدمجة",
        title_en="Embedded Systems",
        aliases=("نظم مدمجة", "نظم مدمجه", "الانظمه المدمجه"),
        programs=("CS", "SE"),
    ),
    CourseSpec(
        slug="computer_animation",
        title_ar="الحركة بالحاسب",
        title_en="Computer Animation",
        aliases=("انيميشن", "الانيميشن"),
        code="CS451",
        code_locator="PDF p. 19, specialization elective catalog (Computer Animation)",
        programs=("AI", "CS"),
    ),
    CourseSpec(
        slug="compilers",
        title_ar="بناء المترجمات",
        title_en="Compilers",
        aliases=("بناء المترجمات",),
        programs=("CS",),
    ),
    CourseSpec(
        slug="advanced_databases",
        title_ar="قواعد البيانات المتقدمة",
        title_en="Advanced Databases",
        programs=("CS",),
    ),
    CourseSpec(
        slug="enterprise_architecture",
        title_ar="المعمارية التكنولوجية للشركات",
        title_en="Enterprise Architecture",
        programs=("IS",),
    ),
    CourseSpec(
        slug="is_quality_assurance",
        title_ar="ضمان جودة نظم المعلومات",
        title_en="Information Systems Quality Assurance",
        programs=("IS",),
    ),
    CourseSpec(
        slug="is_networks",
        title_ar="نظم المعلومات الشبكية",
        title_en="Information Systems Networks",
        aliases=("نظم معلومات شبكية",),
        programs=("IS",),
    ),
    CourseSpec(
        slug="computer_vision",
        title_ar="الرؤية بالحاسب",
        title_en="Computer Vision",
        # `CV` is the approved student abbreviation for this course. It is a
        # whole-token alias, so `cvs` or a substring never resolves to AI421.
        aliases=("فيجن", "computer vision", "cv"),
        code="AI421",
        code_locator="PDF p. 22, level 4 fall plan (Computer Vision)",
        programs=("AI",),
    ),
    CourseSpec(
        slug="cognitive_robotics",
        title_ar="الروبوتات المعرفية",
        title_en="Cognitive Robotics",
        aliases=("روبوتكس", "الروبوتكس", "الربوتات المعرفية", "روبوتات"),
        code="AI451",
        code_locator="PDF p. 22, level 4 fall plan (Cognitive Robotics)",
        programs=("AI",),
    ),
    CourseSpec(
        slug="advanced_ml",
        title_ar="تعلم الآلة المتقدم",
        title_en="Advanced Machine Learning",
        aliases=("ماشين", "machine", "تعلم الاله المتقدم", "aml"),
        code="AI414",
        code_locator="PDF p. 19, specialization elective catalog (Advanced Machine Learning)",
        programs=("AI",),
    ),
    CourseSpec(
        slug="nlp",
        title_ar="معالجة اللغات الطبيعية",
        title_en="Natural Language Processing",
        aliases=("nlp", "معالجه اللغات الطبيعيه"),
        code="AI431",
        code_locator="PDF p. 22, level 4 fall plan (Natural Language Processing)",
        programs=("AI",),
    ),
    CourseSpec(
        slug="wireless_mobile",
        title_ar="الحوسبة اللاسلكية والمحمولة",
        title_en="Wireless and Mobile Computing",
        programs=("SE",),
    ),
    CourseSpec(
        slug="mobile_network_design",
        title_ar="تصميم برمجيات الشبكات المتنقلة",
        title_en="Mobile Network Software Design",
        programs=("SE",),
    ),
    CourseSpec(
        slug="software_quality",
        title_ar="ضمان جودة البرمجيات",
        title_en="Software Quality Assurance",
        programs=("SE",),
        review_note=(
            "Possible duplicate of 'ضمان جودة البرمجيات واختبارها'. Kept separate "
            "until a source proves they are the same course."
        ),
    ),
    CourseSpec(
        slug="software_quality_testing",
        title_ar="ضمان جودة البرمجيات واختبارها",
        title_en="Software Quality Assurance and Testing",
        programs=("SE",),
        review_note=(
            "Possible duplicate of 'ضمان جودة البرمجيات'. Kept separate until a "
            "source proves they are the same course."
        ),
    ),
    CourseSpec(
        slug="computer_security",
        title_ar="مقدمة أمن الحاسب",
        title_en="Introduction to Computer Security",
        programs=("SE",),
    ),
)


def _build_index() -> dict[str, CourseSpec]:
    index: dict[str, CourseSpec] = {}
    for spec in COURSE_SPECS:
        # English titles are first-class aliases: students ask "Computer
        # Vision" as often as "الرؤية بالحاسب". Codes live in a separate index
        # because a code must match as a whole token, never as a substring.
        for candidate in (spec.title_ar, spec.title_en, *spec.aliases):
            if not candidate:
                continue
            key = normalize_arabic(candidate)
            existing = index.get(key)
            if existing is not None and existing.slug != spec.slug:
                raise RuntimeError(
                    f"ambiguous catalog alias {candidate!r}: {existing.slug} vs {spec.slug}"
                )
            index[key] = spec
    return index


def _build_code_index() -> dict[str, CourseSpec]:
    index: dict[str, CourseSpec] = {}
    for spec in COURSE_SPECS:
        if not spec.code:
            continue
        key = normalize_arabic(spec.code)
        existing = index.get(key)
        if existing is not None and existing.slug != spec.slug:
            raise RuntimeError(f"ambiguous course code {spec.code!r}")
        index[key] = spec
    return index


ALIAS_INDEX: dict[str, CourseSpec] = _build_index()
CODE_INDEX: dict[str, CourseSpec] = _build_code_index()
SPEC_BY_SLUG: dict[str, CourseSpec] = {spec.slug: spec for spec in COURSE_SPECS}

# `AI414`, `ai 414` and `AI-414` are the same identifier. Bounded on both sides
# so `AI441` (a different, unapproved code) never resolves to AI414 and a code
# embedded in a longer token is ignored.
CODE_TOKEN_RE = re.compile(r"(?<![a-z0-9])([a-z]{2})[\s\-_]*(\d{3})(?![a-z0-9])")


def resolve_course(text: str) -> CourseSpec | None:
    """Resolve a source title to a canonical course, or None. No fuzzy match."""
    key = normalize_arabic(clean_text(text))
    if not key:
        return None
    if key in CODE_INDEX:
        return CODE_INDEX[key]
    if key in ALIAS_INDEX:
        return ALIAS_INDEX[key]
    # Some cells append a room or a second line; try the longest known alias.
    for alias, spec in sorted(ALIAS_INDEX.items(), key=lambda item: len(item[0]), reverse=True):
        if key.startswith(alias + " ") or key.endswith(" " + alias):
            return spec
    return None


def resolve_codes_in_text(text: str) -> list[CourseSpec]:
    """Approved course codes that appear as whole tokens in `text`."""
    normalized = normalize_arabic(text)
    found: dict[str, CourseSpec] = {}
    for match in CODE_TOKEN_RE.finditer(normalized):
        spec = CODE_INDEX.get(f"{match.group(1)}{match.group(2)}")
        if spec is not None:
            found[spec.slug] = spec
    return list(found.values())


def strip_program_count(header: str) -> str:
    """`علوم الحاسب (100)` -> `علوم الحاسب`.

    The number in parentheses is not interpreted: it may be a program code or a
    student count, and no source confirms which.
    """
    return re.sub(r"\s*\(\s*[^)]*\)\s*$", "", clean_text(header)).strip()
