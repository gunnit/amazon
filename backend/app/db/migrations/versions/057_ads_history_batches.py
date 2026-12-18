"""Keep the reporting queue independent of daily metrics and API process lifetime."""
import sqlalchemy as sa
from alembic import op

revision = "057_ads_history_batches"
down_revision = "056_ads_native_windows"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ads_history_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("members", sa.JSON(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("report_id", sa.String(96), unique=True),
        sa.Column("scope_digest", sa.String(64)),
        sa.Column("requested_at", sa.DateTime(timezone=True)),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(64)),
        sa.Column("imported", sa.Integer(), nullable=False),
    )
    op.create_index("ix_ads_history_due", "ads_history_batches", ["status", "next_check_at"])


def downgrade():
    op.drop_table("ads_history_batches")
