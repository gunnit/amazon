"""Preserve the distributor view and published daily Vendor return totals."""
from alembic import op
import sqlalchemy as sa

revision = "046_vendor_return_evidence"
down_revision = "045_vendor_inventory_provenance"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("returns_data", sa.Column("distributor_view", sa.String(24), nullable=True))
    op.add_column("vendor_sales_report_requests", sa.Column("applied_return_totals", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("vendor_sales_report_requests", "applied_return_totals")
    op.drop_column("returns_data", "distributor_view")
