"""Tests for ``/kegelmeister``."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.dependencies import get_current_user
from app.models.adressen import Adressen
from app.models.anlaesse import Anlaesse
from app.models.meisterschaft import Meisterschaft
from app.routers import kegelmeister


@pytest.mark.parametrize(
    ("clubjahr", "remaining_events", "expected_points", "expected_strikes"),
    [
        ("2025", 0, [0, 120, 120], [[True, True], [False] * 3, [False, False, False, True]]),
        ("2025", 1, [90, 120, 150], [[False] * 2, [False] * 3, [False] * 4]),
        ("2026", 0, [90, 120, 150], [[False] * 2, [False] * 3, [False] * 4]),
    ],
)
def test_calc_meister_minimum_results(
    monkeypatch: pytest.MonkeyPatch,
    clubjahr: str,
    remaining_events: int,
    expected_points: list[int],
    expected_strikes: list[list[bool]],
) -> None:
    db = AsyncMock(spec=AsyncSession)
    addresses = [Adressen(id=i, name=f"Member {i}", vorname="Test") for i in range(1, 4)]
    results = [
        [Meisterschaft(total_kegel=score, streichresultat=False) for score in [50, 40, 30, 30][:count]]
        for count in (2, 3, 4)
    ]
    address_result = MagicMock()
    address_result.scalars.return_value.all.return_value = addresses
    member_results = []
    for member_results_list in results:
        result = MagicMock()
        result.all.return_value = [(row, Anlaesse(nachkegeln=False)) for row in member_results_list]
        member_results.append(result)
    db.execute.side_effect = [MagicMock(), MagicMock(), address_result, *member_results]
    db.scalar.return_value = remaining_events
    monkeypatch.setattr(
        kegelmeister, "load_params", AsyncMock(return_value={"CLUBJAHR": clubjahr, "ANZAHL_KEGEL": "3"})
    )
    app = FastAPI()
    app.include_router(kegelmeister.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: object()

    with TestClient(app) as test_client:
        response = test_client.get("/kegelmeister/calcmeister", params={"jahr": "2025"})

    assert response.status_code == 200, response.text
    data = {row["mitgliedid"]: row for row in response.json()["data"]}
    assert [data[i]["punkte"] for i in range(1, 4)] == expected_points
    assert [[row.streichresultat for row in member] for member in results] == expected_strikes
    assert {call.args[0].mitgliedid: call.args[0].punkte for call in db.add.call_args_list} == {
        i: expected_points[i - 1] for i in range(1, 4)
    }
    db.flush.assert_awaited_once()


def test_overview_public(client: TestClient) -> None:
    response = client.get("/kegelmeister/overview")
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_list_requires_auth(client: TestClient) -> None:
    assert client.get("/kegelmeister").status_code == 401


def test_find_all(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/kegelmeister", headers=auth_headers)
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_byjahr(client: TestClient, auth_headers: dict[str, str], clubjahr: int) -> None:
    response = client.get(
        "/kegelmeister/byjahr",
        params={"jahr": str(clubjahr)},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    assert isinstance(response.json()["data"], list)


def test_find_one_unknown(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.get("/kegelmeister/99999999", headers=auth_headers)
    assert response.status_code in (200, 404)


def test_update_unknown(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.patch("/kegelmeister/99999999", json={"rang": 1}, headers=auth_headers)
    assert response.status_code == 404
