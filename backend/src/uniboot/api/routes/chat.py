from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from uniboot.api.deps import CurrentUser, DbSession
from uniboot.api.schemas import ChatRequest
from uniboot.chat.auth import owned_conversation
from uniboot.chat.models import Conversation, Message
from uniboot.core.config import Settings, get_settings
from uniboot.core.exceptions import ProviderError
from uniboot.core.logging import get_logger
from uniboot.db.session import get_session_factory
from uniboot.rag.answer import stream_answer
from uniboot.rag.pipeline import prepare

router = APIRouter(tags=["chat"])
logger = get_logger(__name__)

DEFAULT_TITLE = "محادثة جديدة"


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    session: DbSession,
    user: CurrentUser,
) -> StreamingResponse:
    settings: Settings = get_settings()
    if payload.conversation_id is not None:
        conversation = await owned_conversation(
            session, conversation_id=payload.conversation_id, user=user
        )
    else:
        conversation = Conversation(user_id=user.id, title=DEFAULT_TITLE)
        session.add(conversation)
        await session.flush()

    history_rows = list(
        (
            await session.scalars(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc())
                .limit(12)
            )
        ).all()
    )
    history = [
        {"role": message.role, "content": message.content} for message in reversed(history_rows)
    ]

    user_message = Message(
        conversation_id=conversation.id,
        role="user",
        content=payload.message.strip(),
    )
    session.add(user_message)
    if conversation.title == DEFAULT_TITLE:
        conversation.title = payload.message.strip()[:80]
    await session.commit()

    prepared = await prepare(
        session,
        settings=settings,
        query=payload.message,
        owner_id=user.id,
        history=history,
    )

    conversation_id = conversation.id
    user_message_id = user_message.id

    async def event_stream() -> AsyncIterator[str]:
        yield _sse(
            "meta",
            {
                "conversation_id": str(conversation_id),
                "user_message_id": str(user_message_id),
                "mode": prepared.mode,
                "confidence": prepared.confidence,
            },
        )
        parts: list[str] = []
        error: str | None = None
        try:
            async for token in stream_answer(prepared, settings):
                if not token:
                    continue
                parts.append(token)
                yield _sse("token", {"text": token})
        except ProviderError as exc:
            error = exc.message
            logger.warning("answer provider failed: %s", exc.message)

        text = "".join(parts).strip()
        if not text:
            text = prepared.fallback_text or "لم أجد معلومات مطابقة."
            for start in range(0, len(text), 48):
                yield _sse("token", {"text": text[start : start + 48]})

        citations = list(prepared.citations)
        if error:
            citations.append(
                {
                    "kind": "status",
                    "note": "تعذر توليد صياغة من المزوّد الخارجي؛ هذه إجابة مستخرجة من المصادر.",
                }
            )

        status = "partial" if error else "complete"
        async with get_session_factory()() as persist_session:
            stored = Message(
                conversation_id=conversation_id,
                role="assistant",
                content=text,
                citations=citations or None,
                retrieval_mode=prepared.mode,
                status=status,
            )
            persist_session.add(stored)
            stored_conversation = await persist_session.get(Conversation, conversation_id)
            if stored_conversation is not None:
                stored_conversation.updated_at = datetime.now(UTC)
            await persist_session.commit()
            message_id = stored.id

        yield _sse("citations", {"citations": citations})
        yield _sse("done", {"message_id": str(message_id), "status": status})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
