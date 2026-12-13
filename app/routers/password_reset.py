"""Public, email-confirmed password reset."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_homepage_db
from app.core.ratelimit import limiter
from app.core.security import hash_password
from app.models.user import User
from app.schemas.ret_data import RetData
from app.utils.password_reset import issue_reset_link, token_digest
from app.utils.turnstile import verify_turnstile

router = APIRouter(prefix="/auth/password-reset", tags=["auth"])


class ResetRequest(BaseModel):
    email: EmailStr
    turnstile_token: str = Field(min_length=1, max_length=2048)


class ResetConfirm(BaseModel):
    token: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    password: str = Field(min_length=8, max_length=72)

    @field_validator("password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        if any(char.isspace() for char in value) or len(value.encode("utf-8")) > 72:
            raise ValueError("Das Passwort darf keine Leerzeichen enthalten und höchstens 72 UTF-8-Bytes lang sein.")
        return value


@router.post("/request", response_model=RetData[None])
@limiter.limit("3/minute")
async def request_reset(
    request: Request,
    response: Response,
    body: ResetRequest,
    db: Annotated[AsyncSession, Depends(get_homepage_db)],
) -> RetData[None]:
    response.headers["Cache-Control"] = "no-store"
    await verify_turnstile(body.turnstile_token, action="login")
    await issue_reset_link(db, str(body.email))
    return RetData(data=None, message="Falls ein Konto existiert, wurde ein Link versendet.")


@router.post("/confirm", response_model=RetData[None])
@limiter.limit("10/minute")
async def confirm_reset(
    request: Request,
    response: Response,
    body: ResetConfirm,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RetData[None]:
    response.headers["Cache-Control"] = "no-store"
    digest = token_digest(body.token)
    user_id = await db.scalar(
        text("SELECT user_id FROM system.password_reset WHERE token_hash = :digest"), {"digest": digest}
    )
    if user_id is None:
        raise HTTPException(status_code=400, detail="Der Link ist ungültig oder abgelaufen.")
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
    valid = await db.scalar(
        text("SELECT user_id FROM system.password_reset WHERE token_hash = :digest AND expires_at > now() FOR UPDATE"),
        {"digest": digest},
    )
    if user is None or valid is None:
        raise HTTPException(status_code=400, detail="Der Link ist ungültig oder abgelaufen.")
    user.password = hash_password(body.password)
    user.updatedAt = datetime.now(UTC)
    user.session_version += 1
    await db.execute(text("DELETE FROM system.password_reset WHERE user_id = :user_id"), {"user_id": user.id})
    await db.flush()
    return RetData(data=None, message="Passwort geändert. Bitte erneut anmelden.")
