"""Persist accepted Vendor Sales reports until their account-scoped documents are available."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "043_vendor_sales_requests"
down_revision = "042_brand_search_departments"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "vendor_sales_report_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("account_id", UUID(as_uuid=True), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("marketplace_id", sa.String(32), nullable=False),
        sa.Column("report_id", sa.String(128), nullable=False),
        sa.Column("distributor_view", sa.String(24), nullable=False),
        sa.Column("report_period", sa.String(8), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False), sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("poll_lease_until", sa.DateTime(timezone=True)),
        sa.Column("last_error_code", sa.String(80)),
        sa.Column("sourcing_only", sa.Boolean(), nullable=False),
        sa.Column("applied_dates", sa.JSON(), nullable=False),
        sa.Column("applied_returns", sa.JSON(), nullable=False),
        sa.UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_sales_provider_report"),
    )
    op.create_index("ix_vendor_sales_resume", "vendor_sales_report_requests", ["status", "account_id", "last_checked_at"])
    op.create_index("ix_vendor_sales_window", "vendor_sales_report_requests",
                    ["account_id", "marketplace_id", "distributor_view", "start_date", "end_date"])


def downgrade():
    op.drop_table("vendor_sales_report_requests")
