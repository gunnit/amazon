"""Keep campaign period exports separate from day-level Amazon reports."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "055_campaign_periods"
down_revision = "054_ads_review"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "campaign_period_archives",
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source_sha256", sa.String(64), primary_key=True),
        sa.Column("profile_id", sa.String(100), nullable=False),
        sa.Column("advertiser_hash", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("campaigns", JSONB(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("period_start <= period_end", name="ck_campaign_period_dates"),
        sa.UniqueConstraint("account_id", "profile_id", "period_start", "period_end", name="uq_campaign_period"),
    )


def downgrade():
    op.drop_table("campaign_period_archives")
