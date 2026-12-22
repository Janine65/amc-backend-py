"""Migration checks against a dedicated disposable PostgreSQL database."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base


@pytest.mark.asyncio
async def test_offline_migration_accepts_url_encoded_password() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "0009_auth_mfa:head",
        "--sql",
        cwd=Path(__file__).resolve().parent.parent,
        env={
            **os.environ,
            "DATABASE_URL": "postgresql+asyncpg://migration:p%40ss%25word@invalid.example/amc_schema_migration_test",
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode()
    assert b"0019_auth_passkey" in stdout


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
    trigger_revision = script.get_revision("0017_journal_trigger_schema")
    assert trigger_revision is not None
    extract_revision = script.get_revision("0018_journal_extract_year")
    assert extract_revision is not None
    passkey_revision = script.get_revision("0019_auth_passkey")
    assert passkey_revision is not None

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
                legacy_tables = [
                    table
                    for table in Base.metadata.sorted_tables
                    if table.name not in ("auth_passkey", "auth_passkey_challenge")
                ]
                await translated.run_sync(lambda connection: Base.metadata.create_all(connection, tables=legacy_tables))
                await conn.execution_options(schema_translate_map=None)
                await conn.execute(text('ALTER TABLE public."user" DROP COLUMN session_version'))
                await conn.run_sync(run_migration, trigger_revision.module, "upgrade")
                await conn.run_sync(run_migration, extract_revision.module, "upgrade")
                await conn.execute(
                    text(
                        "CREATE FUNCTION public.year(date) RETURNS integer LANGUAGE sql IMMUTABLE "
                        "AS $$ SELECT EXTRACT(YEAR FROM $1)::integer $$"
                    )
                )
                await conn.execute(
                    text(
                        'CREATE FUNCTION public."setJournalNo"() RETURNS trigger LANGUAGE plpgsql AS $$ '
                        "DECLARE new_journalno integer; BEGIN IF NEW.journalno IS NULL THEN "
                        "SELECT max(journalno) INTO new_journalno FROM public.journal j "
                        "WHERE year(j.date) = year(NEW.date); NEW.journalno = new_journalno + 1; "
                        "END IF; RETURN NEW; END $$"
                    )
                )
                await conn.execute(
                    text(
                        "CREATE TRIGGER journal_journalno BEFORE INSERT ON public.journal "
                        'FOR EACH ROW EXECUTE FUNCTION public."setJournalNo"()'
                    )
                )
                await conn.execute(
                    text(
                        'CREATE FUNCTION public."setYear"() RETURNS trigger LANGUAGE plpgsql AS $$ '
                        'BEGIN NEW."year" = year(NEW.date); RETURN NEW; END $$'
                    )
                )
                await conn.execute(
                    text(
                        "CREATE TRIGGER journal_year BEFORE INSERT OR UPDATE ON public.journal "
                        'FOR EACH ROW EXECUTE FUNCTION public."setYear"()'
                    )
                )
                await conn.execute(text("INSERT INTO public.fiscalyear (year) VALUES (2026), (2027)"))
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
                await conn.run_sync(run_migration, passkey_revision.module, "upgrade")
                await conn.execute(text("INSERT INTO buchhaltung.journal (date, journalno) VALUES ('2026-01-01', 41)"))
                async with conn.begin_nested() as failed_insert:
                    with pytest.raises(ProgrammingError, match='relation "public.journal" does not exist'):
                        await conn.execute(text("INSERT INTO buchhaltung.journal (date) VALUES ('2026-01-02')"))
                    await failed_insert.rollback()
                await conn.run_sync(run_migration, trigger_revision.module, "upgrade")
                assert (
                    await conn.scalar(
                        text("INSERT INTO buchhaltung.journal (date) VALUES ('2026-01-02') RETURNING journalno")
                    )
                    == 42
                )
                async with conn.begin_nested() as unexpected_definition:
                    await conn.execute(
                        text(
                            'CREATE OR REPLACE FUNCTION public."setJournalNo"() RETURNS trigger '
                            "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$"
                        )
                    )
                    with pytest.raises(DBAPIError, match="Unexpected setJournalNo definition"):
                        await conn.run_sync(run_migration, trigger_revision.module, "upgrade")
                    await unexpected_definition.rollback()
                await conn.execute(text("SET LOCAL search_path = pg_catalog"))
                async with conn.begin_nested() as missing_helper:
                    with pytest.raises(ProgrammingError, match="function year\\(date\\) does not exist"):
                        await conn.execute(text("INSERT INTO buchhaltung.journal (date) VALUES ('2026-01-03')"))
                    await missing_helper.rollback()
                await conn.run_sync(run_migration, extract_revision.module, "upgrade")
                assert (
                    await conn.execute(
                        text("INSERT INTO buchhaltung.journal (date) VALUES ('2026-01-03') RETURNING journalno, year")
                    )
                ).one() == (43, 2026)
                assert (
                    await conn.scalar(
                        text("UPDATE buchhaltung.journal SET date = '2027-01-03' WHERE journalno = 43 RETURNING year")
                    )
                    == 2027
                )
                await conn.execute(text('SET LOCAL search_path = "$user", public'))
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
                await conn.run_sync(run_migration, extract_revision.module, "downgrade")
                await conn.run_sync(run_migration, trigger_revision.module, "downgrade")
                await conn.run_sync(run_migration, reset_revision.module, "downgrade")
                await conn.run_sync(run_migration, addresses_revision.module, "downgrade")
                await conn.run_sync(run_migration, events_revision.module, "downgrade")
                await conn.run_sync(run_migration, rankings_revision.module, "downgrade")
                await conn.run_sync(run_migration, published_revision.module, "downgrade")
                await conn.run_sync(run_migration, views_revision.module, "downgrade")
                await conn.run_sync(run_migration, migration, "downgrade")
                assert (
                    await conn.scalar(
                        text("INSERT INTO public.journal (date) VALUES ('2026-01-03') RETURNING journalno")
                    )
                    == 43
                )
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
