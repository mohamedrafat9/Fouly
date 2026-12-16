"""Arabic text repair and normalization.

The fixtures are synthetic: a few words written with Arabic presentation forms
(the way some Word-generated PDFs store them), plus reversed base-letter words.
No source document is reproduced.
"""

from __future__ import annotations

from uniboot.rag.text import (
    normalize_search_text,
    reconstruct_line,
    repair_visual_span,
)


def test_normalize_search_text_unifies_letters_and_drops_diacritics() -> None:
    assert normalize_search_text("اللائحةُ الدراسيّة") == "اللايحه الدراسيه"
    assert normalize_search_text("إمتحان") == "امتحان"
    assert normalize_search_text("مُتطلَّبات") == "متطلبات"
    assert normalize_search_text("مـقـرر") == "مقرر"


def test_repair_visual_span_reverses_a_reversed_word() -> None:
    # "ةحئاللا" is "اللائحة" written backwards with base letters.
    assert repair_visual_span("ةحئاللا") == "اللائحة"


def test_repair_visual_span_reverses_word_order_for_visual_text() -> None:
    assert repair_visual_span("ةحئاللا يف") == "في اللائحة"


def test_repair_visual_span_uses_positional_forms() -> None:
    # "ﺐﻠﻄﺘﻳ" starts with a final form and ends with an initial one, which only
    # happens when glyphs are stored in visual order.
    assert repair_visual_span("ﺐﻠﻄﺘﻳ") == "يتطلب"


def test_repair_visual_span_keeps_correct_text() -> None:
    assert repair_visual_span("اللائحة الدراسية") == "اللائحة الدراسية"
    assert repair_visual_span("Course Name") == "Course Name"


def test_reconstruct_line_inserts_space_between_glued_words() -> None:
    assert reconstruct_line(["المعامل", "ساعتين"]).startswith("المعامل ساعتين")


def test_reconstruct_line_removes_dot_leaders() -> None:
    assert "...." not in reconstruct_line(["المقررات ............ 12"])


def test_repair_visual_span_reverses_a_decimal_run_as_one_unit() -> None:
    # "٢٫٠٠" (2.00) is stored visually as "٠٠٫٢"; reversing only each digit run
    # would yield the wrong "٠٠٫٢", so the separator must stay inside the run.
    assert repair_visual_span("٠٠٫٢", visual_context=True) == "٢٫٠٠"
    assert repair_visual_span("٠٠.٢", visual_context=True) == "٢.٠٠"


def test_reconstruct_line_separates_list_number_from_marks() -> None:
    # A list number and the mark that follows it arrive as separate spans.
    # Gluing them would read as the decimal "٢.٢٠" instead of "٢. ٢٠".
    assert reconstruct_line(["٢.", "٠٢"]).startswith("٢. ٠٢")
