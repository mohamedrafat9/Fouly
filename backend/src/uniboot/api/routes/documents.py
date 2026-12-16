from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, File, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import func, or_, select

from uniboot.academic.models import Document
from uniboot.api.deps import CurrentUser, DbSession
from uniboot.api.schemas import DocumentResponse, UrlIngestRequest
from uniboot.core.config import Settings, get_settings
from uniboot.core.exceptions import (
    ForbiddenError,
    InvalidRequestError,
    NotFoundError,
    PayloadTooLargeError,
)
from uniboot.rag.ingest import ingest_bytes, ingest_url
from uniboot.rag.models import DocumentChunk
from uniboot.rag.vector_store import get_vector_store

router = APIRouter(prefix="/documents", tags=["documents"])


def _owner_scope(user_id: uuid.UUID):
    owner = Document.doc_metadata["owner_id"].astext
    return or_(owner == str(user_id), owner.is_(None))


async def _chunk_counts(session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not document_ids:
        return {}
    rows = (
        await session.execute(
            select(DocumentChunk.document_id, func.count())
            .where(DocumentChunk.document_id.in_(document_ids))
            .group_by(DocumentChunk.document_id)
        )
    ).all()
    return {document_id: count for document_id, count in rows}


def _to_response(document: Document, chunk_count: int, **extra) -> DocumentResponse:
    return DocumentResponse(
        id=document.id,
        title=document.title,
        source_uri=document.source_uri,
        source_type=document.source_type,
        document_type=document.document_type,
        is_current=document.is_current,
        retrieved_at=document.retrieved_at,
        chunk_count=chunk_count,
        **extra,
    )


@router.get("", response_model=list[DocumentResponse])
async def list_documents(session: DbSession, user: CurrentUser) -> list[DocumentResponse]:
    documents = list(
        (
            await session.scalars(
                select(Document)
                .where(Document.is_current.is_(True), _owner_scope(user.id))
                .order_by(Document.retrieved_at.desc())
                .limit(200)
            )
        ).all()
    )
    counts = await _chunk_counts(session, [document.id for document in documents])
    return [_to_response(document, counts.get(document.id, 0)) for document in documents]


@router.post("", response_model=DocumentResponse, status_code=201)
async def upload_document(
    session: DbSession,
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
) -> DocumentResponse:
    settings: Settings = get_settings()
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > settings.max_upload_bytes:
            raise PayloadTooLargeError(f"the upload exceeds {settings.max_upload_bytes} bytes")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise InvalidRequestError("the uploaded file is empty")

    filename = (file.filename or "upload").strip() or "upload"
    source_uri = f"upload://{user.id}/{filename}"
    result = await ingest_bytes(
        session,
        data=data,
        filename=filename,
        source_uri=source_uri,
        document_type="knowledge",
        owner_id=user.id,
        settings=settings,
        content_type=file.content_type,
    )
    await session.commit()
    document = await session.get(Document, result.document_id)
    if document is None:  # pragma: no cover - defensive
        raise NotFoundError("document was not persisted")
    return _to_response(
        document,
        result.chunks,
        pages=result.pages,
        created=result.created,
        skipped=result.skipped,
    )


@router.post("/url", response_model=DocumentResponse, status_code=201)
async def ingest_url_document(
    payload: UrlIngestRequest,
    session: DbSession,
    user: CurrentUser,
) -> DocumentResponse:
    settings: Settings = get_settings()
    result = await ingest_url(
        session,
        url=payload.url,
        document_type=payload.document_type,
        owner_id=user.id,
        settings=settings,
        title=payload.title,
    )
    await session.commit()
    document = await session.get(Document, result.document_id)
    if document is None:  # pragma: no cover - defensive
        raise NotFoundError("document was not persisted")
    return _to_response(
        document,
        result.chunks,
        pages=result.pages,
        created=result.created,
        skipped=result.skipped,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID, session: DbSession, user: CurrentUser
) -> Response:
    document = await session.get(Document, document_id)
    if document is None:
        raise NotFoundError("document not found")
    owner = (document.doc_metadata or {}).get("owner_id")
    if owner != str(user.id):
        raise ForbiddenError("only the uploader can delete this document")
    await get_vector_store(get_settings()).delete_document(document.id)
    await session.delete(document)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
