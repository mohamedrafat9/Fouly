"""Cohere embeddings keep document and query input types separate."""

from __future__ import annotations

import asyncio

from uniboot.core.config import Settings
from uniboot.rag.embeddings import CohereEmbeddingProvider


def test_cohere_uses_document_and_query_input_types(monkeypatch) -> None:
    calls: list[tuple[str, list[str]]] = []

    async def fake_embed(self, texts, *, input_type):  # noqa: ANN001
        calls.append((input_type, list(texts)))
        return [[0.0, 0.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(CohereEmbeddingProvider, "_embed", fake_embed)
    settings = Settings(_env_file=None, cohere_api_key="test-key", embedding_dim=4)
    provider = CohereEmbeddingProvider(settings, 4)

    asyncio.run(provider.embed_documents(["نص محفوظ"]))
    asyncio.run(provider.embed_query("سؤال الطالب"))

    assert calls[0][0] == "search_document"
    assert calls[1][0] == "search_query"
