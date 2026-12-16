"""Chunking and extraction behaviour (no database, no network)."""

from __future__ import annotations

import io
import zipfile

import pytest

from uniboot.core.exceptions import InvalidRequestError
from uniboot.rag.chunking import chunk_text
from uniboot.rag.extract import extract_bytes


def test_chunk_text_covers_all_content_in_order() -> None:
    text = "\n\n".join(f"الفقرة رقم {index} " + "كلمة " * 60 for index in range(6))
    chunks = chunk_text(text, size=400, overlap=50)

    assert chunks
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))
    assert all(len(chunk.text) <= 400 for chunk in chunks)
    # Later chunks start before the previous one ends (the overlap).
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert current.start < previous.end


def test_chunk_text_rejects_bad_overlap() -> None:
    with pytest.raises(ValueError):
        chunk_text("text", size=10, overlap=10)


def test_extract_txt() -> None:
    extracted = extract_bytes("مرحبا".encode(), filename="note.txt")

    assert extracted.detected_type == "txt"
    assert extracted.text == "مرحبا"


def test_extract_docx_from_zip() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r><w:t>الخطة الدراسية</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>الفصل الأول</w:t></w:r></w:p></w:body></w:document>",
        )

    extracted = extract_bytes(buffer.getvalue(), filename="plan.docx")

    assert extracted.detected_type == "docx"
    assert "الخطة الدراسية" in extracted.text
    assert "الفصل الأول" in extracted.text


def test_extract_rejects_unknown_binary() -> None:
    with pytest.raises(InvalidRequestError) as excinfo:
        extract_bytes(b"\x00\x01binary", filename="archive.zip")

    assert excinfo.value.code == "unsupported_document_type"
