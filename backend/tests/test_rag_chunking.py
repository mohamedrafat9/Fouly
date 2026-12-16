"""Heading-aware chunking and table-of-contents suppression."""

from __future__ import annotations

from uniboot.rag.chunking import is_table_of_contents, split_sections


def test_contents_page_is_detected() -> None:
    lines = ["المحتوى"] + [
        f"مادة){(index + 1)}(عنوان القسم {index + 1}" + " ٣" for index in range(8)
    ]

    assert is_table_of_contents("\n".join(lines))


def test_contents_field_label_is_not_a_table_of_contents() -> None:
    page = "\n".join(
        [
            "Contents",
            "An introduction to computer vision.",
            "Prerequisites: AI201",
            "Credits 3 Hours",
            "Textbook and references",
            "Assessment: final exam and labs",
            "Week 1: image formation",
            "Week 2: filtering",
        ]
    )

    assert not is_table_of_contents(page)


def test_split_sections_carries_the_heading_into_its_chunks() -> None:
    page = "مادة)٦(نظام الدراسة والتخرج\na.\nيتطلب الحصول على درجة البكالوريوس ١٤٤ ساعة."

    sections = split_sections(page)

    assert sections[0][0] == "مادة)٦(نظام الدراسة والتخرج"
    assert "مادة)٦(نظام الدراسة والتخرج" in sections[0][1]
    assert "١٤٤" in sections[0][1]
