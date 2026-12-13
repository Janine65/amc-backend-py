"""Move existing application tables into domain schemas.

Revision ID: 0010_fachliche_schemas
Revises: 0009_auth_mfa
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_fachliche_schemas"
down_revision: str | None = "0009_auth_mfa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "verwaltung": ("adressen", "anlaesse", "anlass_anmeldungen"),
    "meisterschaft": ("meisterschaft", "clubmeister", "kegelmeister", "jahr_freigabe"),
    "buchhaltung": ("account", "budget", "fiscalyear", "journal", "journal_receipt", "receipt", "kegelkasse"),
    "system": ("user", "sessions", "auth_mfa", "parameter"),
    "website": ("news", "berichte", "kontakte", "besucher_zaehler", "besucher_sitzung", "besucher_seite"),
}


def upgrade() -> None:
    for schema, tables in TABLES.items():
        op.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        for table in tables:
            op.execute(f'ALTER TABLE public."{table}" SET SCHEMA "{schema}"')


def downgrade() -> None:
    for schema, tables in reversed(tuple(TABLES.items())):
        for table in reversed(tables):
            op.execute(f'ALTER TABLE "{schema}"."{table}" SET SCHEMA public')
