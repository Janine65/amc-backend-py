"""Schemas for the ``user`` module."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserBase(BaseModel):
    name: str
    email: EmailStr
    role: str = "user"


class UserCreate(UserBase):
    password: str = Field(..., min_length=6)


class UserUpdate(BaseModel):
    name: str | None = None
    email: EmailStr | None = None
    role: str | None = None
    password: str | None = None


class UserEntity(UserBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    userid: str | None = None
    last_login: datetime | None = None
    createdAt: datetime | None = None
    updatedAt: datetime | None = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    turnstile_token: str = Field(min_length=1, max_length=2048)


class MfaCodeRequest(BaseModel):
    challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    code: str = Field(min_length=1, max_length=64)


class NewPasswordRequest(BaseModel):
    email: EmailStr


class TokenPayload(BaseModel):
    userId: int
