"""Use PostgreSQL EXTRACT in the legacy journal trigger functions.

Revision ID: 0018_journal_extract_year
Revises: 0017_journal_trigger_schema
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018_journal_extract_year"
down_revision: str | None = "0017_journal_trigger_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _update_year_calls(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE
            function_record record;
            definition text;
            updated_definition text;
        BEGIN
            FOR function_record IN
                SELECT p.oid, p.proname
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public'
                  AND p.proname IN ('setJournalNo', 'setYear')
                  AND p.pronargs = 0 AND p.prokind = 'f'
                  AND p.prorettype = 'pg_catalog.trigger'::regtype
            LOOP
                definition := pg_get_functiondef(function_record.oid);
                updated_definition := replace(
                    replace(definition,
                        '{source.format(date="j.date")}', '{target.format(date="j.date")}'),
                    '{source.format(date="NEW.date")}', '{target.format(date="NEW.date")}'
                );
                IF updated_definition = definition THEN
                    IF position('{target.format(date="NEW.date")}' IN definition) = 0 THEN
                        RAISE EXCEPTION 'Unexpected % definition; inspect it before migration',
                            function_record.proname;
                    END IF;
                ELSE
                    EXECUTE updated_definition;
                END IF;
            END LOOP;
        END
        $migration$
        """
    )


def upgrade() -> None:
    _update_year_calls("year({date})", "EXTRACT(YEAR FROM {date})")


def downgrade() -> None:
    _update_year_calls("EXTRACT(YEAR FROM {date})", "year({date})")
