"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from uniboot.chat.auth import authenticate
from uniboot.chat.models import User
from uniboot.db.session import get_session_factory


async def get_db() -> AsyncSession:
    async with get_session_factory()() as session:
        yield session


async def get_current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    return await authenticate(session, request)


DbSession = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
