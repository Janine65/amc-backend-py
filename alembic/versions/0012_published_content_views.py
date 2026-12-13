"""Expose only published news and reports to the homepage.

Revision ID: 0012_published_content_views
Revises: 0011_public_views
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012_published_content_views"
down_revision: str | None = "0011_public_views"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE VIEW website.oeffentliche_news WITH (security_barrier = true) AS
        SELECT id, titel, text, bild, datum FROM website.news WHERE publiziert IS TRUE
        """
    )
    op.execute(
        """
        CREATE VIEW website.oeffentliche_berichte WITH (security_barrier = true) AS
        SELECT id, titel, text, datei, datum FROM website.berichte WHERE publiziert IS TRUE
        """
    )
    op.execute("REVOKE ALL ON website.oeffentliche_news, website.oeffentliche_berichte FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP VIEW website.oeffentliche_berichte")
    op.execute("DROP VIEW website.oeffentliche_news")
