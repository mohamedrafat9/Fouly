"""Qdrant adapter.

The vector store is a search index only: `document_chunks` in PostgreSQL is the
system of record. Point ids are chunk UUIDs, so re-indexing the same chunk
overwrites rather than duplicates.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qmodels

from uniboot.core.config import Settings
from uniboot.core.exceptions import ProviderError
from uniboot.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class VectorHit:
    chunk_id: uuid.UUID
    score: float
    payload: dict[str, Any]


class VectorStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.collection = settings.qdrant_collection
        if settings.qdrant_local_path:
            self.client = AsyncQdrantClient(path=settings.qdrant_local_path)
        else:
            self.client = AsyncQdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key,
                timeout=10,
            )
        self._ready = False

    async def close(self) -> None:
        await self.client.close()

    async def ensure_collection(self) -> None:
        if self._ready:
            return
        try:
            exists = await self.client.collection_exists(self.collection)
            if not exists:
                await self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config=qmodels.VectorParams(
                        size=self.settings.embedding_dim,
                        distance=qmodels.Distance.COSINE,
                    ),
                )
                logger.info("created Qdrant collection %s", self.collection)
        except Exception as exc:  # noqa: BLE001 - report a clear provider error
            raise ProviderError(f"Qdrant is unavailable: {type(exc).__name__}") from exc
        self._ready = True

    async def upsert(
        self,
        *,
        chunk_id: uuid.UUID,
        vector: list[float],
        payload: dict[str, Any],
    ) -> None:
        await self.ensure_collection()
        try:
            await self.client.upsert(
                collection_name=self.collection,
                points=[
                    qmodels.PointStruct(
                        id=str(chunk_id),
                        vector=vector,
                        payload=payload,
                    )
                ],
                wait=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Qdrant upsert failed: {type(exc).__name__}") from exc

    async def delete_document(self, document_id: uuid.UUID) -> None:
        await self.ensure_collection()
        try:
            await self.client.delete(
                collection_name=self.collection,
                points_selector=qmodels.FilterSelector(
                    filter=qmodels.Filter(
                        must=[
                            qmodels.FieldCondition(
                                key="document_id",
                                match=qmodels.MatchValue(value=str(document_id)),
                            )
                        ]
                    )
                ),
                wait=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Qdrant delete failed: {type(exc).__name__}") from exc

    async def search(
        self,
        *,
        vector: list[float],
        limit: int,
        owner_id: uuid.UUID | None,
        owner_is_admin: bool = False,
    ) -> list[VectorHit]:
        await self.ensure_collection()
        query_filter = None
        if not owner_is_admin:
            allowed = [""] if owner_id is None else [str(owner_id), ""]
            query_filter = qmodels.Filter(
                must=[
                    qmodels.FieldCondition(
                        key="owner_id",
                        match=qmodels.MatchAny(any=allowed),
                    )
                ]
            )
        try:
            response = await self.client.query_points(
                collection_name=self.collection,
                query=vector,
                limit=limit,
                query_filter=query_filter,
                with_payload=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"Qdrant search failed: {type(exc).__name__}") from exc

        hits: list[VectorHit] = []
        for point in response.points:
            try:
                chunk_id = uuid.UUID(str(point.id))
            except ValueError:
                logger.warning("ignoring non-UUID Qdrant point id %s", point.id)
                continue
            hits.append(
                VectorHit(
                    chunk_id=chunk_id,
                    score=float(point.score or 0.0),
                    payload=dict(point.payload or {}),
                )
            )
        return hits


_store: VectorStore | None = None


def get_vector_store(settings: Settings) -> VectorStore:
    global _store
    if _store is None or _store.settings != settings:
        _store = VectorStore(settings)
    return _store


async def close_vector_store() -> None:
    global _store
    if _store is not None:
        await _store.close()
        _store = None
