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
    views_revision = script.get_revision("0011_public_views")
    assert views_revision is not None
    published_revision = script.get_revision("0012_published_content_views")
    assert published_revision is not None
    rankings_revision = script.get_revision("0013_public_rankings")
    assert rankings_revision is not None
    events_revision = script.get_revision("0014_public_events")
    assert events_revision is not None
    addresses_revision = script.get_revision("0015_public_addresses")
    assert addresses_revision is not None
    reset_revision = script.get_revision("0016_password_reset")
    assert reset_revision is not None

    def run_migration(conn: Connection, module: object, operation: str) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(module, operation)()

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
                await conn.execution_options(schema_translate_map=None)
                await conn.execute(text('ALTER TABLE public."user" DROP COLUMN session_version'))
                await conn.execute(
                    text(
                        "INSERT INTO public.news (titel, text, datum, publiziert) "
                        "VALUES ('Beispiel', 'Inhalt', '2026-01-01', true)"
                    )
                )
                await conn.run_sync(run_migration, migration, "upgrade")
                await conn.run_sync(run_migration, views_revision.module, "upgrade")
                await conn.run_sync(run_migration, published_revision.module, "upgrade")
                await conn.run_sync(run_migration, rankings_revision.module, "upgrade")
                await conn.run_sync(run_migration, events_revision.module, "upgrade")
                await conn.run_sync(run_migration, addresses_revision.module, "upgrade")
                await conn.run_sync(run_migration, reset_revision.module, "upgrade")
                public_grants = await conn.scalar(
                    text(
                        "SELECT count(*) FROM ("
                        "  SELECT acl.grantee FROM pg_class c, "
                        "    LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) acl "
                        "  WHERE c.oid IN ('website.oeffentliche_parameter'::regclass, "
                        "                  'website.oeffentliche_geschaeftsjahre'::regclass, "
                        "                  'website.oeffentliche_news'::regclass, "
                        "                  'website.oeffentliche_berichte'::regclass, "
                        "                  'website.oeffentliche_jahre'::regclass, "
                        "                  'website.oeffentliche_clubmeister'::regclass, "
                        "                  'website.oeffentliche_kegelmeister'::regclass, "
                        "                  'website.clubmeister_uebersicht'::regclass, "
                        "                  'website.kegelmeister_uebersicht'::regclass, "
                        "                  'website.oeffentliche_agenda'::regclass, "
                        "                  'website.anlass_fuer_anmeldung'::regclass) "
                        "  UNION ALL "
                        "  SELECT acl.grantee FROM pg_proc p, "
                        "    LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) acl "
                        "  WHERE p.oid IN ('website.adressen_uebersicht(date)'::regprocedure, "
                        "                  'website.anlaesse_uebersicht(date,date,date)'::regprocedure, "
                        "                  'website.adresse_fuer_anmeldung(text,text,text)'::regprocedure, "
                        "                  'website.adressen_abmelden(text,timestamptz)'::regprocedure, "
                        "                  'website.passwort_reset_anfordern(text,text)'::regprocedure)"
                        ") grants WHERE grantee = 0"
                    )
                )
                assert public_grants == 0
                assert (await conn.execute(text("SELECT * FROM website.adressen_uebersicht('2026-01-01')"))).one() == (
                    0,
                    0,
                    0,
                )
                assert (
                    await conn.execute(
                        text("SELECT * FROM website.anlaesse_uebersicht('2026-01-01', '2027-01-01', '2026-05-01')")
                    )
                ).one() == (0, 0)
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
                await conn.run_sync(run_migration, reset_revision.module, "downgrade")
                await conn.run_sync(run_migration, addresses_revision.module, "downgrade")
                await conn.run_sync(run_migration, events_revision.module, "downgrade")
                await conn.run_sync(run_migration, rankings_revision.module, "downgrade")
                await conn.run_sync(run_migration, published_revision.module, "downgrade")
                await conn.run_sync(run_migration, views_revision.module, "downgrade")
                await conn.run_sync(run_migration, migration, "downgrade")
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
