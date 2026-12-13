"""Add one-time password reset tokens and session revocation.

Revision ID: 0016_password_reset
Revises: 0015_public_addresses
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016_password_reset"
down_revision: str | None = "0015_public_addresses"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user", sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"), schema="system"
    )
    op.create_table(
        "password_reset",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("system.user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        schema="system",
    )
    op.create_index("ix_password_reset_user_id", "password_reset", ["user_id"], schema="system")
    op.execute(
        """
        CREATE FUNCTION website.passwort_reset_anfordern(such_email text, token_digest text)
        RETURNS boolean
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
        AS $$
            WITH angelegt AS (
                INSERT INTO system.password_reset (token_hash, user_id, expires_at)
                SELECT token_digest, u.id, now() + interval '30 minutes'
                FROM system."user" u WHERE u.email = such_email
                RETURNING 1
            )
            SELECT EXISTS (SELECT 1 FROM angelegt)
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION website.passwort_reset_anfordern(text, text) FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP FUNCTION website.passwort_reset_anfordern(text, text)")
    op.drop_index("ix_password_reset_user_id", table_name="password_reset", schema="system")
    op.drop_table("password_reset", schema="system")
    op.drop_column("user", "session_version", schema="system")
