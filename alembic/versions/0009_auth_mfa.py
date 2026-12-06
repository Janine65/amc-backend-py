"""State for mandatory two-factor authentication."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_auth_mfa"
down_revision: str | None = "0008_besucher_statistik"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auth_mfa",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("secret", sa.Text(), nullable=True),
        sa.Column("backup_hashes", sa.JSON(), nullable=False),
        sa.Column("last_step", sa.Integer(), nullable=True),
        sa.Column("challenge_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("challenge_expires", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("challenge_context", sa.String(64), nullable=True),
        sa.Column("challenge_stage", sa.String(20), nullable=True),
        sa.Column("email_code_hash", sa.String(64), nullable=True),
        sa.Column("last_email_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("pending_secret", sa.Text(), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("auth_mfa")
