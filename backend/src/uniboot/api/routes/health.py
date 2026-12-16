from typing import Annotated

from fastapi import APIRouter, Depends, Response
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.api.deps import get_db
from uniboot.core.config import Settings, get_settings
from uniboot.core.logging import get_logger
from uniboot.rag.vector_store import get_vector_store

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


@router.get("/health")
async def health(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, object]:
    """Liveness probe. Does not touch external services.

    Provider names and readiness are included so the UI can show which real
    models are active (or warn that a provider is selected but not configured).
    No key material is ever returned.
    """
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "providers": {
            "llm": settings.llm_provider,
            "llm_model": settings.resolved_llm_model,
            "llm_ready": settings.llm_ready,
            "embeddings": settings.embedding_provider,
            "embedding_model": (
                settings.cohere_embedding_model
                if settings.embedding_provider == "cohere"
                else settings.embedding_model
            ),
            "embeddings_ready": settings.embedding_ready,
        },
    }


async def _check_database(session: AsyncSession) -> bool:
    try:
        await session.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001 - readiness must never raise
        logger.warning("database readiness check failed: %s", type(exc).__name__)
        return False


async def _check_qdrant(settings: Settings) -> bool:
    try:
        if settings.qdrant_local_path:
            # A local Qdrant directory can only be opened by one client, so
            # reuse the application's shared instance.
            await get_vector_store(settings).client.get_collections()
        else:
            client = AsyncQdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key,
                timeout=2,
            )
            try:
                await client.get_collections()
            finally:
                await client.close()
        return True
    except Exception as exc:  # noqa: BLE001 - readiness must never raise
        logger.warning("qdrant readiness check failed: %s", type(exc).__name__)
        return False


@router.get("/health/ready")
async def readiness(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, object]:
    """Readiness probe. Returns 503 when a dependency is unavailable."""
    checks = {
        "database": await _check_database(session),
        "vector_store": await _check_qdrant(settings),
        "llm": settings.llm_ready,
        "embeddings": settings.embedding_ready,
    }
    ready = all(checks.values())
    if not ready:
        response.status_code = 503
    return {
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "providers": {
            "llm": settings.llm_provider,
            "llm_model": settings.resolved_llm_model,
            "embeddings": settings.embedding_provider,
            "embedding_model": (
                settings.cohere_embedding_model
                if settings.embedding_provider == "cohere"
                else settings.embedding_model
            ),
        },
    }
