"""One-time password reset link generation."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import is_development
from app.utils.mail import send_mail


def _secret() -> bytes:
    secret = os.environ.get("PASSWORD_RESET_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("PASSWORD_RESET_SECRET must contain at least 32 characters")
    return secret.encode("utf-8")


def _reset_url() -> str:
    url = os.environ.get("PASSWORD_RESET_URL", "").strip()
    parts = urlsplit(url)
    if (
        not parts.hostname
        or not parts.path.endswith("/account/reset-password")
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or (parts.scheme != "https" and not (parts.scheme == "http" and is_development()))
    ):
        raise RuntimeError(
            "PASSWORD_RESET_URL must be an absolute HTTPS URL ending in /account/reset-password "
            "without credentials, query or fragment"
        )
    return url


def token_digest(token: str) -> str:
    return hmac.new(_secret(), token.encode("ascii"), hashlib.sha256).hexdigest()


async def issue_reset_link(db: AsyncSession, email: str) -> None:
    url = _reset_url()
    token = secrets.token_urlsafe(32)
    digest = token_digest(token)
    inserted = await db.scalar(
        text("SELECT website.passwort_reset_anfordern(:email, :digest)"),
        {"email": email, "digest": digest},
    )
    if inserted:
        await db.commit()
        await send_mail(
            to=email,
            subject="AMC: Passwort zurücksetzen",
            text=f"Öffne diesen Link, um dein Passwort zurückzusetzen:\n\n{url}#{token}\n\n"
            "Der Link ist 30 Minuten gültig und kann nur einmal verwendet werden. "
            "Falls du kein neues Passwort angefordert hast, ignoriere diese E-Mail.",
        )
