"""Verified Seller reporting intervals and provenance of historical imports."""
from alembic import op
import sqlalchemy as sa

revision = "053_history_evidence"
down_revision = "052_vendor_insights"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "history_evidence",
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("source", sa.String(48), primary_key=True),
        sa.Column("start_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("end_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("digest", sa.String(64)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("end_at > start_at", name="positive_interval"),
    )


def downgrade():
    op.drop_table("history_evidence")
