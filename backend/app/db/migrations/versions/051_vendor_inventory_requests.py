"""Keep accepted weekly Vendor inventory requests independent from daily sales."""
from alembic import op
import sqlalchemy as sa

revision = "051_vendor_inventory_requests"
down_revision = "050_ads_retry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "vendor_inventory_report_requests",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("marketplace_id", sa.String(50), nullable=False),
        sa.Column("grant_fingerprint", sa.String(64), nullable=False),
        sa.Column("report_id", sa.String(128), nullable=False),
        sa.Column("distributor_view", sa.String(24), nullable=False),
        sa.Column("week_end", sa.Date(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("poll_after", sa.DateTime(timezone=True)),
        sa.Column("provider_created_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("last_error_code", sa.String(80)),
        sa.UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_inventory_report"),
    )
    op.create_index("ix_vendor_inventory_due", "vendor_inventory_report_requests", ["status", "poll_after"])


def downgrade():
    op.drop_table("vendor_inventory_report_requests")
