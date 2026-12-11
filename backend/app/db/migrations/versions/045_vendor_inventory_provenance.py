"""Preserve original readings for historical Vendor quantities without source evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "045_vendor_inventory_provenance"
down_revision = "044_vendor_reconnect"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("inventory_data", sa.Column("vendor_quantity_provenance", JSONB(), nullable=True))


def downgrade():
    op.drop_column("inventory_data", "vendor_quantity_provenance")
