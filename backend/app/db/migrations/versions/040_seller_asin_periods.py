"""Keep Amazon's child-ASIN metrics at the reporting interval they describe."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "040_seller_asin_periods"
down_revision = "039_seller_asin_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("seller_asin_periods",
        sa.Column("account_id", UUID(as_uuid=True), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("start_date", sa.Date(), primary_key=True),
        sa.Column("end_date", sa.Date(), primary_key=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("seller_asin_periods")
