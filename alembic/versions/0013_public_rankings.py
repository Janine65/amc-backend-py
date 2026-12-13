"""Restrict homepage access to published and anonymized rankings.

Revision ID: 0013_public_rankings
Revises: 0012_published_content_views
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013_public_rankings"
down_revision: str | None = "0012_published_content_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW website.oeffentliche_jahre WITH (security_barrier = true) AS
        SELECT jahr, clubmeister, kegelmeister FROM meisterschaft.jahr_freigabe
        WHERE clubmeister IS TRUE OR kegelmeister IS TRUE
        """
    )
    for kind in ("clubmeister", "kegelmeister"):
        op.execute(
            f"""
            CREATE VIEW website.oeffentliche_{kind} WITH (security_barrier = true) AS
            SELECT r.jahr, r.rang, r.vorname,
                   CASE WHEN r.nachname IS NULL OR r.nachname = '' THEN NULL
                        ELSE left(r.nachname, 1) || '.' END AS nachname,
                   r.punkte, r.anlaesse
            FROM meisterschaft.{kind} r
            JOIN meisterschaft.jahr_freigabe f ON f.jahr = r.jahr
            WHERE f.{kind} IS TRUE AND r.status IS TRUE
            """
        )
        op.execute(
            f"""
            CREATE VIEW website.{kind}_uebersicht WITH (security_barrier = true) AS
            SELECT jahr, count(*) AS anzahl FROM meisterschaft.{kind} GROUP BY jahr
            """
        )
    op.execute(
        "REVOKE ALL ON website.oeffentliche_jahre, website.oeffentliche_clubmeister, "
        "website.oeffentliche_kegelmeister, website.clubmeister_uebersicht, "
        "website.kegelmeister_uebersicht FROM PUBLIC"
    )


def downgrade() -> None:
    op.execute("DROP VIEW website.kegelmeister_uebersicht")
    op.execute("DROP VIEW website.oeffentliche_kegelmeister")
    op.execute("DROP VIEW website.clubmeister_uebersicht")
    op.execute("DROP VIEW website.oeffentliche_clubmeister")
    op.execute("DROP VIEW website.oeffentliche_jahre")
