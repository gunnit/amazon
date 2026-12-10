"""Remember accepted Amazon Ads report requests and applied report windows."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "041_ads_report_requests"
down_revision = "040_seller_asin_periods"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "advertising_report_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("account_id", UUID(as_uuid=True), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("profile_id", sa.String(100), nullable=False),
        sa.Column("report_type", sa.String(80), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("report_id", sa.String(128), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("status", sa.String(12), server_default="pending", nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_code", sa.String(80)),
        sa.UniqueConstraint("account_id", "profile_id", "report_id", name="uq_ads_request_provider_id"),
    )
    op.create_index("ix_ads_requests_resume", "advertising_report_requests", ["status", "account_id", "last_checked_at"])
    op.create_index("ix_ads_requests_window", "advertising_report_requests",
                    ["account_id", "profile_id", "report_type", "start_date", "end_date"])


def downgrade():
    op.drop_table("advertising_report_requests")
