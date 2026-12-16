"""Embedding providers.

`openai-compatible` talks to any `/embeddings` endpoint. `hashing` is a
deterministic offline provider for development and tests: it is not a semantic
model, so answers built from it must be labelled as dev-mode.
"""

from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod

import httpx

from uniboot.core.config import Settings
from uniboot.core.exceptions import ProviderError

TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    lowered = text.lower()
    words = TOKEN_RE.findall(lowered)
    grams: list[str] = []
    for word in words:
        if len(word) <= 3:
            grams.append(word)
        else:
            grams.extend(word[i : i + 3] for i in range(len(word) - 2))
    return words + grams


class EmbeddingProvider(ABC):
    name: str

    def __init__(self, dimension: int) -> None:
        self.dimension = dimension

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per input text."""

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed texts that are stored and searched as documents."""
        return await self.embed(texts)

    async def embed_query(self, text: str) -> list[float]:
        """Embed a user question (providers may use a different input type)."""
        return await self.embed_one(text)

    async def embed_one(self, text: str) -> list[float]:
        vectors = await self.embed([text])
        return vectors[0]

    @property
    def model_name(self) -> str:
        return self.name


class HashingEmbeddingProvider(EmbeddingProvider):
    name = "hashing-dev"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vector = [0.0] * self.dimension
            for token in _tokens(text):
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "big") % self.dimension
                sign = 1.0 if digest[4] % 2 == 0 else -1.0
                vector[bucket] += sign
            norm = math.sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors


class OpenAIEmbeddingProvider(EmbeddingProvider):
    name = "openai-compatible"

    def __init__(self, settings: Settings, dimension: int) -> None:
        super().__init__(dimension)
        self.settings = settings
        self.model = settings.embedding_model
        if not settings.embedding_api_key:
            raise ProviderError(
                "EMBEDDING_API_KEY is not configured; use EMBEDDING_PROVIDER=hashing "
                "for offline development"
            )

    @property
    def model_name(self) -> str:
        return self.model or self.name

    async def embed(self, texts: list[str]) -> list[list[float]]:
        results: list[list[float]] = []
        batch_size = max(1, self.settings.embedding_batch_size)
        headers = {
            "Authorization": f"Bearer {self.settings.embedding_api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(
            base_url=self.settings.embedding_base_url.rstrip("/"),
            timeout=self.settings.embedding_timeout_seconds,
        ) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                try:
                    response = await client.post(
                        "/embeddings", json={"model": self.model, "input": batch}, headers=headers
                    )
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise ProviderError(f"embedding request failed: {exc}") from exc
                payload = response.json()
                rows = sorted(payload.get("data", []), key=lambda row: row.get("index", 0))
                if len(rows) != len(batch):
                    raise ProviderError("embedding provider returned a different number of vectors")
                for row in rows:
                    vector = row.get("embedding")
                    if not isinstance(vector, list):
                        raise ProviderError("embedding provider returned a malformed vector")
                    results.append([float(value) for value in vector])
        return results


class CohereEmbeddingProvider(EmbeddingProvider):
    """Cohere native embedding endpoint with input-type separation.

    Cohere embeds a stored passage differently from a search question
    (`search_document` vs `search_query`); mixing them silently degrades
    retrieval quality, so the two calls are kept distinct.
    """

    name = "cohere"
    MAX_BATCH_SIZE = 96

    def __init__(self, settings: Settings, dimension: int) -> None:
        super().__init__(dimension)
        self.settings = settings
        self.model = settings.cohere_embedding_model
        self.api_key = settings.cohere_api_key or settings.embedding_api_key
        if not self.api_key:
            raise ProviderError(
                "COHERE_API_KEY (or EMBEDDING_API_KEY) is not configured; use "
                "EMBEDDING_PROVIDER=hashing for offline development"
            )
        self.batch_size = min(
            max(1, settings.cohere_batch_size), self.MAX_BATCH_SIZE
        )

    @property
    def model_name(self) -> str:
        return self.model

    async def _embed(self, texts: list[str], *, input_type: str) -> list[list[float]]:
        if not texts:
            return []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(
            base_url=self.settings.cohere_base_url.rstrip("/"),
            timeout=self.settings.embedding_timeout_seconds,
        ) as client:
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                payload = {
                    "model": self.model,
                    "texts": batch,
                    "input_type": input_type,
                    "embedding_types": ["float"],
                    "output_dimension": self.dimension,
                }
                try:
                    response = await client.post("/embed", json=payload, headers=headers)
                except httpx.HTTPError as exc:
                    raise ProviderError(f"Cohere embedding request failed: {exc}") from exc
                if response.status_code == 401:
                    raise ProviderError("Cohere rejected the API key (401)")
                if response.status_code == 403:
                    raise ProviderError("Cohere denied access to the embedding model (403)")
                if response.status_code == 429:
                    raise ProviderError("Cohere embedding rate limit exceeded (429)")
                if response.status_code >= 400:
                    raise ProviderError(
                        f"Cohere embedding request returned {response.status_code}"
                    )
                data = response.json()
                rows = (data.get("embeddings") or {}).get("float") or data.get("embeddings")
                if not isinstance(rows, list) or len(rows) != len(batch):
                    raise ProviderError(
                        "Cohere returned a different number of embeddings"
                    )
                for vector in rows:
                    if not isinstance(vector, list) or len(vector) != self.dimension:
                        raise ProviderError(
                            "Cohere returned an unexpected embedding dimension "
                            f"(expected {self.dimension})"
                        )
                    vectors.append([float(value) for value in vector])
        return vectors

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embed_documents(texts)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, input_type="search_document")

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self._embed([text], input_type="search_query")
        return vectors[0]


def get_embedding_provider(settings: Settings) -> EmbeddingProvider:
    if settings.embedding_provider == "hashing":
        return HashingEmbeddingProvider(settings.embedding_dim)
    if settings.embedding_provider == "cohere":
        return CohereEmbeddingProvider(settings, settings.embedding_dim)
    return OpenAIEmbeddingProvider(settings, settings.embedding_dim)
