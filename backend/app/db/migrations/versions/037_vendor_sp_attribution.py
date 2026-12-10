"""Keep vendor Sponsored Products conversions at their 14-day attribution window."""
from alembic import op
import sqlalchemy as sa

revision = "037_vendor_sp_attribution"
down_revision = "036_campaign_drilldown"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("advertising_metrics", sa.Column("attributed_orders_14d", sa.Integer(), nullable=True))
    for table in ("advertising_metrics_by_asin", "advertising_keyword_metrics"):
        op.add_column(table, sa.Column("attributed_sales_14d", sa.Numeric(10, 2), nullable=True))
        op.add_column(table, sa.Column("attributed_units_ordered_14d", sa.Integer(), nullable=True))
        op.add_column(table, sa.Column("attributed_orders_14d", sa.Integer(), nullable=True))


def downgrade() -> None:
    for table in ("advertising_metrics_by_asin", "advertising_keyword_metrics"):
        op.drop_column(table, "attributed_sales_14d")
        op.drop_column(table, "attributed_units_ordered_14d")
        op.drop_column(table, "attributed_orders_14d")
    op.drop_column("advertising_metrics", "attributed_orders_14d")
