"""Restrict homepage access to address operations.

Revision ID: 0015_public_addresses
Revises: 0014_public_events
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_public_addresses"
down_revision: str | None = "0014_public_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION website.adresse_fuer_anmeldung(such_name text, such_vorname text, such_email text)
        RETURNS integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $$
            SELECT a.id FROM verwaltung.adressen a
            WHERE lower(a.name) = such_name
              AND lower(a.vorname) = such_vorname
              AND lower(a.email) = such_email
            LIMIT 1
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION website.adressen_abmelden(such_email text, zeitpunkt timestamptz)
        RETURNS bigint
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
        AS $$
            WITH geaendert AS (
                UPDATE verwaltung.adressen
                SET unsubscribe = true, "updatedAt" = zeitpunkt
                WHERE lower(email) = such_email
                RETURNING id
            )
            SELECT count(*) FROM geaendert
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION website.adresse_fuer_anmeldung(text, text, text) FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION website.adressen_abmelden(text, timestamptz) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION website.adressen_abmelden(text, timestamptz)")
    op.execute("DROP FUNCTION website.adresse_fuer_anmeldung(text, text, text)")
