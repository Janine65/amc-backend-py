"""Add WebAuthn Passkey credentials and challenges."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0019_auth_passkey"
down_revision: str | None = "0018_journal_extract_year"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auth_passkey",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("system.user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("credential_id", sa.String(512), unique=True, nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("createdAt", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updatedAt", sa.TIMESTAMP(timezone=True), nullable=False),
        schema="system",
    )
    op.create_table(
        "auth_passkey_challenge",
        sa.Column("challenge_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("system.user.id", ondelete="CASCADE"), nullable=True),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("expires", sa.TIMESTAMP(timezone=True), nullable=False),
        schema="system",
    )


def downgrade() -> None:
    op.drop_table("auth_passkey_challenge", schema="system")
    op.drop_table("auth_passkey", schema="system")
