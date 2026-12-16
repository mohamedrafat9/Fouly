from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from uniboot.api.deps import CurrentUser, DbSession
from uniboot.api.schemas import RegisterRequest, RegisterResponse, UserResponse
from uniboot.chat.auth import create_user, enforce_registration
from uniboot.core.config import Settings, get_settings
from uniboot.core.exceptions import InvalidRequestError

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/users", response_model=RegisterResponse, status_code=201)
async def register_user(
    payload: RegisterRequest,
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> RegisterResponse:
    enforce_registration(settings)
    try:
        created = await create_user(
            session,
            email=payload.email,
            display_name=payload.display_name,
        )
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc
    await session.commit()
    return RegisterResponse(user=UserResponse.model_validate(created.user), api_key=created.api_key)


@router.get("/me", response_model=UserResponse)
async def me(user: CurrentUser) -> UserResponse:
    return UserResponse.model_validate(user)
