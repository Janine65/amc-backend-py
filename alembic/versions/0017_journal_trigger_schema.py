"""Update the legacy journal numbering trigger after the schema move.

Revision ID: 0017_journal_trigger_schema
Revises: 0016_password_reset
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017_journal_trigger_schema"
down_revision: str | None = "0016_password_reset"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _update_reference(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE
            definition text;
            updated_definition text;
        BEGIN
            SELECT pg_get_functiondef(p.oid) INTO definition
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND p.proname = 'setJournalNo'
              AND p.pronargs = 0 AND p.prokind = 'f'
              AND p.prorettype = 'pg_catalog.trigger'::regtype;
            IF definition IS NULL THEN
                RETURN;
            END IF;
            updated_definition := replace(
                replace(definition, '{source}."journal"', '{target}."journal"'),
                '{source}.journal', '{target}.journal'
            );
            IF updated_definition = definition THEN
                IF position('{target}.journal' IN definition) = 0
                   AND position('{target}."journal"' IN definition) = 0 THEN
                    RAISE EXCEPTION 'Unexpected setJournalNo definition; inspect it before migration';
                END IF;
                RETURN;
            END IF;
            EXECUTE updated_definition;
        END
        $migration$
        """
    )


def upgrade() -> None:
    _update_reference("public", "buchhaltung")


def downgrade() -> None:
    _update_reference("buchhaltung", "public")
