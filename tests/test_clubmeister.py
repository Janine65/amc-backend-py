"""Tests for ``/clubmeister``."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies import get_current_user
from app.routers import clubmeister


def test_recalculation_requires_authentication() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalars.return_value.all.return_value = []
    app = FastAPI()
    app.include_router(clubmeister.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        response = client.get("/clubmeister/calcmeister", params={"jahr": "2026"})
        assert response.status_code == 401
        db.execute.assert_not_awaited()

        app.dependency_overrides[get_current_user] = lambda: object()
        response = client.get("/clubmeister/calcmeister", params={"jahr": "2026"})
        assert response.status_code == 200
        assert response.json()["data"] == []
        assert db.execute.await_count == 2
        db.flush.assert_awaited_once()


def test_overview_public(client: TestClient) -> None:
    response = client.get("/clubmeister/overview")
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_list_requires_auth(client: TestClient) -> None:
    assert client.get("/clubmeister").status_code == 401


def test_find_all(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/clubmeister", headers=auth_headers)
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_byjahr(client: TestClient, auth_headers: dict[str, str], clubjahr: int) -> None:
    response = client.get(
        "/clubmeister/byjahr",
        params={"jahr": str(clubjahr)},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_find_one_unknown(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/clubmeister/99999999", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["data"] is None


def test_update_unknown(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.patch("/clubmeister/99999999", json={"rang": 1}, headers=auth_headers)
    assert response.status_code == 404
