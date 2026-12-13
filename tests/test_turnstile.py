"""Turnstile verification tests without network, database or mail access."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_homepage_db
from app.routers import public
from app.utils.turnstile import SITEVERIFY_URL, verify_turnstile


@pytest.fixture(autouse=True)
def turnstile_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLOUDFLARE_TURNSPIKE_SECRET", "test-secret")
    monkeypatch.setenv("CLOUDFLARE_TURNSPIKE_SITEKEY", "test-site-key")
    monkeypatch.setenv("CLOUDFLARE_LOGIN_SECRET", "login-secret")
    monkeypatch.setenv("CLOUDFLARE_LOGIN_SITEKEY", "login-site-key")
    monkeypatch.setenv("CLOUDFLARE_LOGIN_HOSTNAME", "admin.example.com")


def _mock_siteverify(monkeypatch: pytest.MonkeyPatch, result: httpx.Response | httpx.HTTPError) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    original_client = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(result, httpx.HTTPError):
            raise result
        return result

    monkeypatch.setattr(
        "app.utils.turnstile.httpx.AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    return requests


@pytest.fixture
def contact_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, AsyncMock, AsyncMock]]:
    db = AsyncMock(spec=AsyncSession)
    mail = AsyncMock()
    monkeypatch.setattr(public, "send_mail", mail)
    monkeypatch.setattr(
        public,
        "get_config",
        lambda: SimpleNamespace(
            raw={"JanineFranken": {"email_from": "club@example.com", "smtp_user": "club@example.com"}}
        ),
    )
    app = FastAPI()
    app.include_router(public.router)
    app.dependency_overrides[get_homepage_db] = lambda: db
    with TestClient(app) as client:
        yield client, db, mail


@pytest.mark.parametrize("token", [None, "", "   "])
async def test_missing_token(token: str | None) -> None:
    with pytest.raises(HTTPException) as exc:
        await verify_turnstile(token, action="kontakt")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("action", ["kontakt", "anmeldung"])
async def test_verification_posts_token_and_secret(
    monkeypatch: pytest.MonkeyPatch, action: Literal["kontakt", "anmeldung"]
) -> None:
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": action}))
    await verify_turnstile("test-token", action=action)
    assert len(requests) == 1
    assert str(requests[0].url) == SITEVERIFY_URL
    assert requests[0].method == "POST"
    assert parse_qs(requests[0].content.decode()) == {
        "secret": ["test-secret"],
        "response": ["test-token"],
    }


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"success": False, "error-codes": ["invalid-input-response"]}, 400),
        ({"success": False, "error-codes": ["timeout-or-duplicate"]}, 400),
        ({"success": True, "action": "anmeldung"}, 400),
        ({"success": True}, 400),
        ({"success": False, "error-codes": ["invalid-input-secret"]}, 503),
        ({"success": False, "error-codes": ["internal-error"]}, 503),
        ({"success": "true", "action": "kontakt"}, 503),
        ({"success": True, "action": "kontakt", "error-codes": None}, 503),
        ({"success": False, "error-codes": [{}]}, 503),
        ([], 503),
    ],
)
async def test_rejects_unsuccessful_or_malformed_verification(
    monkeypatch: pytest.MonkeyPatch, payload: object, status: int
) -> None:
    _mock_siteverify(monkeypatch, httpx.Response(200, json=payload))
    with pytest.raises(HTTPException) as exc:
        await verify_turnstile("test-token", action="kontakt")
    assert exc.value.status_code == status


@pytest.mark.parametrize(
    "result",
    [
        httpx.Response(503),
        httpx.Response(200, content=b"not-json"),
        httpx.ReadTimeout("timeout"),
        httpx.ConnectError("unavailable"),
    ],
)
async def test_verification_outage(monkeypatch: pytest.MonkeyPatch, result: httpx.Response | httpx.HTTPError) -> None:
    _mock_siteverify(monkeypatch, result)
    with pytest.raises(HTTPException) as exc:
        await verify_turnstile("test-token", action="kontakt")
    assert exc.value.status_code == 503


async def test_missing_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_TURNSPIKE_SECRET")
    with pytest.raises(HTTPException) as exc:
        await verify_turnstile("test-token", action="kontakt")
    assert exc.value.status_code == 503


@pytest.mark.parametrize(
    ("hostname", "action", "status"),
    [
        ("admin.example.com", "login", None),
        ("other.example.com", "login", 400),
        ("admin.example.com", "kontakt", 400),
    ],
)
async def test_login_turnstile_validates_hostname_and_action(
    monkeypatch: pytest.MonkeyPatch, hostname: str, action: str, status: int | None
) -> None:
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": action, "hostname": hostname}))
    if status is None:
        await verify_turnstile("test-token", action="login")
    else:
        with pytest.raises(HTTPException) as exc:
            await verify_turnstile("test-token", action="login")
        assert exc.value.status_code == status
    assert parse_qs(requests[0].content.decode())["secret"] == ["login-secret"]


@pytest.mark.parametrize(
    ("payload", "diagnostic"),
    [
        ({"success": False, "error-codes": ["timeout-or-duplicate"]}, "error_codes=['timeout-or-duplicate']"),
        ({"success": True, "action": "kontakt", "hostname": "admin.example.com"}, "action_matches=False"),
        ({"success": True, "action": "login", "hostname": "other.example.com"}, "hostname_matches=False"),
    ],
)
async def test_login_rejection_logs_reason_without_tokens(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, payload: dict[str, object], diagnostic: str
) -> None:
    payload["cdata"] = "private-client-data"
    _mock_siteverify(monkeypatch, httpx.Response(200, json=payload))
    with pytest.raises(HTTPException) as exc:
        await verify_turnstile("private-turnstile-token", action="login")
    assert exc.value.status_code == 400
    assert "Turnstile verification rejected" in caplog.text
    assert diagnostic in caplog.text
    assert "private-turnstile-token" not in caplog.text
    assert "private-client-data" not in caplog.text
    assert "login-secret" not in caplog.text


def test_public_configuration_contains_only_site_key(
    contact_client: tuple[TestClient, AsyncMock, AsyncMock],
) -> None:
    client, _, _ = contact_client
    response = client.get("/public/turnstile")
    assert response.status_code == 200
    assert response.json()["data"] == {"site_key": "test-site-key"}
    assert "test-secret" not in response.text


@pytest.mark.parametrize("name", ["CLOUDFLARE_TURNSPIKE_SECRET", "CLOUDFLARE_TURNSPIKE_SITEKEY"])
def test_public_configuration_unavailable(
    monkeypatch: pytest.MonkeyPatch, contact_client: tuple[TestClient, AsyncMock, AsyncMock], name: str
) -> None:
    monkeypatch.delenv(name)
    client, _, _ = contact_client
    assert client.get("/public/turnstile").status_code == 503


@pytest.mark.parametrize(
    ("token", "verification", "status"),
    [
        (None, {"success": True, "action": "kontakt"}, 400),
        ("", {"success": True, "action": "kontakt"}, 400),
        ("x" * 2049, {"success": True, "action": "kontakt"}, 422),
        ("test-token", {"success": False, "error-codes": ["timeout-or-duplicate"]}, 400),
        ("test-token", {"success": True, "action": "anmeldung"}, 400),
        ("test-token", {"success": False, "error-codes": ["internal-error"]}, 503),
        ("x" * 2048, {"success": True, "action": "kontakt"}, 201),
    ],
)
def test_contact_verifies_before_insert_and_mail(
    monkeypatch: pytest.MonkeyPatch,
    contact_client: tuple[TestClient, AsyncMock, AsyncMock],
    token: str | None,
    verification: dict[str, object],
    status: int,
) -> None:
    client, db, mail = contact_client
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json=verification))
    response = client.post(
        "/public/kontakt",
        json={
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "betreff": "Frage",
            "nachricht": "Hallo",
            "turnstile_token": token,
            # A correct arithmetic captcha must not bypass Turnstile.
            "captcha": "2",
            "captcha_token": "old-token",
        },
    )
    assert response.status_code == status, response.text
    if status == 201:
        db.add.assert_called_once()
        db.flush.assert_awaited_once()
        mail.assert_awaited_once()
    else:
        db.add.assert_not_called()
        db.flush.assert_not_awaited()
        mail.assert_not_awaited()
    assert len(requests) == (1 if token and len(token) <= 2048 else 0)


@pytest.mark.parametrize("route", ["kontakt", "anmeldung"])
def test_honeypot_still_discards(
    monkeypatch: pytest.MonkeyPatch, contact_client: tuple[TestClient, AsyncMock, AsyncMock], route: str
) -> None:
    client, db, mail = contact_client
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": "kontakt"}))
    response = client.post(
        f"/public/{route}",
        json={
            "anlassid": 1,
            "name": "Bot",
            "vorname": "Spam",
            "email": "bot@example.com",
            "betreff": "Spam",
            "nachricht": "Spam",
            "website": "https://spam.example.com",
        },
    )
    assert response.status_code == 201
    assert not requests
    db.add.assert_not_called()
    db.get.assert_not_awaited()
    mail.assert_not_awaited()


@pytest.mark.parametrize(
    ("token", "verification", "status"),
    [
        (None, {"success": True, "action": "anmeldung"}, 400),
        ("", {"success": True, "action": "anmeldung"}, 400),
        ("   ", {"success": True, "action": "anmeldung"}, 400),
        ("x" * 2049, {"success": True, "action": "anmeldung"}, 422),
        ("test-token", {"success": False, "error-codes": ["timeout-or-duplicate"]}, 400),
        ("test-token", {"success": True, "action": "kontakt"}, 400),
        ("test-token", {"success": False, "error-codes": ["internal-error"]}, 503),
        ("x" * 2048, {"success": True, "action": "anmeldung"}, 201),
    ],
)
def test_registration_verifies_before_database_and_mail(
    monkeypatch: pytest.MonkeyPatch,
    contact_client: tuple[TestClient, AsyncMock, AsyncMock],
    token: str | None,
    verification: dict[str, object],
    status: int,
) -> None:
    client, db, mail = contact_client
    db.get.return_value = SimpleNamespace(
        status=1, datum=date.today() + timedelta(days=30), istkegeln=False, istmotorrad=False, name="Testanlass"
    )
    db.scalar.return_value = None
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json=verification))
    response = client.post(
        "/public/anmeldung",
        json={
            "anlassid": 1,
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "bemerkung": "Testanmeldung",
            "turnstile_token": token,
        },
    )
    assert response.status_code == status, response.text
    if status == 201:
        db.add.assert_called_once()
        entry = db.add.call_args.args[0]
        assert entry.anlassid == 1
        assert entry.email == "max@example.com"
        assert entry.bemerkung == "Testanmeldung"
        db.flush.assert_awaited_once()
        mail.assert_awaited_once()
    else:
        db.get.assert_not_awaited()
        db.add.assert_not_called()
        db.flush.assert_not_awaited()
        mail.assert_not_awaited()
    assert len(requests) == (1 if token and token.strip() and len(token) <= 2048 else 0)


def test_registration_links_only_matching_address_id(
    monkeypatch: pytest.MonkeyPatch, contact_client: tuple[TestClient, AsyncMock, AsyncMock]
) -> None:
    client, db, mail = contact_client
    db.get.return_value = SimpleNamespace(
        status=1, datum=date.today() + timedelta(days=30), istkegeln=False, istmotorrad=False, name="Testanlass"
    )
    db.scalar.side_effect = [None, 42]
    _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": "anmeldung"}))
    response = client.post(
        "/public/anmeldung",
        json={
            "anlassid": 1,
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "turnstile_token": "test-token",
        },
    )
    assert response.status_code == 201, response.text
    assert db.add.call_args.args[0].adresseid == 42
    for call in db.scalar.await_args_list:
        assert len(call.args[0].selected_columns) == 1
        assert next(iter(call.args[0].selected_columns)).name == "id"
    mail.assert_awaited_once()


@pytest.mark.parametrize(
    ("event_state", "status"),
    [("missing", 404), ("cancelled", 404), ("past", 404), ("kegeln", 400), ("motorrad", 400), ("duplicate", 409)],
)
def test_registration_preserves_event_rules(
    monkeypatch: pytest.MonkeyPatch,
    contact_client: tuple[TestClient, AsyncMock, AsyncMock],
    event_state: str,
    status: int,
) -> None:
    client, db, mail = contact_client
    event = SimpleNamespace(
        status=0 if event_state == "cancelled" else 1,
        datum=date.today() + timedelta(days=-1 if event_state == "past" else 30),
        istkegeln=event_state == "kegeln",
        istmotorrad=event_state == "motorrad",
    )
    db.get.return_value = None if event_state == "missing" else event
    db.scalar.return_value = object() if event_state == "duplicate" else None
    _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": "anmeldung"}))
    response = client.post(
        "/public/anmeldung",
        json={
            "anlassid": 1,
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "turnstile_token": "test-token",
        },
    )
    assert response.status_code == status, response.text
    db.add.assert_not_called()
    mail.assert_not_awaited()


@pytest.mark.parametrize("route", ["kontakt", "anmeldung"])
def test_arithmetic_captcha_cannot_bypass_turnstile(
    monkeypatch: pytest.MonkeyPatch, contact_client: tuple[TestClient, AsyncMock, AsyncMock], route: str
) -> None:
    client, db, mail = contact_client
    requests = _mock_siteverify(monkeypatch, httpx.Response(200, json={"success": True, "action": route}))
    captcha = client.get("/public/captcha").json()["data"]
    a, _, b = captcha["frage"].partition(" + ")
    response = client.post(
        f"/public/{route}",
        json={
            "anlassid": 1,
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "betreff": "Frage",
            "nachricht": "Hallo",
            "captcha": str(int(a) + int(b)),
            "captcha_token": captcha["token"],
        },
    )
    assert response.status_code == 400
    assert not requests
    db.get.assert_not_awaited()
    db.add.assert_not_called()
    mail.assert_not_awaited()


@pytest.mark.parametrize("route", ["kontakt", "anmeldung"])
def test_outage_blocks_both_forms(
    monkeypatch: pytest.MonkeyPatch, contact_client: tuple[TestClient, AsyncMock, AsyncMock], route: str
) -> None:
    client, db, mail = contact_client
    _mock_siteverify(monkeypatch, httpx.Response(503))
    response = client.post(
        f"/public/{route}",
        json={
            "anlassid": 1,
            "name": "Muster",
            "vorname": "Max",
            "email": "max@example.com",
            "betreff": "Frage",
            "nachricht": "Hallo",
            "turnstile_token": "test-token",
        },
    )
    assert response.status_code == 503
    db.get.assert_not_awaited()
    db.add.assert_not_called()
    mail.assert_not_awaited()
