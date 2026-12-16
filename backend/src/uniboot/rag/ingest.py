"""Document ingestion: extract → chunk → persist → embed → index.

PostgreSQL stores the chunks and their provenance; Qdrant stores the vectors.
Re-ingesting identical bytes is a no-op. A changed document supersedes the
previous row (existing behaviour of `register_document`); its PostgreSQL chunks
are retained, while its vectors are removed from the search index.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.academic.models import Document
from uniboot.academic.sources.common import SourceStats, register_document, utcnow
from uniboot.core.config import Settings
from uniboot.rag.chunking import chunk_text, is_table_of_contents, split_sections
from uniboot.rag.embeddings import get_embedding_provider
from uniboot.rag.extract import ExtractedDocument, extract_bytes, extract_path, fetch_url
from uniboot.rag.models import DocumentChunk
from uniboot.rag.text import normalize_search_text
from uniboot.rag.vector_store import get_vector_store


@dataclass
class IngestResult:
    document_id: uuid.UUID
    created: bool
    superseded_document_id: uuid.UUID | None
    pages: int
    chunks: int
    vectors: int
    skipped: bool
    title: str
    source_uri: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_id": str(self.document_id),
            "created": self.created,
            "superseded_document_id": (
                str(self.superseded_document_id) if self.superseded_document_id else None
            ),
            "pages": self.pages,
            "chunks": self.chunks,
            "vectors": self.vectors,
            "skipped": self.skipped,
            "title": self.title,
            "source_uri": self.source_uri,
        }


async def _index_chunks(
    session: AsyncSession,
    *,
    document: Document,
    extracted: ExtractedDocument,
    settings: Settings,
    owner_id: uuid.UUID | None,
    force: bool,
) -> tuple[int, int]:
    existing = list(
        (
            await session.scalars(
                select(DocumentChunk).where(DocumentChunk.document_id == document.id)
            )
        ).all()
    )
    provider = get_embedding_provider(settings)
    store = get_vector_store(settings)

    if existing and not force:
        return 0, 0

    if existing and force:
        # Drop the old vectors too: new chunks get new ids, so the old points
        # would otherwise remain forever as unreachable orphans.
        await store.delete_document(document.id)
        await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
        existing = []

    planned: list[tuple[DocumentChunk, str]] = []
    cursor = 0
    current_heading: str | None = None
    for page in extracted.pages:
        if is_table_of_contents(page.text):
            continue
        for heading, section_text in split_sections(page.text, current_heading):
            current_heading = heading or current_heading
            for chunk in chunk_text(
                section_text,
                size=settings.chunk_size,
                overlap=settings.chunk_overlap,
                page_number=page.page_number,
                heading=heading,
            ):
                row = DocumentChunk(
                    document_id=document.id,
                    chunk_index=cursor,
                    content=chunk.text,
                    search_text=normalize_search_text(chunk.text),
                    content_hash=chunk.content_hash,
                    char_count=len(chunk.text),
                    page_number=chunk.page_number,
                    locator=f"chars {chunk.start}-{chunk.end}",
                    heading=chunk.heading,
                )
                session.add(row)
                planned.append((row, chunk.text))
                cursor += 1

    await session.flush()
    if not planned:
        return 0, 0

    vectors = await provider.embed_documents([text for _, text in planned])
    if len(vectors) != len(planned):
        raise RuntimeError("embedding provider returned a different number of vectors")

    model_name = provider.model_name
    for (row, _text), vector in zip(planned, vectors, strict=True):
        row.embedding_model = model_name
        row.embedded_at = utcnow()
        payload = {
            "document_id": str(document.id),
            "chunk_id": str(row.id),
            "chunk_index": row.chunk_index,
            "source_uri": document.source_uri,
            "title": document.title,
            "page_number": row.page_number,
            "owner_id": str(owner_id) if owner_id else "",
            "document_type": document.document_type,
        }
        await store.upsert(chunk_id=row.id, vector=vector, payload=payload)

    return len(planned), len(planned)


async def ingest_extracted(
    session: AsyncSession,
    *,
    extracted: ExtractedDocument,
    data: bytes,
    source_uri: str,
    document_type: str,
    title: str | None,
    owner_id: uuid.UUID | None,
    settings: Settings,
    language: str = "ar",
    stats: SourceStats | None = None,
    force: bool = False,
    version_label: str | None = None,
) -> IngestResult:
    stats = stats or SourceStats()
    document, created = await register_document(
        session,
        data=data,
        source_uri=source_uri,
        source_type=extracted.source_type,
        document_type=document_type,
        title=title or extracted.title or Path(source_uri).name or "document",
        institution=None,
        stats=stats,
        source_updated_at=None,
        version_label=version_label,
        metadata={
            "sha256": hashlib.sha256(data).hexdigest(),
            "detected_type": extracted.detected_type,
            "owner_id": str(owner_id) if owner_id else None,
            "ingested_by": "rag",
        },
        language=language,
    )
    superseded_id = document.supersedes_document_id
    if superseded_id is not None:
        # Index-only cleanup; the superseded PostgreSQL chunks stay as history.
        await get_vector_store(settings).delete_document(superseded_id)

    indexed, vectors = await _index_chunks(
        session,
        document=document,
        extracted=extracted,
        settings=settings,
        owner_id=owner_id,
        force=force,
    )
    await session.flush()
    return IngestResult(
        document_id=document.id,
        created=created,
        superseded_document_id=superseded_id,
        pages=len(extracted.pages),
        chunks=indexed,
        vectors=vectors,
        skipped=not created and indexed == 0,
        title=document.title,
        source_uri=source_uri,
    )


async def ingest_bytes(
    session: AsyncSession,
    *,
    data: bytes,
    filename: str,
    source_uri: str,
    document_type: str,
    owner_id: uuid.UUID | None,
    settings: Settings,
    title: str | None = None,
    content_type: str | None = None,
    language: str = "ar",
    stats: SourceStats | None = None,
    force: bool = False,
) -> IngestResult:
    if not data:
        raise ValueError("empty document")
    extracted = extract_bytes(data, filename=filename, content_type=content_type)
    return await ingest_extracted(
        session,
        extracted=extracted,
        data=data,
        source_uri=source_uri,
        document_type=document_type,
        title=title,
        owner_id=owner_id,
        settings=settings,
        language=language,
        stats=stats,
        force=force,
    )


async def ingest_file(
    session: AsyncSession,
    *,
    path: Path,
    document_type: str,
    owner_id: uuid.UUID | None,
    settings: Settings,
    title: str | None = None,
    stats: SourceStats | None = None,
    force: bool = False,
) -> IngestResult:
    extracted = extract_path(path)
    return await ingest_extracted(
        session,
        extracted=extracted,
        data=path.read_bytes(),
        source_uri=str(path.resolve()),
        document_type=document_type,
        title=title,
        owner_id=owner_id,
        settings=settings,
        stats=stats,
        force=force,
    )


async def ingest_url(
    session: AsyncSession,
    *,
    url: str,
    document_type: str,
    owner_id: uuid.UUID | None,
    settings: Settings,
    title: str | None = None,
    stats: SourceStats | None = None,
    force: bool = False,
) -> IngestResult:
    data, content_type, filename = await fetch_url(url)
    return await ingest_bytes(
        session,
        data=data,
        filename=filename,
        source_uri=url,
        document_type=document_type,
        owner_id=owner_id,
        settings=settings,
        title=title,
        content_type=content_type,
        stats=stats,
        force=force,
    )
