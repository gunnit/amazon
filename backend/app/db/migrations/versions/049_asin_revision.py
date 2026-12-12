"""Track Seller aggregate corrections without overwriting earlier ASIN evidence."""
from alembic import op
import sqlalchemy as sa

revision = "049_asin_revision"
down_revision = "048_revoked_tokens"
branch_labels = None
depends_on = None


def upgrade():
    # Metadata-only addition on a partitioned table. Do not wait behind a long import.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("sales_data", sa.Column("asin_revision_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE sales_data IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM sales_data WHERE asin_revision_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot discard Seller correction history';
            END IF;
        END
        $$
    """)
    op.drop_column("sales_data", "asin_revision_at")
