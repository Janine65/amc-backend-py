"""SQLAlchemy 2.0 async engine + session factory."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_config
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_session_maker: async_sessionmaker[AsyncSession] | None = None
_homepage_engine: AsyncEngine | None = None
_homepage_session_maker: async_sessionmaker[AsyncSession] | None = None


def _split_schema(url: str) -> tuple[str, str | None]:
    """Strip Prisma-style ``?schema=...`` from a DB URL.

    Returns the cleaned URL and the extracted schema (or ``None``).
    asyncpg's ``connect()`` does not accept a ``schema`` kwarg, so we move it
    into ``server_settings.search_path`` instead.
    """
    parts = urlsplit(url)
    if not parts.query:
        return url, None
    params = parse_qsl(parts.query, keep_blank_values=True)
    if not any(key == "schema" for key, _ in params):
        return url, None
    schema: str | None = None
    remaining: list[tuple[str, str]] = []
    for key, value in params:
        if key == "schema":
            schema = value or None
        else:
            remaining.append((key, value))
    new_query = urlencode(remaining)
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))
    if not parts.netloc and url.startswith(f"{parts.scheme}:///"):
        cleaned = cleaned.replace(f"{parts.scheme}:/", f"{parts.scheme}:///", 1)
    return cleaned, schema


def _build_engine(url: str) -> AsyncEngine:
    url, schema = _split_schema(url)
    connect_args: dict[str, object] = {}
    if schema:
        connect_args["server_settings"] = {"search_path": schema}
    return create_async_engine(
        url,
        echo=False,
        pool_pre_ping=True,
        future=True,
        connect_args=connect_args,
    )


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = _build_engine(get_config().database_url)
    return _engine


def _get_session_maker() -> async_sessionmaker[AsyncSession]:
    global _session_maker
    if _session_maker is None:
        _session_maker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _session_maker


def async_session_maker() -> AsyncSession:  # type: ignore[override]
    """Return a fresh ``AsyncSession`` (used as ``async with`` outside of requests)."""
    return _get_session_maker()()


def _get_homepage_session_maker() -> async_sessionmaker[AsyncSession]:
    global _homepage_engine, _homepage_session_maker
    if _homepage_session_maker is None:
        url = os.environ.get("HOMEPAGE_DATABASE_URL")
        if not url:
            raise RuntimeError("HOMEPAGE_DATABASE_URL is required in dual database role mode")
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+asyncpg://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        _homepage_engine = _build_engine(url)
        _homepage_session_maker = async_sessionmaker(_homepage_engine, expire_on_commit=False)
    return _homepage_session_maker


def database_role_mode() -> Literal["single", "dual"]:
    mode = os.environ.get("DATABASE_ROLE_MODE", "single")
    if mode not in ("single", "dual"):
        raise RuntimeError("DATABASE_ROLE_MODE must be 'single' or 'dual'")
    if mode == "dual" and not os.environ.get("HOMEPAGE_DATABASE_URL"):
        raise RuntimeError("HOMEPAGE_DATABASE_URL is required in dual database role mode")
    return mode


@asynccontextmanager
async def db_session_scope(role: Literal["admin", "homepage"] = "admin") -> AsyncGenerator[AsyncSession]:
    """Open a session, commit on success, rollback on error. Used by middleware."""
    factory = (
        _get_homepage_session_maker() if role == "homepage" and database_role_mode() == "dual" else _get_session_maker()
    )
    async with factory() as session:
        try:
            yield session
        except Exception:
            logger.exception("DB session rollback (exception)")
            await session.rollback()
            raise


async def _request_session(request: Request, role: Literal["admin", "homepage"]) -> AsyncSession:
    open_session = getattr(request.state, "open_db_session", None)
    if open_session is None:
        raise RuntimeError("DB session not initialised — is DBSessionMiddleware installed?")
    return await open_session(role)


async def get_db(request: Request) -> AsyncSession:
    """Return the request-scoped administrative session."""
    return await _request_session(request, "admin")


async def get_homepage_db(request: Request) -> AsyncSession:
    """Return the request-scoped homepage session."""
    return await _request_session(request, "homepage")
