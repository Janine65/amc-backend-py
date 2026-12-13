"""State for the mandatory second authentication factor."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AuthMfa(Base):
    __tablename__ = "auth_mfa"
    __table_args__ = {"schema": "system"}

    user_id: Mapped[int] = mapped_column(ForeignKey("system.user.id", ondelete="CASCADE"), primary_key=True)
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    backup_hashes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    challenge_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    challenge_expires: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    challenge_context: Mapped[str | None] = mapped_column(String(64), nullable=True)
    challenge_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email_code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_email_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    pending_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
