"""Keep a daily scan checkpoint until the variation pass finishes."""
import sqlalchemy as sa
from alembic import op

revision = "060_catalog_checkpoint"
down_revision = "059_ads_retry_after_5xx"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "catalog_scan_checkpoints",
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("snapshot_date", sa.Date, nullable=False),
    )


def downgrade():
    op.drop_table("catalog_scan_checkpoints")
