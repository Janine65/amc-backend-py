"""Optional integration checks against a disposable PostgreSQL role-test database."""

import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import httpx
import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException, Request
from pyotp.totp import TOTP
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.adressen import Adressen
from app.models.anlaesse import Anlaesse
from app.models.anlass_anmeldung import AnlassAnmeldung
from app.models.bericht import Bericht
from app.models.clubmeister import Clubmeister
from app.models.fiscalyear import Fiscalyear
from app.models.jahr_freigabe import JahrFreigabe
from app.models.kegelmeister import Kegelmeister
from app.models.news import News
from app.models.parameter import Parameter
from app.routers import adressen, anlaesse, besucher, clubmeister, fiscalyear, kegelmeister, parameter, public
from app.schemas.anlass_anmeldung import AnmeldungPublicCreate
from app.schemas.besucher import BesucherAktivitaet, BesucherAufruf
from app.schemas.kontakt import KontaktPublicCreate
from app.utils.unsubscribe import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "restore", "message"),
    [
        (
            'GRANT SELECT ON system."user" TO amc_homepage',
            'REVOKE SELECT ON system."user" FROM amc_homepage',
            "Homepage role has unexpected access to system.user",
        ),
        (
            "REVOKE INSERT ON website.kontakte FROM amc_homepage",
            "GRANT INSERT ON website.kontakte TO amc_homepage",
            "Homepage role cannot insert into website.kontakte",
        ),
        (
            "REVOKE INSERT ON system.auth_passkey_challenge FROM amc_admin",
            "GRANT INSERT ON system.auth_passkey_challenge TO amc_admin",
            "Admin role cannot write system.auth_passkey_challenge",
        ),
        (
            "REVOKE USAGE ON SEQUENCE system.auth_passkey_id_seq FROM amc_admin",
            "GRANT USAGE ON SEQUENCE system.auth_passkey_id_seq TO amc_admin",
            "Admin role cannot use sequence system.auth_passkey_id_seq",
        ),
    ],
)
async def test_deployment_verification_rejects_incorrect_grants(
    monkeypatch: pytest.MonkeyPatch, change: str, restore: str, message: str
) -> None:
    from scripts import database_roles

    url = os.environ.get("ROLE_TEST_OWNER_URL")
    if not url:
        pytest.skip("ROLE_TEST_OWNER_URL is not configured")
    if make_url(url).database != "amc_roles_test":
        pytest.fail("Role tests require the dedicated amc_roles_test database")
    engine = create_async_engine(url)
    monkeypatch.setattr(database_roles, "get_engine", lambda: engine)
    try:
        await database_roles.run("verify")
        async with engine.begin() as conn:
            await conn.execute(text(change))
        try:
            with pytest.raises(asyncpg.PostgresError, match=message):
                await database_roles.run("verify")
        finally:
            async with engine.begin() as conn:
                await conn.execute(text(restore))
        await database_roles.run("verify")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_passkey_database_permissions() -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    try:
        async with admin_engine.connect() as conn:
            transaction = await conn.begin()
            try:
                user_id = await conn.scalar(
                    text(
                        'INSERT INTO system."user" (name, email, password, role, "createdAt", "updatedAt") '
                        "VALUES ('Passkey test', :email, 'test', 'user', now(), now()) RETURNING id"
                    ),
                    {"email": f"passkey-{uuid4().hex}@example.com"},
                )
                passkey_id = await conn.scalar(
                    text(
                        'INSERT INTO system.auth_passkey (user_id, credential_id, public_key, sign_count, '
                        '"createdAt", "updatedAt") '
                        "VALUES (:user_id, :credential_id, 'key', 0, now(), now()) RETURNING id"
                    ),
                    {"user_id": user_id, "credential_id": uuid4().hex},
                )
                await conn.execute(
                    text(
                        "INSERT INTO system.auth_passkey_challenge (challenge_hash, user_id, purpose, expires) "
                        "VALUES (:challenge, NULL, 'login', now())"
                    ),
                    {"challenge": uuid4().hex},
                )
                await conn.execute(
                    text("UPDATE system.auth_passkey SET sign_count = 1 WHERE id = :id"), {"id": passkey_id}
                )
                assert await conn.scalar(
                    text("SELECT sign_count FROM system.auth_passkey WHERE id = :id"), {"id": passkey_id}
                ) == 1
                await conn.execute(text("DELETE FROM system.auth_passkey WHERE id = :id"), {"id": passkey_id})
            finally:
                await transaction.rollback()

        async with homepage_engine.connect() as conn:
            for table in ("auth_passkey", "auth_passkey_challenge"):
                async with conn.begin_nested() as savepoint:
                    with pytest.raises(DBAPIError, match="permission denied"):
                        await conn.execute(text(f"SELECT * FROM system.{table}"))
                    await savepoint.rollback()
    finally:
        await admin_engine.dispose()
        await homepage_engine.dispose()


