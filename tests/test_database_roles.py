"""Optional integration checks against a disposable PostgreSQL role-test database."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Request
from sqlalchemy import delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.anlaesse import Anlaesse
from app.routers import anlaesse, besucher, clubmeister, kegelmeister, public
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
    try:
        async with admin_sessions() as admin:
            assert await admin.scalar(text("SELECT current_user")) == "amc_admin"
            event = Anlaesse(
                datum=(datetime.now(UTC) + timedelta(days=30)).date(),
                name="Role test",
                longname="Role test",
                status=1,
            )
            admin.add(event)
            await admin.commit()
            event_id = event.id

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
            assert (await anlaesse.get_overview(db)).data is not None
            assert (await clubmeister.overview(db)).data is not None
            assert (await kegelmeister.overview(db)).data is not None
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
            for table in ('system."user"', "system.auth_mfa", "buchhaltung.account"):
                with pytest.raises(DBAPIError):
                    await db.execute(text(f"SELECT * FROM {table}"))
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
                await admin.commit()
        await homepage_engine.dispose()
        await admin_engine.dispose()
