from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status
from sqlalchemy import func, select

from uniboot.api.deps import CurrentUser, DbSession
from uniboot.api.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationRename,
    ConversationSummary,
    MessageResponse,
)
from uniboot.chat.auth import owned_conversation
from uniboot.chat.models import Conversation, Message

router = APIRouter(prefix="/conversations", tags=["conversations"])


async def _summaries(session, conversations: list[Conversation]) -> list[ConversationSummary]:
    if not conversations:
        return []
    ids = [conversation.id for conversation in conversations]
    counts = dict(
        (
            await session.execute(
                select(Message.conversation_id, func.count())
                .where(Message.conversation_id.in_(ids))
                .group_by(Message.conversation_id)
            )
        ).all()
    )
    last_rows = (
        await session.execute(
            select(Message.conversation_id, Message.content)
            .where(Message.conversation_id.in_(ids))
            .order_by(Message.conversation_id, Message.created_at.desc())
            .distinct(Message.conversation_id)
        )
    ).all()
    last = {conversation_id: content for conversation_id, content in last_rows}
    return [
        ConversationSummary(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
            message_count=counts.get(conversation.id, 0),
            last_message=last.get(conversation.id),
        )
        for conversation in conversations
    ]


@router.get("", response_model=list[ConversationSummary])
async def list_conversations(session: DbSession, user: CurrentUser) -> list[ConversationSummary]:
    conversations = list(
        (
            await session.scalars(
                select(Conversation)
                .where(Conversation.user_id == user.id)
                .order_by(Conversation.updated_at.desc())
                .limit(100)
            )
        ).all()
    )
    return await _summaries(session, conversations)


@router.post("", response_model=ConversationSummary, status_code=201)
async def create_conversation(
    payload: ConversationCreate, session: DbSession, user: CurrentUser
) -> ConversationSummary:
    conversation = Conversation(user_id=user.id, title=payload.title or "محادثة جديدة")
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return (await _summaries(session, [conversation]))[0]


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID, session: DbSession, user: CurrentUser
) -> ConversationDetail:
    conversation = await owned_conversation(session, conversation_id=conversation_id, user=user)
    messages = list(
        (
            await session.scalars(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at)
            )
        ).all()
    )
    summary = (await _summaries(session, [conversation]))[0]
    return ConversationDetail(
        **summary.model_dump(),
        messages=[MessageResponse.model_validate(message) for message in messages],
    )


@router.patch("/{conversation_id}", response_model=ConversationSummary)
async def rename_conversation(
    conversation_id: uuid.UUID,
    payload: ConversationRename,
    session: DbSession,
    user: CurrentUser,
) -> ConversationSummary:
    conversation = await owned_conversation(session, conversation_id=conversation_id, user=user)
    conversation.title = payload.title.strip()
    await session.commit()
    # `updated_at` is a server default/onupdate; refresh before serializing it.
    await session.refresh(conversation)
    return (await _summaries(session, [conversation]))[0]


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, session: DbSession, user: CurrentUser
) -> Response:
    conversation = await owned_conversation(session, conversation_id=conversation_id, user=user)
    await session.delete(conversation)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
