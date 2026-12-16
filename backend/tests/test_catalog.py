from __future__ import annotations

import pytest

from uniboot.academic.catalog import (
    COURSE_SPECS,
    clean_text,
    normalize_arabic,
    resolve_course,
    strip_program_count,
)


def test_only_five_courses_have_an_approved_code() -> None:
    coded = {spec.code for spec in COURSE_SPECS if spec.code}
    assert coded == {"CS451", "AI421", "AI414", "AI431", "AI451"}


def test_every_coded_course_cites_a_locator() -> None:
    for spec in COURSE_SPECS:
        if spec.code:
            assert spec.code_locator, spec.slug


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("الحركة بالحاسب", "computer_animation"),
        ("انيميشن", "computer_animation"),
        ("فيجن", "computer_vision"),
        ("cv", "computer_vision"),
        ("تعلم الالة المتقدم", "advanced_ml"),
        ("ماشين", "advanced_ml"),
        ("معالجة اللغات الطبيعية", "nlp"),
        ("الربوتات المعرفية", "cognitive_robotics"),
        ("روبوتكس", "cognitive_robotics"),
    ],
)
def test_schedule_titles_resolve_to_reviewed_courses(title: str, slug: str) -> None:
    spec = resolve_course(title)
    assert spec is not None
    assert spec.slug == slug


def test_unknown_title_is_not_guessed() -> None:
    assert resolve_course("مادة غير معروفة تماما") is None


def test_quality_titles_are_not_fuzzy_merged() -> None:
    first = resolve_course("ضمان جودة البرمجيات")
    second = resolve_course("ضمان جودة البرمجيات واختبارها")
    assert first is not None and second is not None
    assert first.slug != second.slug


def test_arabic_normalization_only_affects_matching() -> None:
    assert normalize_arabic("الأنظمة المدمجة") == normalize_arabic("الانظمه المدمجه")
    assert normalize_arabic("  الحركة   بالحاسب ") == "الحركه بالحاسب"
    # Display text keeps the original letters.
    assert clean_text("الأنظمة المدمجة") == "الأنظمة المدمجة"


def test_clean_text_removes_directionality_marks() -> None:
    assert clean_text("17\u202a-\u202cdec") == "17-dec"


def test_program_header_count_is_not_interpreted() -> None:
    assert strip_program_count("علوم الحاسب (100)") == "علوم الحاسب"
    assert strip_program_count("ذكاء اصطناعي") == "ذكاء اصطناعي"
