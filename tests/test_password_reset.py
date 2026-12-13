"""Password reset checks against a disposable PostgreSQL role-test database."""

import asyncio
import os
import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import get_db, get_homepage_db
from app.core.security import create_access_token, hash_password, verify_password
from app.dependencies import CurrentUser
from app.models.auth_mfa import AuthMfa
from app.models.user import User
from app.routers import password_reset, user
from app.utils import password_reset as reset_utils


@pytest.mark.asyncio
async def test_reset_link_is_not_sent_if_commit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PASSWORD_RESET_SECRET", "test-secret-with-at-least-thirty-two-characters")
    monkeypatch.setenv("PASSWORD_RESET_URL", "https://example.test/account/reset-password")
    mail = AsyncMock()
    monkeypatch.setattr(reset_utils, "send_mail", mail)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = True
    db.commit.side_effect = RuntimeError("commit failed")
    with pytest.raises(RuntimeError, match="commit failed"):
        await reset_utils.issue_reset_link(db, "user@example.test")
    mail.assert_not_awaited()


@pytest.mark.asyncio
async def test_reset_link_is_single_use_and_revokes_existing_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    monkeypatch.setenv("PASSWORD_RESET_SECRET", "isolated-test-secret-with-at-least-32-characters")
    monkeypatch.setenv("PASSWORD_RESET_URL", "https://example.test/account/reset-password")
    monkeypatch.setenv("JWT_SECRET", "isolated-jwt-secret-with-at-least-32-characters")
    monkeypatch.setenv("APP_ENV", "production")
    mail = AsyncMock()
    monkeypatch.setattr(reset_utils, "send_mail", mail)

    def last_token() -> str:
        assert mail.await_args is not None
        match = re.search(r"#([A-Za-z0-9_-]{43})", mail.await_args.kwargs["text"])
        assert match is not None
        return match.group(1)

    async def verify_turnstile(token: str, *, action: str) -> None:
        if token != "valid" or action != "login":
            raise HTTPException(status_code=400, detail="Invalid Turnstile")

    monkeypatch.setattr(password_reset, "verify_turnstile", verify_turnstile)
    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    email = f"reset-{uuid4().hex}@example.com"
    user_id = None
    try:
        async with admin_sessions() as db:
            now = datetime.now(UTC)
            account = User(
                name="Reset test",
                email=email,
                role="user",
                password=hash_password("original-pass"),
                createdAt=now,
                updatedAt=now,
            )
            db.add(account)
            await db.flush()
            user_id = account.id
            db.add(AuthMfa(user_id=user_id, secret="existing-mfa", backup_hashes=[], failed_attempts=0))
            await db.commit()

        async def admin_override():
            async with admin_sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        async def homepage_override():
            async with homepage_sessions() as db:
                try:
                    yield db
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        app = FastAPI()
        app.include_router(password_reset.router)
        app.include_router(user.router)
        app.dependency_overrides[get_db] = admin_override
        app.dependency_overrides[get_homepage_db] = homepage_override

        @app.get("/protected")
        async def protected(current: CurrentUser) -> dict[str, int]:
            return {"id": current.id}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            legacy = create_access_token({"userId": user_id, "mfa": True})
            headers = {"Authorization": f"Bearer {legacy}"}
            assert (await client.get("/protected", headers=headers)).status_code == 200
            assert (await client.get(f"/user/newpass/{email}")).status_code == 410
            assert (
                await client.post("/auth/password-reset/request", json={"email": email, "turnstile_token": "bad"})
            ).status_code == 400
            mail.assert_not_awaited()

            async def request_link(target: str) -> httpx.Response:
                return await client.post(
                    "/auth/password-reset/request", json={"email": target, "turnstile_token": "valid"}
                )

            first = await request_link(email)
            assert first.status_code == 200
            assert first.headers["cache-control"] == "no-store"
            original_response = first.json()
            token = last_token()
            unknown = await request_link(f"missing-{uuid4().hex}@example.com")
            assert unknown.json() == original_response
            assert mail.await_count == 1
            async with homepage_sessions() as db:
                for sql in ('SELECT email FROM system."user"', "SELECT * FROM system.password_reset"):
                    with pytest.raises(DBAPIError):
                        await db.execute(text(sql))
                    await db.rollback()
                await db.execute(
                    text("SELECT website.passwort_reset_anfordern(:email, :digest)"),
                    {"email": email, "digest": "0" * 64},
                )
                await db.commit()
            forged = await client.post(
                "/auth/password-reset/confirm", json={"token": "a" * 43, "password": "valid-pass"}
            )
            assert forged.status_code == 400
            assert (await client.get("/protected", headers=headers)).status_code == 200

            async with admin_sessions() as db:
                await db.execute(
                    text(
                        "UPDATE system.password_reset SET expires_at = now() - interval '1 second' WHERE token_hash = :digest"
                    ),
                    {"digest": reset_utils.token_digest(token)},
                )
                await db.commit()
            expired = await client.post(
                "/auth/password-reset/confirm", json={"token": token, "password": "new-password"}
            )
            assert expired.status_code == 400
            assert (await client.get("/protected", headers=headers)).status_code == 200

            assert (await request_link(email)).status_code == 200
            token = last_token()
            assert (await request_link(email)).status_code == 200
            other_token = last_token()
            invalid_password = await client.post(
                "/auth/password-reset/confirm", json={"token": token, "password": "x" * 73}
            )
            assert invalid_password.status_code == 422
            results = await asyncio.gather(
                *[
                    client.post("/auth/password-reset/confirm", json={"token": token, "password": "new-password"})
                    for _ in range(2)
                ]
            )
            assert sorted(result.status_code for result in results) == [200, 400]
            assert (await client.get("/protected", headers=headers)).status_code == 401
            assert (
                await client.post(
                    "/auth/password-reset/confirm", json={"token": other_token, "password": "new-password"}
                )
            ).status_code == 400
            new_token = create_access_token({"userId": user_id, "mfa": True, "session_version": 1})
            new_headers = {"Authorization": f"Bearer {new_token}"}
            assert (await client.get("/protected", headers=new_headers)).status_code == 200
            assert (await client.post(f"/user/{user_id}/password-reset")).status_code == 401
            admin_reset = await client.post(f"/user/{user_id}/password-reset", headers=new_headers)
            assert admin_reset.status_code == 200
            assert (await client.get("/protected", headers=new_headers)).status_code == 200
            async with admin_sessions() as db:
                result = await db.scalar(select(User).where(User.id == user_id))
                assert result is not None and verify_password("new-password", result.password)
                assert result.session_version == 1
                mfa = await db.get(AuthMfa, user_id)
                assert mfa is not None and mfa.secret == "existing-mfa"
    finally:
        if user_id is not None:
            async with admin_sessions() as db:
                await db.execute(delete(AuthMfa).where(AuthMfa.user_id == user_id))
                await db.execute(text("DELETE FROM system.password_reset WHERE user_id = :id"), {"id": user_id})
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()
