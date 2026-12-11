"""Preserve the distributor view and published daily Vendor return totals."""
from alembic import op
import sqlalchemy as sa

revision = "046_vendor_return_evidence"
down_revision = "045_vendor_inventory_provenance"
branch_labels = None
depends_on = None

EVENT_KEY = """
    account_id, return_date, COALESCE(amazon_order_id, ''), COALESCE(asin, ''),
    COALESCE(sku, ''), COALESCE(reason, ''), COALESCE(disposition, ''),
    COALESCE(detailed_disposition, '')
"""
INDEX_NAME = "uq_returns_data_account_event"


def upgrade():
    op.add_column("returns_data", sa.Column("distributor_view", sa.String(24), nullable=True))
    op.add_column("vendor_sales_report_requests", sa.Column("applied_return_totals", sa.JSON(), nullable=True))
    op.drop_index(INDEX_NAME, table_name="returns_data")
    op.execute(f"CREATE UNIQUE INDEX {INDEX_NAME} ON returns_data ({EVENT_KEY}, COALESCE(distributor_view, ''))")


def downgrade():
    op.execute("LOCK TABLE returns_data IN ACCESS EXCLUSIVE MODE")
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM returns_data GROUP BY {EVENT_KEY} HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'Cannot downgrade: matching return events from different distributor views exist';
            END IF;
        END
        $$
    """)
    op.drop_index(INDEX_NAME, table_name="returns_data")
    op.execute(f"CREATE UNIQUE INDEX {INDEX_NAME} ON returns_data ({EVENT_KEY})")
    op.drop_column("vendor_sales_report_requests", "applied_return_totals")
    op.drop_column("returns_data", "distributor_view")
