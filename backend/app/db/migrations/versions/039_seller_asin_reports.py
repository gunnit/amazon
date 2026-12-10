"""Track days with a complete Seller Central child-ASIN report."""
from alembic import op
import sqlalchemy as sa

revision = "039_seller_asin_reports"
down_revision = "038_helium10_refresh_grants"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sales_data", sa.Column("asin_report_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("sales_data", "asin_report_at")
