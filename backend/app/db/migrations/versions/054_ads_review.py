"""Scoped, dry-run Sponsored Products inputs, local projection and action log."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "054_ads_review"
down_revision = "053_history_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "ads_reviews",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(50), nullable=False),
        sa.Column("demo", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("scheduled", sa.Boolean(), nullable=False),
        sa.Column("evidence", JSONB()),
        sa.Column("projection", JSONB(), nullable=False),
        sa.UniqueConstraint("account_id", "scope", "campaign_id", name="uq_ads_review_scope"),
    )
    op.create_index("ix_ads_review_scheduled", "ads_reviews", ["scheduled"])
    op.create_table(
        "ads_review_events",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("review_id", sa.UUID(), sa.ForeignKey("ads_reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", sa.UUID()),
        sa.Column("actor", sa.String(255), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("reference", sa.UUID()),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.UniqueConstraint("review_id", "kind", "reference", name="uq_ads_review_effect"),
    )
    op.create_index("ix_ads_review_history", "ads_review_events", ["review_id", "at"])


def downgrade():
    op.drop_table("ads_review_events")
    op.drop_table("ads_reviews")
