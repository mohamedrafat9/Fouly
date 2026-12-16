"""HTTP API behaviour against a scratch PostgreSQL database.

Skipped unless `UNIBOOT_TEST_DATABASE_URL` points at a disposable database.
Embeddings use the deterministic `hashing` provider and answers use the
`dev-extractive` path, so no API key or Qdrant server is required.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from uniboot.core.config import get_settings
from uniboot.db.base import Base
from uniboot.db.session import dispose_engine
from uniboot.main import create_app
from uniboot.rag.vector_store import close_vector_store

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DATABASE_URL = os.environ.get("UNIBOOT_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="set UNIBOOT_TEST_DATABASE_URL to run scratch-database tests",
)


@pytest.fixture(scope="session", autouse=True)
def migrate_scratch_database() -> None:
    if not DATABASE_URL:
        return
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_ROOT,
        env={**os.environ, "DATABASE_URL": DATABASE_URL},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
async def client(tmp_path, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL or "")
    monkeypatch.setenv("QDRANT_LOCAL_PATH", str(tmp_path / "qdrant"))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "hashing")
    monkeypatch.setenv("LLM_PROVIDER", "dev-extractive")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "2048")

    await close_vector_store()
    await dispose_engine()
    get_settings.cache_clear()

    engine = create_async_engine(DATABASE_URL)
    try:
        async with engine.begin() as connection:
            for table in reversed(Base.metadata.sorted_tables):
                await connection.execute(text(f'TRUNCATE TABLE "{table.name}" CASCADE'))
    finally:
        await engine.dispose()

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http

    await close_vector_store()
    await dispose_engine()
    get_settings.cache_clear()


async def _register(client: httpx.AsyncClient, email: str) -> str:
    response = await client.post(
        "/api/v1/auth/users", json={"email": email, "display_name": email.split("@")[0]}
    )
    assert response.status_code == 201, response.text
    return response.json()["api_key"]


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _sse_events(body: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        name = None
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data = json.loads(line.removeprefix("data: "))
        if name and data is not None:
            events.append((name, data))
    return events


async def test_registration_and_me(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/auth/users", json={"email": "Student@Example.com"})
    assert response.status_code == 201
    body = response.json()
    assert body["user"]["email"] == "student@example.com"
    assert body["api_key"].startswith("ub_")

    me = await client.get("/api/v1/auth/me", headers=_auth(body["api_key"]))
    assert me.status_code == 200
    assert me.json()["email"] == "student@example.com"

    missing = await client.get("/api/v1/auth/me")
    assert missing.status_code == 401


async def test_conversations_are_user_scoped(client: httpx.AsyncClient) -> None:
    owner = _auth(await _register(client, "owner@example.com"))
    stranger = _auth(await _register(client, "stranger@example.com"))

    created = await client.post("/api/v1/conversations", json={}, headers=owner)
    assert created.status_code == 201
    conversation_id = created.json()["id"]

    listing = await client.get("/api/v1/conversations", headers=stranger)
    assert listing.status_code == 200
    assert listing.json() == []

    forbidden = await client.get(f"/api/v1/conversations/{conversation_id}", headers=stranger)
    assert forbidden.status_code == 403

    renamed = await client.patch(
        f"/api/v1/conversations/{conversation_id}",
        json={"title": "عنوان جديد"},
        headers=owner,
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "عنوان جديد"

    deleted = await client.delete(f"/api/v1/conversations/{conversation_id}", headers=owner)
    assert deleted.status_code == 204


async def test_chat_streams_and_persists(client: httpx.AsyncClient) -> None:
    key = _auth(await _register(client, "chat@example.com"))

    response = await client.post("/api/v1/chat", json={"message": "؟"}, headers=key)
    assert response.status_code == 200
    events = _sse_events(response.text)
    names = [name for name, _ in events]
    assert names[0] == "meta"
    assert "token" in names
    assert names[-1] == "done"

    meta = next(data for name, data in events if name == "meta")
    assert meta["mode"] == "clarification"
    answer = "".join(data["text"] for name, data in events if name == "token")
    assert answer.strip()

    detail = await client.get(f"/api/v1/conversations/{meta['conversation_id']}", headers=key)
    assert detail.status_code == 200
    messages = detail.json()["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert messages[-1]["retrieval_mode"] == "clarification"


async def test_document_upload_retrieval_and_delete(client: httpx.AsyncClient) -> None:
    key = _auth(await _register(client, "docs@example.com"))
    content = (
        "سياسة الحضور والغياب\n"
        "يجب على الطالب حضور ما لا يقل عن خمسة وسبعين بالمائة من المحاضرات.\n"
        "من يتجاوز نسبة الغياب المسموح بها يحرم من دخول الامتحان النهائي.\n"
    ).encode()

    upload = await client.post(
        "/api/v1/documents",
        files={"file": ("attendance.txt", content, "text/plain")},
        headers=key,
    )
    assert upload.status_code == 201, upload.text
    document = upload.json()
    assert document["chunk_count"] > 0

    listing = await client.get("/api/v1/documents", headers=key)
    assert [item["id"] for item in listing.json()] == [document["id"]]

    chat = await client.post(
        "/api/v1/chat",
        json={"message": "ما نسبة الحضور المطلوبة في سياسة الحضور؟"},
        headers=key,
    )
    assert chat.status_code == 200
    events = _sse_events(chat.text)
    meta = next(data for name, data in events if name == "meta")
    assert meta["mode"] == "document"
    citations = next(data for name, data in events if name == "citations")["citations"]
    assert any(item["kind"] == "document" for item in citations)

    deleted = await client.delete(f"/api/v1/documents/{document['id']}", headers=key)
    assert deleted.status_code == 204
    listing = await client.get("/api/v1/documents", headers=key)
    assert listing.json() == []


async def test_upload_validation(client: httpx.AsyncClient) -> None:
    key = _auth(await _register(client, "upload@example.com"))

    unsupported = await client.post(
        "/api/v1/documents",
        files={"file": ("archive.zip", b"\x00\x01binary", "application/zip")},
        headers=key,
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "unsupported_document_type"

    empty = await client.post(
        "/api/v1/documents",
        files={"file": ("empty.txt", b"", "text/plain")},
        headers=key,
    )
    assert empty.status_code == 400

    too_large = await client.post(
        "/api/v1/documents",
        files={"file": ("large.txt", b"a" * 4096, "text/plain")},
        headers=key,
    )
    assert too_large.status_code == 413


async def test_health_readiness_reports_checks(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": True, "vector_store": True}
