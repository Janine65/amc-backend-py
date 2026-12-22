"""WebAuthn credentials and temporary Passkey login challenges."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AuthPasskey(Base):
    __tablename__ = "auth_passkey"
    __table_args__ = {"schema": "system"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("system.user.id", ondelete="CASCADE"), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    createdAt: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updatedAt: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class AuthPasskeyChallenge(Base):
    __tablename__ = "auth_passkey_challenge"
    __table_args__ = {"schema": "system"}

    challenge_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("system.user.id", ondelete="CASCADE"), nullable=True)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    expires: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
