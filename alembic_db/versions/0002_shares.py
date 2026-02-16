"""
Share links schema
Revision ID: 0002_shares
Revises: 0001_assets
Create Date: 2025-02-16 00:00:00
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_shares"
down_revision = "0001_assets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shares",
        sa.Column("shortcode", sa.String(length=8), primary_key=True),
        sa.Column("user_id", sa.String(length=128), nullable=False, server_default="default"),
        sa.Column("workflow_json", sa.Text(), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("preview_path", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.String(length=256), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=False), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("import_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=False), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("required_nodes", sa.Text(), nullable=True),
        sa.Column("required_models", sa.Text(), nullable=True),
    )
    op.create_index("ix_shares_user_id", "shares", ["user_id"])
    op.create_index("ix_shares_created_at", "shares", ["created_at"])
    op.create_index("ix_shares_expires_at", "shares", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_shares_expires_at", table_name="shares")
    op.drop_index("ix_shares_created_at", table_name="shares")
    op.drop_index("ix_shares_user_id", table_name="shares")
    op.drop_table("shares")