@pytest.mark.asyncio
async def test_dual_mode_http_auth_and_password_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import main
    from app.core import database
    from app.core.security import hash_password
    from app.models.auth_mfa import AuthMfa
    from app.models.user import User
    from app.routers import auth, password_reset
    from app.utils import mfa
    from app.utils import password_reset as reset_utils

    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    monkeypatch.setenv("DATABASE_ROLE_MODE", "dual")
    monkeypatch.setenv("HOMEPAGE_DATABASE_URL", homepage_url)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "test-jwt-secret-with-at-least-thirty-two-characters")
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("PASSWORD_RESET_SECRET", "test-reset-secret-with-at-least-thirty-two-characters")
    monkeypatch.setenv("PASSWORD_RESET_URL", "https://example.test/account/reset-password")
    monkeypatch.setattr(auth, "verify_turnstile", AsyncMock())
    monkeypatch.setattr(password_reset, "verify_turnstile", AsyncMock())
    mail = AsyncMock()
    monkeypatch.setattr(reset_utils, "send_mail", mail)

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    monkeypatch.setattr(database, "_session_maker", admin_sessions)
    monkeypatch.setattr(database, "_homepage_session_maker", homepage_sessions)
    selected_roles: list[tuple[str, str]] = []
    session_scope = main.db_session_scope

    @asynccontextmanager
    async def record_session(role):
        async with session_scope(role) as session:
            selected_roles.append((role, await session.scalar(text("SELECT current_user"))))
            yield session

    monkeypatch.setattr(main, "db_session_scope", record_session)
    email = f"dual-{uuid4().hex}@example.com"
    secret = pyotp.random_base32()
    backup = "a" * 32
    user_id = None
    try:
        async with admin_sessions() as db:
            now = datetime.now(UTC)
            account = User(
                name="Dual role test",
                email=email,
                role="user",
                password=hash_password("original-password"),
                createdAt=now,
                updatedAt=now,
            )
            db.add(account)
            await db.flush()
            user_id = account.id
            db.add(AuthMfa(user_id=user_id, secret=mfa.encrypt_secret(secret), backup_hashes=[mfa.digest(backup)]))
            await db.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            response = await client.get("/public/news")
            assert response.status_code == 200
            assert selected_roles[-1] == ("homepage", "amc_homepage")

            response = await client.post(
                "/auth/login", json={"email": email, "password": "original-password", "turnstile_token": "valid"}
            )
            assert response.status_code == 200 and response.json()["stage"] == "totp"
            assert selected_roles[-1] == ("admin", "amc_admin")
            challenge = response.json()["challenge"]
            response = await client.post("/auth/verify", json={"challenge": challenge, "code": TOTP(secret).now()})
            assert response.status_code == 200
            token = response.json()["cookie"]["accessToken"]
            headers = {"Authorization": f"Bearer {token}"}
            assert (await client.get(f"/user/{user_id}", headers=headers)).status_code == 200
            assert selected_roles[-1] == ("admin", "amc_admin")

            response = await client.post(
                "/auth/password-reset/request", json={"email": email, "turnstile_token": "valid"}
            )
            assert response.status_code == 200
            assert selected_roles[-1] == ("homepage", "amc_homepage")
            assert mail.await_args is not None
            match = re.search(r"#([A-Za-z0-9_-]{43})", mail.await_args.kwargs["text"])
            assert match is not None
            response = await client.post(
                "/auth/password-reset/confirm", json={"token": match.group(1), "password": "new-password"}
            )
            assert response.status_code == 200
            assert selected_roles[-1] == ("admin", "amc_admin")
            assert (await client.get(f"/user/{user_id}", headers=headers)).status_code == 401

            response = await client.post(
                "/auth/login", json={"email": email, "password": "new-password", "turnstile_token": "valid"}
            )
            assert response.status_code == 200 and response.json()["stage"] == "totp"
            response = await client.post(
                "/auth/verify", json={"challenge": response.json()["challenge"], "code": backup}
            )
            assert response.status_code == 200
            new_headers = {"Authorization": f"Bearer {response.json()['cookie']['accessToken']}"}
            assert (await client.get(f"/user/{user_id}", headers=new_headers)).status_code == 200
    finally:
        if user_id is not None:
            async with admin_sessions() as db:
                await db.execute(delete(AuthMfa).where(AuthMfa.user_id == user_id))
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_homepage_role_runs_public_operations_and_cannot_read_private_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    event_id = None
    address_ids: list[int] = []
    parameter_id = None
    fiscalyear_id = None
    news_ids: list[int] = []
    report_ids: list[int] = []
    today = date.today()
    try:
        async with admin_sessions() as admin:
            assert await admin.scalar(text("SELECT current_user")) == "amc_admin"
            baseline = (
                await admin.execute(
                    select(
                        func.count().filter(Adressen.austritt >= today),
                        func.count().filter(Adressen.austritt >= today, Adressen.sam_mitglied.is_(True)),
                        func.count().filter(Adressen.austritt >= today, Adressen.sam_mitglied.is_(False)),
                    )
                )
            ).one()
            event = Anlaesse(
                datum=(datetime.now(UTC) + timedelta(days=30)).date(),
                name="Role test",
                longname="Role test",
                status=1,
            )
            now = datetime.now(UTC)
            members = [
                Adressen(
                    name="Test",
                    vorname="Max",
                    adresse="Test",
                    plz=1000,
                    ort="Test",
                    createdAt=now,
                    updatedAt=now,
                    austritt=leaving,
                    sam_mitglied=sam,
                )
                for leaving, sam in (
                    (today + timedelta(days=1), True),
                    (today, False),
                    (today - timedelta(days=1), True),
                    (None, False),
                )
            ]
            param = Parameter(key=f"TEST_{uuid4().hex}", value="sichtbar", createdAt=now, updatedAt=now)
            year = Fiscalyear(name="Rollentest", year=8765, state=1, createdAt=now, updatedAt=now)
            news = [
                News(titel=title, text="News-Inhalt", bild=None, datum=day, publiziert=published)
                for title, day, published in (
                    ("Neue News", date(9001, 1, 1), True),
                    ("Alte News", date(9000, 1, 1), True),
                    ("News Entwurf", date(9002, 1, 1), False),
                )
            ]
            reports = [
                Bericht(titel=title, text="Bericht-Inhalt", datei=None, datum=day, publiziert=published)
                for title, day, published in (
                    ("Neuer Bericht", date(9001, 1, 1), True),
                    ("Alter Bericht", date(9000, 1, 1), True),
                    ("Bericht Entwurf", date(9002, 1, 1), False),
                )
            ]
            admin.add_all([event, *members, param, year, *news, *reports])
            await admin.commit()
            event_id = event.id
            address_ids = [member.id for member in members]
            parameter_id = param.id
            fiscalyear_id = year.id
            news_ids = [item.id for item in news]
            report_ids = [item.id for item in reports]

        monkeypatch.setattr(public, "verify_turnstile", AsyncMock())
        monkeypatch.setattr(public, "send_mail", AsyncMock())
        for router in (anlaesse, clubmeister, kegelmeister):
            monkeypatch.setattr(router, "load_params", AsyncMock(return_value={"CLUBJAHR": "2026"}))
        monkeypatch.setattr(
            public,
            "get_config",
            lambda: SimpleNamespace(
                raw={"JanineFranken": {"smtp_user": "club@example.com", "email_from": "club@example.com"}}
            ),
        )
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
        async with homepage_sessions() as db:
            assert await db.scalar(text("SELECT current_user")) == "amc_homepage"
            news_data = (await public.get_news(db, 20)).data
            report_data = (await public.get_berichte(db, 20)).data
            assert news_data is not None and report_data is not None
            assert [item.model_dump() for item in news_data if item.id in news_ids] == [
                {
                    "id": news_ids[0],
                    "titel": "Neue News",
                    "text": "News-Inhalt",
                    "bild": None,
                    "datum": date(9001, 1, 1),
                },
                {
                    "id": news_ids[1],
                    "titel": "Alte News",
                    "text": "News-Inhalt",
                    "bild": None,
                    "datum": date(9000, 1, 1),
                },
            ]
            assert [item.model_dump() for item in report_data if item.id in report_ids] == [
                {
                    "id": report_ids[0],
                    "titel": "Neuer Bericht",
                    "text": "Bericht-Inhalt",
                    "datei": None,
                    "datum": date(9001, 1, 1),
                },
                {
                    "id": report_ids[1],
                    "titel": "Alter Bericht",
                    "text": "Bericht-Inhalt",
                    "datei": None,
                    "datum": date(9000, 1, 1),
                },
            ]
            limited_news = (await public.get_news(db, 1)).data
            limited_reports = (await public.get_berichte(db, 1)).data
            assert limited_news is not None and [item.id for item in limited_news] == [news_ids[0]]
            assert limited_reports is not None and [item.id for item in limited_reports] == [report_ids[0]]
            assert (await anlaesse.get_overview(db)).data is not None
            assert (await clubmeister.overview(db)).data is not None
            assert (await kegelmeister.overview(db)).data is not None
            overview = (await adressen.get_overview(db)).data
            assert overview is not None
            assert overview == [
                {"label": "Aktive Mitglieder", "value": baseline[0] + 2},
                {"label": "SAM Mitglieder", "value": baseline[1] + 1},
                {"label": "Freimitglieder", "value": baseline[2] + 1},
            ]
            params = (await parameter.find_all(db)).data
            assert params is not None
            actual_param = next(p for p in params if p.id == parameter_id)
            assert actual_param.model_dump() == {
                "id": parameter_id,
                "key": param.key,
                "value": "sichtbar",
                "createdAt": now,
                "updatedAt": now,
            }
            fy = (await fiscalyear.get_by_year(8765, db)).data
            assert fy is not None
            assert fy.model_dump() == {
                "id": fiscalyear_id,
                "name": "Rollentest",
                "state": 1,
                "year": 8765,
                "createdAt": now,
                "updatedAt": now,
            }
            assert (await fiscalyear.get_by_year(8764, db)).data is None
            await public.create_anmeldung(
                request=request,
                body=AnmeldungPublicCreate(
                    anlassid=event_id,
                    name="Test",
                    vorname="Max",
                    email="max@example.com",
                    turnstile_token="test",
                ),
                db=db,
            )
            await public.create_kontakt(
                request=request,
                body=KontaktPublicCreate(
                    name="Test",
                    vorname="Max",
                    email="max@example.com",
                    betreff="Test",
                    nachricht="Test",
                    turnstile_token="test",
                ),
                db=db,
            )
            session_id, page_id = uuid4(), uuid4()
            await besucher.record_page(
                request=request,
                body=BesucherAufruf(session_id=session_id, page_id=page_id, path="/news", user_agent="Mozilla Firefox"),
                db=db,
            )
            await besucher.record_activity(
                request=request,
                body=BesucherAktivitaet(session_id=session_id, page_id=page_id),
                db=db,
            )
            await db.rollback()
            for table in (
                'system."user"',
                "system.auth_mfa",
                "system.parameter",
                "buchhaltung.account",
                "buchhaltung.fiscalyear",
            ):
                with pytest.raises(DBAPIError):
                    await db.execute(text(f"SELECT * FROM {table}"))
                await db.rollback()
            for table in ("website.news", "website.berichte"):
                with pytest.raises(DBAPIError):
                    await db.execute(text(f"SELECT id, titel FROM {table}"))
                await db.rollback()
            with pytest.raises(DBAPIError):
                await db.execute(text('SELECT password FROM system."user"'))
            await db.rollback()
            with pytest.raises(DBAPIError):
                await db.execute(text("SELECT * FROM verwaltung.adressen"))
            await db.rollback()
            with pytest.raises(DBAPIError):
                await db.execute(text("DELETE FROM website.besucher_sitzung"))
            await db.rollback()
    finally:
        if event_id is not None:
            async with admin_sessions() as admin:
                await admin.execute(delete(Anlaesse).where(Anlaesse.id == event_id))
                await admin.execute(delete(Adressen).where(Adressen.id.in_(address_ids)))
                await admin.execute(delete(Parameter).where(Parameter.id == parameter_id))
                await admin.execute(delete(Fiscalyear).where(Fiscalyear.id == fiscalyear_id))
                await admin.execute(delete(News).where(News.id.in_(news_ids)))
                await admin.execute(delete(Bericht).where(Bericht.id.in_(report_ids)))
                await admin.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_homepage_rankings_hide_unreleased_data_and_preserve_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    years = ("8761", "8762", "8763", "8764", "8765")
    member_id = None
    try:
        async with admin_sessions() as admin:
            now = datetime.now(UTC)
            member = Adressen(
                name="Ranking", vorname="Test", adresse="Test", plz=1000, ort="Test", createdAt=now, updatedAt=now
            )
            admin.add(member)
            await admin.flush()
            member_id = member.id
            admin.add_all(
                [
                    JahrFreigabe(jahr=years[0], clubmeister=True, kegelmeister=False),
                    JahrFreigabe(jahr=years[1], clubmeister=False, kegelmeister=True),
                    JahrFreigabe(jahr=years[2], clubmeister=False, kegelmeister=False),
                    JahrFreigabe(jahr=years[4], clubmeister=True, kegelmeister=True),
                ]
            )
            for model, released, other in (
                (Clubmeister, years[0], years[1]),
                (Kegelmeister, years[1], years[0]),
            ):
                for rank, surname, status in (
                    (1, "Muster", True),
                    (2, "", True),
                    (3, None, True),
                    (4, "Geheim", False),
                ):
                    admin.add(
                        model(
                            jahr=released,
                            rang=rank,
                            vorname="Max",
                            nachname=surname,
                            mitgliedid=member_id,
                            punkte=42,
                            anlaesse=2,
                            status=status,
                        )
                    )
                for hidden in (other, years[2], years[3]):
                    admin.add(model(jahr=hidden, rang=1, nachname="Geheim", mitgliedid=member_id, status=True))
            await admin.commit()

        for router in (clubmeister, kegelmeister):
            monkeypatch.setattr(router, "load_params", AsyncMock(return_value={"CLUBJAHR": years[0]}))
        async with homepage_sessions() as db:
            released_years = (await public.get_jahre(db)).data
            assert released_years is not None
            assert [(item.jahr, item.clubmeister, item.kegelmeister) for item in released_years] == [
                (years[4], True, True),
                (years[1], False, True),
                (years[0], True, False),
            ]
            for get_ranking, released, hidden in (
                (public.get_clubmeister, years[0], years[1]),
                (public.get_kegelmeister, years[1], years[0]),
            ):
                ranking = (await get_ranking(released, db)).data
                assert ranking is not None
                assert [item.model_dump() for item in ranking] == [
                    {"rang": 1, "vorname": "Max", "nachname": "M.", "punkte": 42, "anlaesse": 2},
                    {"rang": 2, "vorname": "Max", "nachname": None, "punkte": 42, "anlaesse": 2},
                    {"rang": 3, "vorname": "Max", "nachname": None, "punkte": 42, "anlaesse": 2},
                ]
                for jahr in (hidden, years[2], years[3]):
                    with pytest.raises(HTTPException) as exc:
                        await get_ranking(jahr, db)
                    assert exc.value.status_code == 404
                assert (await get_ranking(years[4], db)).data == []
            assert (await clubmeister.overview(db)).data == [{"label": "Clubmeisterschaft", "value": 4}]
            assert (await kegelmeister.overview(db)).data == [{"label": "Kegelmeisterschaft", "value": 1}]
            for view, hidden in (
                ("website.oeffentliche_clubmeister", years[1]),
                ("website.oeffentliche_kegelmeister", years[0]),
            ):
                for jahr in (hidden, years[2], years[3]):
                    assert await db.scalar(text(f"SELECT count(*) FROM {view} WHERE jahr = :jahr"), {"jahr": jahr}) == 0
            for router in (clubmeister, kegelmeister):
                monkeypatch.setattr(router, "load_params", AsyncMock(return_value={"CLUBJAHR": years[4]}))
                empty_overview = (await router.overview(db)).data
                assert empty_overview is not None and empty_overview[0]["value"] == 0
            for table in (
                "meisterschaft.jahr_freigabe",
                "meisterschaft.clubmeister",
                "meisterschaft.kegelmeister",
            ):
                with pytest.raises(DBAPIError):
                    await db.execute(text(f"SELECT jahr FROM {table}"))
                await db.rollback()
    finally:
        if member_id is not None:
            async with admin_sessions() as admin:
                await admin.execute(delete(Clubmeister).where(Clubmeister.jahr.in_(years)))
                await admin.execute(delete(Kegelmeister).where(Kegelmeister.jahr.in_(years)))
                await admin.execute(delete(JahrFreigabe).where(JahrFreigabe.jahr.in_(years)))
                await admin.execute(delete(Adressen).where(Adressen.id == member_id))
                await admin.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_homepage_event_views_preserve_agenda_registration_and_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    today = datetime.now(UTC).date()
    start, end = date(today.year, 1, 1), date(today.year + 1, 1, 1)
    event_ids: list[int] = []
    try:
        async with admin_sessions() as admin:
            baseline = (
                await admin.execute(
                    select(
                        func.count().filter(Anlaesse.datum >= start, Anlaesse.datum < end),
                        func.count().filter(Anlaesse.datum > today, Anlaesse.datum < end),
                    ).where(Anlaesse.nachkegeln.is_(False), Anlaesse.istmotorrad.is_(False))
                )
            ).one()
            events = [
                Anlaesse(datum=day, name=name, longname=name, status=status, **flags)
                for name, day, status, flags in (
                    ("Heute", today, 1, {}),
                    ("Morgen", today + timedelta(days=1), 1, {}),
                    ("Vergangen", today - timedelta(days=1), 1, {}),
                    ("Entwurf", today + timedelta(days=1), 0, {}),
                    ("Nachkegeln", today + timedelta(days=1), 1, {"nachkegeln": True}),
                    ("Kegeln", today + timedelta(days=1), 1, {"istkegeln": True}),
                    ("Motorrad", today + timedelta(days=1), 1, {"istmotorrad": True}),
                    ("Jahresende", end, 1, {}),
                )
            ]
            admin.add_all(events)
            await admin.commit()
            event_ids = [event.id for event in events]
            expected_total = baseline[0] + sum(
                start <= event.datum < end and not event.nachkegeln and not event.istmotorrad for event in events
            )
            expected_upcoming = baseline[1] + sum(
                today < event.datum < end and not event.nachkegeln and not event.istmotorrad for event in events
            )

        monkeypatch.setattr(anlaesse, "load_params", AsyncMock(return_value={"CLUBJAHR": str(today.year)}))
        monkeypatch.setattr(public, "verify_turnstile", AsyncMock())
        monkeypatch.setattr(public, "send_mail", AsyncMock())
        monkeypatch.setattr(
            public,
            "get_config",
            lambda: SimpleNamespace(raw={"JanineFranken": {"smtp_user": "club@example.com"}}),
        )
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
        async with homepage_sessions() as db:
            agenda = (await public.get_agenda(db)).data
            assert agenda is not None
            own_events = [event for event in agenda if event.id in event_ids]
            assert {event.id for event in own_events} == {
                event_ids[0],
                event_ids[1],
                event_ids[5],
                event_ids[6],
                event_ids[7],
            }
            assert [event.datum for event in own_events] == sorted(event.datum for event in own_events)
            assert next(event for event in own_events if event.id == event_ids[0]).model_dump() == {
                "id": event_ids[0],
                "datum": today,
                "name": "Heute",
                "beschreibung": None,
                "istkegeln": False,
                "istmotorrad": False,
                "zeit_von": None,
                "zeit_bis": None,
                "ort": None,
            }
            assert (await anlaesse.get_overview(db)).data == [
                {"label": "Total Anlässe", "value": expected_total},
                {"label": "Zukünftige Anlässe", "value": expected_upcoming},
            ]
            for index, code in ((2, 404), (3, 404), (5, 400), (6, 400)):
                with pytest.raises(HTTPException) as exc:
                    await public.create_anmeldung(
                        request,
                        AnmeldungPublicCreate(
                            anlassid=event_ids[index],
                            name="Test",
                            vorname="Max",
                            email="max@example.com",
                            turnstile_token="test",
                        ),
                        db,
                    )
                assert exc.value.status_code == code
            registration = await public.create_anmeldung(
                request,
                AnmeldungPublicCreate(
                    anlassid=event_ids[4],
                    name="Test",
                    vorname="Max",
                    email="max@example.com",
                    turnstile_token="test",
                ),
                db,
            )
            assert registration.message == "Anmeldung erhalten"
            await db.rollback()
            for view in ("website.oeffentliche_agenda", "website.anlass_fuer_anmeldung"):
                assert (
                    await db.scalar(
                        text(f"SELECT count(*) FROM {view} WHERE id IN (:past, :draft)"),
                        {"past": event_ids[2], "draft": event_ids[3]},
                    )
                    == 0
                )
            with pytest.raises(DBAPIError):
                await db.execute(text("SELECT id, name FROM verwaltung.anlaesse"))
            await db.rollback()
    finally:
        if event_ids:
            async with admin_sessions() as admin:
                await admin.execute(delete(Anlaesse).where(Anlaesse.id.in_(event_ids)))
                await admin.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_homepage_address_functions_match_and_unsubscribe_without_table_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_url = os.environ.get("ROLE_TEST_ADMIN_URL")
    homepage_url = os.environ.get("ROLE_TEST_HOMEPAGE_URL")
    if not admin_url or not homepage_url:
        pytest.skip("ROLE_TEST_ADMIN_URL and ROLE_TEST_HOMEPAGE_URL are not configured")
    if any(make_url(url).database != "amc_roles_test" for url in (admin_url, homepage_url)):
        pytest.fail("Role tests require the dedicated amc_roles_test database")

    admin_engine = create_async_engine(admin_url)
    homepage_engine = create_async_engine(homepage_url)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    homepage_sessions = async_sessionmaker(homepage_engine, expire_on_commit=False)
    event_id = None
    member_ids: list[int] = []
    try:
        async with admin_sessions() as admin:
            now = datetime.now(UTC)
            members = [
                Adressen(
                    name=name,
                    vorname="Max",
                    email=email,
                    adresse="Test",
                    plz=1000,
                    ort="Test",
                    createdAt=now,
                    updatedAt=now,
                )
                for name, email in (
                    ("Muster", "Max@example.com"),
                    ("Anders", "max@example.com"),
                    ("Andere", "other@example.com"),
                )
            ]
            event = Anlaesse(datum=now.date() + timedelta(days=1), name="Anmeldung", longname="Anmeldung", status=1)
            admin.add_all([*members, event])
            await admin.commit()
            member_ids = [member.id for member in members]
            event_id = event.id

        monkeypatch.setattr(public, "verify_turnstile", AsyncMock())
        monkeypatch.setattr(public, "send_mail", AsyncMock())
        monkeypatch.setattr(
            public,
            "get_config",
            lambda: SimpleNamespace(raw={"JanineFranken": {"smtp_user": "club@example.com"}}),
        )
        monkeypatch.setattr("app.utils.unsubscribe._secret", lambda: "isolated-test-key")
        request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
        async with homepage_sessions() as db:
            assert (
                await db.scalar(
                    text("SELECT website.adresse_fuer_anmeldung(:name, :vorname, :email)"),
                    {"name": "muster", "vorname": "max", "email": "max@example.com"},
                )
                == member_ids[0]
            )
            assert (
                await db.scalar(
                    text("SELECT website.adresse_fuer_anmeldung(:name, :vorname, :email)"),
                    {"name": "muster", "vorname": "wrong", "email": "max@example.com"},
                )
                is None
            )
            await public.create_anmeldung(
                request,
                AnmeldungPublicCreate(
                    anlassid=event_id,
                    name="  MuSTer  ",
                    vorname=" MaX ",
                    email="Max@example.com",
                    turnstile_token="test",
                ),
                db,
            )
            await db.commit()
            async with admin_sessions() as admin:
                assert (
                    await admin.scalar(select(AnlassAnmeldung.adresseid).where(AnlassAnmeldung.anlassid == event_id))
                    == member_ids[0]
                )

            invalid = await adressen.unsubscribe_confirm("max@example.com", "invalid", db)
            assert invalid.status_code == 400
            missing = await adressen.unsubscribe_confirm("missing@example.com", make_token("missing@example.com"), db)
            assert missing.status_code == 200
            async with admin_sessions() as admin:
                assert not any(
                    (
                        await admin.execute(
                            select(Adressen.unsubscribe).where(Adressen.id.in_(member_ids)).order_by(Adressen.id)
                        )
                    ).scalars()
                )
            valid = await adressen.unsubscribe_confirm(" Max@example.com ", make_token("max@example.com"), db)
            assert valid.status_code == 200
            async with admin_sessions() as admin:
                rows = (
                    await admin.execute(
                        select(Adressen.unsubscribe, Adressen.updatedAt)
                        .where(Adressen.id.in_(member_ids))
                        .order_by(Adressen.id)
                    )
                ).all()
                assert [row.unsubscribe for row in rows] == [True, True, False]
                assert rows[0].updatedAt > now and rows[1].updatedAt == rows[0].updatedAt and rows[2].updatedAt == now
            for statement in (
                "SELECT id, name, email FROM verwaltung.adressen",
                'UPDATE verwaltung.adressen SET unsubscribe = true, "updatedAt" = now()',
            ):
                with pytest.raises(DBAPIError):
                    await db.execute(text(statement))
                await db.rollback()
    finally:
        if event_id is not None:
            async with admin_sessions() as admin:
                await admin.execute(delete(Anlaesse).where(Anlaesse.id == event_id))
                await admin.execute(delete(Adressen).where(Adressen.id.in_(member_ids)))
                await admin.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()
