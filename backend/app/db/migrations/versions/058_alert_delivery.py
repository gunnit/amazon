"""Archive rules and retain individual delivery outcomes on historical alerts."""
from alembic import op

revision = "058_alert_delivery"
down_revision = "057_ads_history_batches"
branch_labels = None
depends_on = None


def upgrade():
    # Both are nullable so earlier application processes can continue inserting.
    op.execute("ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ")
    op.execute("ALTER TABLE alerts ADD COLUMN IF NOT EXISTS delivery_state JSONB")


def downgrade():
    # Old builds ignore these nullable columns. Keep historical delivery state
    # and archival timestamps intact across a rollback and subsequent upgrade.
    pass
