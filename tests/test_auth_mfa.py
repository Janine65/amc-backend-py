"""Isolated tests for mandatory MFA without a real mail server or Cloudflare."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pyotp
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import create_access_token, decode_access_token, hash_password
from app.dependencies import CurrentUser
from app.models.auth_mfa import AuthMfa
from app.models.user import User
from app.routers import auth


@pytest_asyncio.fixture
async def setup_auth(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncMock]]:
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JWT_SECRET", "test-secret-with-more-than-32-characters")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("NODE_ENV", raising=False)
    mail = AsyncMock()
    monkeypatch.setattr(auth, "send_mail", mail)

    async def verify_turnstile(token: str, *, action: str) -> None:
        if token != "valid" or action != "login":
            raise HTTPException(status_code=400, detail="Invalid Turnstile")

    monkeypatch.setattr(auth, "verify_turnstile", verify_turnstile)
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        execution_options={"schema_translate_map": {"system": None}},
    )
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: User.__table__.create(conn))
        await connection.run_sync(lambda conn: AuthMfa.__table__.create(conn))
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        db.add(
            User(
                id=1,
                name="Test",
                email="test@example.com",
                password=hash_password("test-password"),
                role="user",
                createdAt=datetime.now(UTC),
                updatedAt=datetime.now(UTC),
            )
        )
        await db.commit()

    async def db_override():
        async with sessions() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    app = FastAPI()
    app.include_router(auth.router)
    app.dependency_overrides[get_db] = db_override

    @app.get("/protected")
    async def protected(user: CurrentUser) -> dict[str, int]:
        return {"id": user.id}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, mail
    await engine.dispose()


async def start(client: httpx.AsyncClient) -> dict:
    response = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "test-password", "turnstile_token": "valid"},
    )
    assert response.status_code == 200, response.text
    assert "cookie" not in response.json()
    return response.json()


async def test_enrolment_recovery_replay_and_legacy_token(setup_auth: tuple[httpx.AsyncClient, AsyncMock]) -> None:
    client, mail = setup_auth
    legacy = create_access_token({"userId": 1})
    assert (await client.get("/protected", headers={"Authorization": f"Bearer {legacy}"})).status_code == 401
    assert (await client.post("/auth/token", data={"username": "test@example.com", "password": "test-password"})).status_code == 403

    challenge = await start(client)
    assert challenge["stage"] == "email"
    code = re.search(r"\b\d{8}\b", mail.await_args.kwargs["text"]).group()
    wrong = "1" * 8 if code != "1" * 8 else "2" * 8
    invalid = await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": wrong})
    assert invalid.status_code == 400
    email_verified = await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": code})
    assert email_verified.status_code == 200, email_verified.text
    setup = email_verified.json()
    assert setup["stage"] == "setup"
    assert "cookie" not in setup
    otp = pyotp.TOTP(setup["secret"]).now()
    verified = await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": otp})
    assert verified.status_code == 200, verified.text
    result = verified.json()
    assert len(result["backup_codes"]) == 10
    token = result["cookie"]["accessToken"]
    assert (await client.get("/protected", headers={"Authorization": f"Bearer {token}"})).status_code == 200
    assert (await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": otp})).status_code == 401

    second = await start(client)
    assert second["stage"] == "totp"
    assert (await client.post("/auth/verify", json={"challenge": second["challenge"], "code": otp})).status_code == 400
    backup = result["backup_codes"][0]
    recovered = await client.post("/auth/verify", json={"challenge": second["challenge"], "code": backup})
    assert recovered.status_code == 200
    third = await start(client)
    assert (await client.post("/auth/verify", json={"challenge": third["challenge"], "code": backup})).status_code == 400


async def test_codes_are_throttled_across_challenges(setup_auth: tuple[httpx.AsyncClient, AsyncMock]) -> None:
    client, mail = setup_auth
    challenge = await start(client)
    actual = re.search(r"\b\d{8}\b", mail.await_args.kwargs["text"]).group()
    wrong = "1" * 8 if actual != "1" * 8 else "2" * 8
    for _ in range(5):
        response = await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": wrong})
        assert response.status_code == 400
    assert (await client.post("/auth/verify", json={"challenge": challenge["challenge"], "code": actual})).status_code == 429
    response = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "test-password", "turnstile_token": "valid"},
    )
    assert response.status_code == 429


async def test_turnstile_rejected_before_password_verification(setup_auth: tuple[httpx.AsyncClient, AsyncMock]) -> None:
    client, mail = setup_auth
    response = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "test-password", "turnstile_token": "invalid"},
    )
    assert response.status_code == 400
    response = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "wrong", "turnstile_token": "valid"},
    )
    assert response.status_code == 401
    mail.assert_not_awaited()


@pytest.mark.parametrize("environment", ["development", "test"])
async def test_nonproduction_bypass_does_not_create_production_tokens(
    setup_auth: tuple[httpx.AsyncClient, AsyncMock], monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    client, mail = setup_auth
    monkeypatch.setenv("APP_ENV", environment)
    invalid_turnstile = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "test-password", "turnstile_token": "invalid"},
    )
    assert invalid_turnstile.status_code == 400
    wrong_password = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "wrong", "turnstile_token": "valid"},
    )
    assert wrong_password.status_code == 401
    response = await client.post(
        "/auth/login",
        json={"email": "test@example.com", "password": "test-password", "turnstile_token": "valid"},
    )
    assert response.status_code == 200
    token = response.json()["cookie"]["accessToken"]
    assert decode_access_token(token)["development_login"] is True
    assert (await client.get("/protected", headers={"Authorization": f"Bearer {token}"})).status_code == 200
    refreshed = await client.get("/auth/refreshToken", headers={"Authorization": f"Bearer {token}"})
    assert refreshed.status_code == 200
    token = refreshed.json()["cookie"]["accessToken"]
    assert decode_access_token(token).get("mfa") is None
    mail.assert_not_awaited()
    monkeypatch.setenv("NODE_ENV", "production")
    assert (await client.get("/protected", headers={"Authorization": f"Bearer {token}"})).status_code == 401
    monkeypatch.delenv("NODE_ENV")
    monkeypatch.setenv("APP_ENV", "production")
    assert (await client.get("/protected", headers={"Authorization": f"Bearer {token}"})).status_code == 401


@pytest.mark.parametrize("environment", ["development", "test"])
async def test_production_node_env_cannot_enable_nonproduction_bypass(
    setup_auth: tuple[httpx.AsyncClient, AsyncMock], monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    client, mail = setup_auth
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("NODE_ENV", "production")
    assert (await start(client))["stage"] == "email"
    mail.assert_awaited_once()
