from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration.

    Every value can be overridden with an environment variable of the same
    name (case-insensitive) or through `backend/.env`.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "uniboot-ai"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"
    api_prefix: str = "/api/v1"

    log_level: str = "INFO"
    log_json: bool = False

    # Comma-separated origins, e.g. "http://localhost:5173,http://localhost:4173"
    cors_origins: str = "http://localhost:5173,http://localhost:4173"

    # PostgreSQL (application data + conversations)
    database_url: str = "postgresql+asyncpg://uniboot:uniboot@localhost:5435/uniboot"

    # Qdrant (vector retrieval). Set `qdrant_local_path` to use the embedded
    # local engine instead of a running server (development/tests only).
    qdrant_url: str = "http://localhost:6335"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "uniboot_documents"
    qdrant_local_path: str | None = None

    # Upload limits and registration
    max_upload_bytes: int = 10_000_000
    allow_registration: bool = True

    # LLM provider. `groq` is an explicit preset for Groq's OpenAI-compatible
    # endpoint; `openai-compatible` covers OpenAI, OpenRouter, vLLM, ...
    llm_provider: Literal["openai-compatible", "groq", "dev-extractive"] = (
        "openai-compatible"
    )
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1024
    llm_timeout_seconds: float = 60.0

    # Groq preset: used when LLM_PROVIDER=groq, so only GROQ_API_KEY is needed.
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    # Embeddings. `cohere` uses Cohere's native /embed endpoint because it
    # requires an `input_type` (search_document vs search_query) that the
    # OpenAI-compatible schema cannot express.
    embedding_provider: Literal["openai-compatible", "cohere", "hashing"] = (
        "openai-compatible"
    )
    embedding_model: str = "text-embedding-3-small"
    embedding_api_key: str | None = None
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_dim: int = 1536
    embedding_batch_size: int = 64
    embedding_timeout_seconds: float = 30.0

    # Cohere preset: used when EMBEDDING_PROVIDER=cohere.
    cohere_api_key: str | None = None
    cohere_embedding_model: str = "embed-v5.0-fast"
    cohere_base_url: str = "https://api.cohere.com/v2"
    # Cohere accepts at most 96 texts per request.
    cohere_batch_size: int = 96

    # Retrieval defaults
    top_k: int = 5
    similarity_threshold: float = 0.2
    chunk_size: int = 1000
    chunk_overlap: int = 150

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def resolved_llm_base_url(self) -> str:
        return self.groq_base_url if self.llm_provider == "groq" else self.llm_base_url

    @property
    def resolved_llm_model(self) -> str:
        return self.groq_model if self.llm_provider == "groq" else self.llm_model

    @property
    def llm_api_key_for_provider(self) -> str | None:
        """Groq keys come from GROQ_API_KEY; other providers from LLM_API_KEY."""
        if self.llm_provider == "groq":
            return self.groq_api_key or self.llm_api_key
        return self.llm_api_key

    @property
    def llm_ready(self) -> bool:
        if self.llm_provider == "dev-extractive":
            return True
        return bool(self.llm_api_key_for_provider)

    @property
    def embedding_ready(self) -> bool:
        if self.embedding_provider == "hashing":
            return True
        if self.embedding_provider == "cohere":
            return bool(self.cohere_api_key or self.embedding_api_key)
        return bool(self.embedding_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
