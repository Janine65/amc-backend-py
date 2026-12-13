"""Migration checks against a dedicated disposable PostgreSQL database."""

import os
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base


@pytest.mark.asyncio
async def test_schema_migration_preserves_data_sequences_and_foreign_keys() -> None:
    url = os.environ.get("SCHEMA_MIGRATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SCHEMA_MIGRATION_TEST_DATABASE_URL is not configured")
    if make_url(url).database != "amc_schema_migration_test":
        pytest.fail("Schema migration tests require the dedicated amc_schema_migration_test database")

    engine = create_async_engine(url)
    script = ScriptDirectory(str(Path(__file__).resolve().parent.parent / "alembic"))
    revision = script.get_revision("0010_fachliche_schemas")
    assert revision is not None
    migration = revision.module

    def run_migration(conn: Connection, operation: str) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(migration, operation)()

    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                occupied = await conn.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_namespace "
                        "WHERE nspname IN ('verwaltung', 'meisterschaft', 'buchhaltung', 'system', 'website')) "
                        "OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f'))"
                    )
                )
                if occupied:
                    pytest.fail("Schema migration tests require an empty dedicated database")
                translated = await conn.execution_options(
                    schema_translate_map={
                        "verwaltung": None,
                        "meisterschaft": None,
                        "buchhaltung": None,
                        "system": None,
                        "website": None,
                    }
                )
                await translated.run_sync(Base.metadata.create_all)
                await conn.execute(
                    text(
                        "INSERT INTO public.news (titel, text, datum, publiziert) "
                        "VALUES ('Beispiel', 'Inhalt', '2026-01-01', true)"
                    )
                )
                await conn.run_sync(run_migration, "upgrade")
                row = (await conn.execute(text("SELECT id, titel FROM website.news WHERE titel = 'Beispiel'"))).one()
                assert row.id == 1
                next_id = await conn.scalar(
                    text(
                        "INSERT INTO website.news (titel, text, datum, publiziert) "
                        "VALUES ('Weitere', 'Inhalt', '2026-01-02', true) RETURNING id"
                    )
                )
                assert next_id == 2
                targets = set(
                    (
                        await conn.execute(
                            text(
                                "SELECT confrelid::regclass::text FROM pg_constraint "
                                "WHERE conrelid = 'meisterschaft.meisterschaft'::regclass AND contype = 'f'"
                            )
                        )
                    ).scalars()
                )
                assert targets == {"verwaltung.adressen", "verwaltung.anlaesse"}
                await conn.run_sync(run_migration, "downgrade")
                assert await conn.scalar(text("SELECT count(*) FROM public.news")) == 2
                assert (
                    await conn.scalar(
                        text(
                            "INSERT INTO public.news (titel, text, datum, publiziert) "
                            "VALUES ('Zurueck', 'Inhalt', '2026-01-03', true) RETURNING id"
                        )
                    )
                    == 3
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
