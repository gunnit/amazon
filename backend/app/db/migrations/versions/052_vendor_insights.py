"""Cache normalized Vendor traffic, margin and forecast reports by authorization."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "052_vendor_insights"
down_revision = "051_vendor_inventory_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "vendor_insights",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("marketplace_id", sa.String(50), nullable=False),
        sa.Column("grant_fingerprint", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("start_date", sa.Date()),
        sa.Column("end_date", sa.Date()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("report_id", sa.String(128)),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("poll_after", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error", sa.String(80)),
        sa.Column("rows", JSONB(), nullable=False),
        sa.UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_insight_report"),
        sa.CheckConstraint(
            "(kind = 'forecast' AND start_date IS NULL AND end_date IS NULL) OR "
            "(kind IN ('traffic', 'margin') AND start_date IS NOT NULL AND end_date IS NOT NULL "
            "AND end_date - start_date BETWEEN 0 AND 14)",
            name="valid_window",
        ),
        sa.CheckConstraint("status IN ('pending', 'ready', 'error')", name="valid_status"),
    )
    op.create_index("ix_vendor_insight_due", "vendor_insights", ["status", "poll_after"])
    op.create_index("ix_vendor_insight_scope", "vendor_insights", [
        "account_id", "marketplace_id", "grant_fingerprint", "kind", "start_date", "end_date", "requested_at",
    ])


def downgrade():
    op.drop_table("vendor_insights")
