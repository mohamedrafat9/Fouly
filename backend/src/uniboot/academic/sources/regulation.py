"""Regulation PDF ingestion.

The regulation is a *reviewable* source, not an auto-parsed one. Table cells
merge and split across rows, so this module extracts raw rows with page/table
coordinates into JSON and applies nothing to the database by default.

Only the five approved course codes can be applied (`--apply-approved`), and
only to courses that already exist. Credits, prerequisites and every other
catalog field stay untouched until the extraction has been reviewed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from uniboot.academic.catalog import COURSE_SPECS, normalize_arabic
from uniboot.academic.models import Course, Document
from uniboot.academic.sources.common import (
    SourceError,
    SourceStats,
    apply_code,
    ensure_institution,
    register_document,
    session_scope,
)

INSTITUTION_CODE = "AUNI"
INSTITUTION_NAME_AR = "جامعة أسيوط"
INSTITUTION_NAME_EN = "Assiut University"
DOCUMENT_TITLE = "AI program regulation (Faculty of Computers and Information, Assiut University)"
DEFAULT_PAGES = "16-28"


def read_pdf_metadata(pdf_path: Path, data: bytes | None = None) -> dict[str, Any]:
    """Read the PDF's own metadata, without interpreting it as a publication date.

    `creationDate`/`modDate` are PDF container timestamps and the `title` holds
    an embedded Word filename label. Neither is an official issue or effective
    date, so nothing here is promoted to `effective_from`.
    """
    payload = data if data is not None else pdf_path.read_bytes()
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - extraction extra not installed
        return {
            "available": False,
            "reason": "pymupdf is not installed; raw PDF metadata was not read",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    document = pymupdf.open(stream=payload, filetype="pdf")
    try:
        raw = {key: value for key, value in (document.metadata or {}).items() if value}
        return {
            "available": True,
            "page_count": document.page_count,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "raw": raw,
            "embedded_filename": raw.get("title"),
            "creation_date": raw.get("creationDate"),
            "mod_date": raw.get("modDate"),
            "interpretation": (
                "creationDate/modDate are PDF export timestamps; the embedded title is a "
                "Word filename label. Neither is an official issue/effective date."
            ),
        }
    finally:
        document.close()


def _pdf_timestamp(raw: str | None) -> datetime | None:
    """Parse a PDF `D:YYYYMMDDHHmmSSZ` timestamp; never guess a missing value."""
    if not raw:
        return None
    digits = raw.removeprefix("D:").strip()
    stamp = digits[:14]
    if len(stamp) < 8 or not stamp[:8].isdigit():
        return None
    try:
        parsed = datetime.strptime(stamp[:14].ljust(14, "0"), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC)


def parse_pages(spec: str) -> list[int]:
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            pages.extend(range(int(start), int(end) + 1))
        else:
            pages.append(int(part))
    if not pages:
        raise SourceError("no pages selected")
    return pages


def build_catalog(
    *,
    tables: list[dict[str, Any]],
    metadata: dict[str, Any],
    sha256: str,
    page_count: int,
    pages: list[int],
) -> dict[str, Any]:
    """Assemble the reviewable extraction payload. Pure and testable."""
    approved = [
        {
            "slug": spec.slug,
            "title_ar": spec.title_ar,
            "title_en": spec.title_en,
            "code": spec.code,
            "locator": spec.code_locator,
            "approval": "user_confirmed",
        }
        for spec in COURSE_SPECS
        if spec.code is not None
    ]
    return {
        "source": {
            "sha256": sha256,
            "page_count": page_count,
            "pages_extracted": pages,
            "pdf_metadata": metadata,
            "issuer": {
                "code": INSTITUTION_CODE,
                "name_ar": INSTITUTION_NAME_AR,
                "name_en": INSTITUTION_NAME_EN,
            },
        },
        "status": "review_required",
        "notes": [
            "Raw table rows only. Merged or split cells are preserved as extracted.",
            "Do not load credits, prerequisites or plan slots until a reviewer signs off.",
            "Only the approved_mappings below may be applied to existing courses.",
        ],
        "approved_mappings": approved,
        "tables": tables,
    }


def extract_tables(
    pdf_path: Path, pages: list[int]
) -> tuple[list[dict[str, Any]], dict[str, Any], int, str]:
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised by CLI users
        raise SourceError(
            "pymupdf is required for PDF extraction; install the 'extraction' extra"
        ) from exc

    data = pdf_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    document = pymupdf.open(pdf_path)
    tables: list[dict[str, Any]] = []
    try:
        for page_number in pages:
            if not 1 <= page_number <= document.page_count:
                raise SourceError(f"page {page_number} is outside the PDF")
            page = document[page_number - 1]
            for table_index, table in enumerate(page.find_tables().tables):
                rows = [
                    [(cell or "").replace("\n", " ").strip() for cell in row]
                    for row in table.extract()
                ]
                if any(any(cell for cell in row) for row in rows):
                    tables.append({"page": page_number, "table": table_index, "rows": rows})
        metadata = dict(document.metadata or {})
        page_count = document.page_count
    finally:
        document.close()
    return tables, metadata, page_count, digest


async def register_regulation(
    session: Any, pdf_path: Path, stats: SourceStats
) -> tuple[Document, Any]:
    data = pdf_path.read_bytes()
    metadata = read_pdf_metadata(pdf_path, data)
    institution = await ensure_institution(
        session,
        code=INSTITUTION_CODE,
        name_ar=INSTITUTION_NAME_AR,
        name_en=INSTITUTION_NAME_EN,
        stats=stats,
    )
    document, _ = await register_document(
        session,
        data=data,
        source_uri=str(pdf_path.resolve()),
        source_type="pdf",
        document_type="academic_regulation",
        title=DOCUMENT_TITLE,
        institution=institution,
        stats=stats,
        source_updated_at=_pdf_timestamp(metadata.get("mod_date")),
        version_label=None,
        metadata={
            "issuer_code": INSTITUTION_CODE,
            "issuer_name": INSTITUTION_NAME_AR,
            "pdf": metadata,
            "official_issue_date": None,
            "official_effective_date": None,
            "date_note": (
                "effective_from stays unset: the PDF exposes only an embedded Word filename "
                "label and PDF export timestamps, not an official issue/effective date."
            ),
        },
    )
    return document, institution


async def apply_approved_codes(
    session: Any, regulation_document: Document, stats: SourceStats
) -> int:
    applied = 0
    for spec in COURSE_SPECS:
        if spec.code is None:
            continue
        course = await session.scalar(
            select(Course).where(Course.title_normalized == normalize_arabic(spec.title_ar))
        )
        if course is None:
            stats.flag(
                "approved_code_without_course",
                f"{spec.code} approved but no course titled {spec.title_ar!r} exists yet",
            )
            continue
        before = course.code
        await apply_code(
            session,
            course=course,
            spec=spec,
            regulation_document=regulation_document,
            stats=stats,
        )
        if course.code != before:
            applied += 1
    return applied


def write_report(payload: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


async def _run(args: argparse.Namespace) -> None:
    pages = parse_pages(args.pages)
    tables, metadata, page_count, digest = extract_tables(args.pdf, pages)
    payload = build_catalog(
        tables=tables,
        metadata=metadata,
        sha256=digest,
        page_count=page_count,
        pages=pages,
    )
    write_report(payload, args.out)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "tables": len(tables),
                "pages": pages,
                "sha256": digest[:12],
                "approved_mappings": len(payload["approved_mappings"]),
                "output": str(args.out),
            },
            ensure_ascii=False,
        )
    )

    if args.apply_approved:
        async with session_scope() as session:
            stats = SourceStats()
            document, _ = await register_regulation(session, args.pdf, stats)
            applied = await apply_approved_codes(session, document, stats)
            await session.commit()
            print(
                json.dumps(
                    {"applied_codes": applied, **stats.as_dict()},
                    ensure_ascii=False,
                    default=lambda value: (
                        asdict(value) if hasattr(value, "__dataclass_fields__") else str(value)
                    ),
                )
            )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract a reviewable regulation catalog")
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pages", default=DEFAULT_PAGES)
    parser.add_argument(
        "--apply-approved",
        action="store_true",
        help="apply only the five approved codes to already-existing courses",
    )
    return parser


def main() -> None:
    asyncio.run(_run(_build_parser().parse_args()))


if __name__ == "__main__":
    main()
