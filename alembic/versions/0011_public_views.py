"""Expose the existing public administrative summaries through limited views.

Revision ID: 0011_public_views
Revises: 0010_fachliche_schemas
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_public_views"
down_revision: str | None = "0010_fachliche_schemas"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW website.oeffentliche_parameter WITH (security_barrier = true) AS
        SELECT id, key, value, "createdAt", "updatedAt" FROM system.parameter
        """
    )
    op.execute(
        """
        CREATE VIEW website.oeffentliche_geschaeftsjahre WITH (security_barrier = true) AS
        SELECT id, name, state, year, "createdAt", "updatedAt" FROM buchhaltung.fiscalyear
        """
    )
    op.execute(
        """
        CREATE FUNCTION website.adressen_uebersicht(stichtag date)
        RETURNS TABLE (aktiv bigint, sam bigint, nosam bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $$
            SELECT count(*) FILTER (WHERE austritt >= stichtag),
                   count(*) FILTER (WHERE austritt >= stichtag AND sam_mitglied IS TRUE),
                   count(*) FILTER (WHERE austritt >= stichtag AND sam_mitglied IS FALSE)
            FROM verwaltung.adressen
        $$
        """
    )
    op.execute("REVOKE ALL ON website.oeffentliche_parameter, website.oeffentliche_geschaeftsjahre FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION website.adressen_uebersicht(date) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION website.adressen_uebersicht(date)")
    op.execute("DROP VIEW website.oeffentliche_geschaeftsjahre")
    op.execute("DROP VIEW website.oeffentliche_parameter")
