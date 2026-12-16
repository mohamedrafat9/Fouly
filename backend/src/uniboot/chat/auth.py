"""API-key authentication and per-user access helpers."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.chat.models import Conversation, User
from uniboot.core.config import Settings
from uniboot.core.exceptions import ForbiddenError, NotFoundError, UnauthorizedError

API_KEY_PREFIX = "ub_"


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


@dataclass
class CreatedUser:
    user: User
    api_key: str


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    display_name: str | None = None,
    api_key: str | None = None,
) -> CreatedUser:
    normalized = email.strip().lower()
    if not normalized or "@" not in normalized:
        raise ValueError("a valid email is required")
    if await session.scalar(select(User).where(User.email == normalized)):
        raise ValueError("a user with this email already exists")
    raw_key = api_key or f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    user = User(
        email=normalized,
        display_name=display_name,
        api_key_hash=hash_api_key(raw_key),
    )
    session.add(user)
    await session.flush()
    return CreatedUser(user=user, api_key=raw_key)


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip()
    return token or None


async def authenticate(session: AsyncSession, request: Request) -> User:
    token = _bearer_token(request)
    if not token:
        raise UnauthorizedError("provide an API key as `Authorization: Bearer <key>`")
    user = await session.scalar(select(User).where(User.api_key_hash == hash_api_key(token)))
    if user is None or not user.is_active:
        raise UnauthorizedError("invalid or inactive API key")
    return user


async def owned_conversation(
    session: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    user: User,
) -> Conversation:
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None:
        raise NotFoundError("conversation not found")
    if conversation.user_id != user.id:
        # Do not reveal that another user's conversation exists.
        raise ForbiddenError("you do not have access to this conversation")
    return conversation


def enforce_registration(settings: Settings) -> None:
    if not settings.allow_registration:
        raise ForbiddenError("self-registration is disabled")
