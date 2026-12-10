"""Persist rotated Helium 10 OAuth credentials across app restarts."""
from alembic import op
import sqlalchemy as sa

revision = "038_helium10_refresh_grants"
down_revision = "037_vendor_sp_attribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helium10_refresh_grants",
        sa.Column("grant_id", sa.String(64), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), unique=True),
        sa.Column("client_id", sa.Text(), nullable=True),
        sa.Column("token_encrypted", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("helium10_refresh_grants")
