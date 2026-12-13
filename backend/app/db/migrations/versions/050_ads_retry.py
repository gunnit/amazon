"""Keep daily Ads requests that were throttled before a provider ID was issued."""
from alembic import op
import sqlalchemy as sa

revision = "050_ads_retry"
down_revision = "049_asin_revision"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "advertising_report_retries",
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("profile_id", sa.String(100), primary_key=True),
        sa.Column("report_type", sa.String(80), primary_key=True),
        sa.Column("start_date", sa.Date(), primary_key=True),
        sa.Column("end_date", sa.Date(), primary_key=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )


def downgrade():
    op.drop_table("advertising_report_retries")
