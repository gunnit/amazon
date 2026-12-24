"""Keep the first submission time and a separate budget for transient Ads failures."""
from alembic import op
import sqlalchemy as sa

revision = "059_ads_retry_after_5xx"
down_revision = "058_alert_delivery"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Older workers can still enqueue throttles. Their original timestamps are unknown.
    op.add_column("advertising_report_retries", sa.Column("first_attempt_at", sa.DateTime(timezone=True)))
    op.add_column("advertising_report_retries", sa.Column(
        "transient_failures", sa.Integer(), nullable=False, server_default="0",
    ))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_column("advertising_report_retries", "transient_failures")
    op.drop_column("advertising_report_retries", "first_attempt_at")
