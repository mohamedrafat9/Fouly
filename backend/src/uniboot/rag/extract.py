"""Text extraction for PDF, DOCX, TXT and URL sources.

PDF uses PyMuPDF when installed. DOCX is read with the standard library (a
`.docx` file is a zip containing `word/document.xml`), so no extra dependency is
required. URL ingestion fetches bytes with httpx and then follows the same
content-type rules.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import httpx

from uniboot.core.exceptions import InvalidRequestError
from uniboot.rag.text import reconstruct_line

MAX_DOWNLOAD_BYTES = 25_000_000

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
XML_TEXT_RE = re.compile(r"<[^>]+>")
DIGITS_RE = re.compile(r"\d+")


def _line_signature(line: str) -> str:
    """Page-number-insensitive key used to spot repeated headers/footers."""
    return " ".join(DIGITS_RE.sub("#", line).split())


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in {"script", "style", "noscript"}:
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = False
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        joined = "".join(self.parts)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()


@dataclass(frozen=True)
class ExtractedPage:
    text: str
    page_number: int | None = None


@dataclass(frozen=True)
class ExtractedDocument:
    pages: list[ExtractedPage]
    source_type: str
    detected_type: str
    title: str

    @property
    def text(self) -> str:
        return "\n\n".join(page.text for page in self.pages if page.text).strip()


def _pdf_pages(data: bytes) -> list[ExtractedPage]:
    try:
        import pymupdf
    except ImportError as exc:  # pragma: no cover - extraction extra missing
        raise InvalidRequestError(
            "PDF extraction is unavailable: install the backend `extraction` extra",
            code="pdf_support_missing",
        ) from exc
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - surface a clear validation error
        raise InvalidRequestError("the uploaded file is not a readable PDF") from exc
    try:
        pages: list[list[str]] = []
        for page in document:
            lines: list[str] = []
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") != 0:
                    continue
                for line in block["lines"]:
                    text = reconstruct_line(span.get("text", "") for span in line.get("spans", []))
                    if text:
                        lines.append(text)
            pages.append(lines)
    finally:
        document.close()

    # Running headers/footers repeat on (almost) every page and would be
    # duplicated into every chunk. Drop lines whose digit-normalized signature
    # appears on at least half of the pages.
    if len(pages) >= 4:
        frequency: dict[str, int] = {}
        for lines in pages:
            for signature in {_line_signature(line) for line in lines}:
                frequency[signature] = frequency.get(signature, 0) + 1
        threshold = max(3, len(pages) // 2)
        pages = [
            [line for line in lines if frequency[_line_signature(line)] < threshold]
            for lines in pages
        ]

    return [
        ExtractedPage(text="\n".join(lines).strip(), page_number=index + 1)
        for index, lines in enumerate(pages)
        if "\n".join(lines).strip()
    ]


def _docx_pages(data: bytes) -> list[ExtractedPage]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", errors="replace")
    except (KeyError, zipfile.BadZipFile) as exc:
        raise InvalidRequestError("the uploaded file is not a readable DOCX") from exc
    # Paragraphs are `<w:p>`; tabs/breaks become whitespace, tags are removed.
    xml = xml.replace("</w:p>", "\n\n").replace("<w:tab/>", "\t").replace("<w:br/>", "\n")
    text = XML_TEXT_RE.sub("", xml)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return [ExtractedPage(text=text, page_number=None)] if text else []


def _html_to_text(raw: str) -> str:
    parser = _HTMLText()
    parser.feed(raw)
    return parser.text()


def extract_bytes(
    data: bytes,
    *,
    filename: str,
    content_type: str | None = None,
) -> ExtractedDocument:
    """Extract text using the filename extension, then the content type."""
    suffix = Path(filename).suffix.lower()
    declared = (content_type or "").lower()

    if suffix == ".pdf" or declared == "application/pdf" or data[:5] == b"%PDF-":
        return ExtractedDocument(
            pages=_pdf_pages(data),
            source_type="pdf",
            detected_type="pdf",
            title=Path(filename).stem,
        )
    if suffix == ".docx":
        return ExtractedDocument(
            pages=_docx_pages(data),
            source_type="docx",
            detected_type="docx",
            title=Path(filename).stem,
        )
    if suffix in {".html", ".htm"} or "html" in declared:
        text = _html_to_text(data.decode("utf-8", errors="replace"))
        return ExtractedDocument(
            pages=[ExtractedPage(text=text)],
            source_type="url" if declared else "html",
            detected_type="html",
            title=Path(filename).stem or filename,
        )
    if suffix in TEXT_EXTENSIONS or declared.startswith("text/"):
        text = data.decode("utf-8-sig", errors="replace")
        return ExtractedDocument(
            pages=[ExtractedPage(text=text)],
            source_type="txt",
            detected_type="txt",
            title=Path(filename).stem or filename,
        )

    raise InvalidRequestError(
        f"unsupported document type {suffix or declared or 'unknown'!r}; "
        "supported: PDF, DOCX, TXT, HTML",
        code="unsupported_document_type",
    )


async def fetch_url(url: str, *, timeout: float = 30.0) -> tuple[bytes, str, str]:
    """Fetch a URL and return `(bytes, content_type, filename)`.

    The URL itself is the provenance. Redirects are followed by httpx; the
    caller stores the final URL as the source URI.
    """
    if not url.startswith(("http://", "https://")):
        raise InvalidRequestError("only http(s) URLs can be ingested")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if len(response.content) > MAX_DOWNLOAD_BYTES:
            raise InvalidRequestError("the remote document is too large to ingest")
        filename = Path(str(response.url).split("?")[0]).name or "document"
        return response.content, content_type, filename


def extract_path(path: Path) -> ExtractedDocument:
    if not path.exists() or not path.is_file():
        raise InvalidRequestError(f"document not found: {path}")
    return extract_bytes(path.read_bytes(), filename=path.name)
