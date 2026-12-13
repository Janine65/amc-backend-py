"""Restrict homepage access to events.

Revision ID: 0014_public_events
Revises: 0013_public_rankings
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014_public_events"
down_revision: str | None = "0013_public_rankings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW website.oeffentliche_agenda WITH (security_barrier = true) AS
        SELECT id, datum, name, beschreibung, istkegeln, istmotorrad, zeit_von, zeit_bis, ort
        FROM verwaltung.anlaesse
        WHERE status = 1 AND nachkegeln IS FALSE AND datum >= (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date
        """
    )
    op.execute(
        """
        CREATE VIEW website.anlass_fuer_anmeldung WITH (security_barrier = true) AS
        SELECT id, datum, name, istkegeln, istmotorrad
        FROM verwaltung.anlaesse
        WHERE status = 1 AND datum >= (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date
        """
    )
    op.execute(
        """
        CREATE FUNCTION website.anlaesse_uebersicht(von date, bis date, heute date)
        RETURNS TABLE (total bigint, zukuenftig bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
        AS $$
            SELECT count(*) FILTER (WHERE datum >= von AND datum < bis),
                   count(*) FILTER (WHERE datum > heute AND datum < bis)
            FROM verwaltung.anlaesse
            WHERE nachkegeln IS FALSE AND istmotorrad IS FALSE
        $$
        """
    )
    op.execute("REVOKE ALL ON website.oeffentliche_agenda, website.anlass_fuer_anmeldung FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION website.anlaesse_uebersicht(date, date, date) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION website.anlaesse_uebersicht(date, date, date)")
    op.execute("DROP VIEW website.anlass_fuer_anmeldung")
    op.execute("DROP VIEW website.oeffentliche_agenda")
