"""Optional integration checks against a disposable PostgreSQL role-test database."""

import os
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.adressen import Adressen
from app.models.anlaesse import Anlaesse
from app.models.bericht import Bericht
from app.models.fiscalyear import Fiscalyear
from app.models.news import News
from app.models.parameter import Parameter
from app.routers import adressen, anlaesse, besucher, clubmeister, fiscalyear, kegelmeister, parameter, public
from app.schemas.anlass_anmeldung import AnmeldungPublicCreate
from app.schemas.besucher import BesucherAktivitaet, BesucherAufruf
from app.schemas.kontakt import KontaktPublicCreate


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
