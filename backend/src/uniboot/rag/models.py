"""Chunk storage for retrieval-augmented answers.

Structured facts stay in the academic tables. Long-form text is split into
chunks here; the embedding vector itself lives in Qdrant and is referenced by
the chunk id. Postgres is the system of record, Qdrant only the search index.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from uniboot.db.base import Base


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_document_index"),
        Index("ix_document_chunks_document_id", "document_id"),
        Index("ix_document_chunks_content_hash", "content_hash"),
        Index(
            "ix_document_chunks_search",
            text("to_tsvector('simple', search_text)"),
            postgresql_using="gin",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Normalized copy used by the lexical (full-text) index; the original text
    # is kept untouched for display and quotes.
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_number: Mapped[int | None] = mapped_column(Integer)
    locator: Mapped[str | None] = mapped_column(String(120))
    heading: Mapped[str | None] = mapped_column(Text)
    embedding_model: Mapped[str | None] = mapped_column(String(96))
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document = relationship("Document")

    @property
    def citation_locator(self) -> str:
        parts: list[str] = []
        if self.page_number is not None:
            parts.append(f"p. {self.page_number}")
        if self.locator:
            parts.append(self.locator)
        parts.append(f"chunk {self.chunk_index + 1}")
        return ", ".join(parts)
