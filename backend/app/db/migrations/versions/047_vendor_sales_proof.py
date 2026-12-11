"""Keep a rejected Sales receipt and the actual day checked on a Vendor grant."""
from alembic import op
import sqlalchemy as sa

revision = "047_vendor_sales_proof"
down_revision = "046_vendor_return_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vendor_reconnect_candidates", sa.Column("rejected_sales_report_id", sa.String(128)))
    op.add_column("vendor_reconnect_candidates", sa.Column("sales_verified_date", sa.Date()))
    # Before this migration, Sales verification always used exactly report_date.
    op.execute("UPDATE vendor_reconnect_candidates SET sales_verified_date = report_date WHERE sales_verified_at IS NOT NULL")


def downgrade():
    op.execute("LOCK TABLE vendor_reconnect_candidates IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM vendor_reconnect_candidates WHERE rejected_sales_report_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot remove Vendor retry evidence while it is in use';
            END IF;
        END
        $$
    """)
    op.drop_column("vendor_reconnect_candidates", "sales_verified_date")
    op.drop_column("vendor_reconnect_candidates", "rejected_sales_report_id")
