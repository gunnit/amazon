"""Persist revocations on installations with or without a Redis cache."""
from alembic import op
import sqlalchemy as sa

revision = "048_revoked_tokens"
down_revision = "047_vendor_sales_proof"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "revoked_tokens",
        sa.Column("jti", sa.String(128), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_revoked_tokens_expires_at", "revoked_tokens", ["expires_at"])


def downgrade():
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM revoked_tokens WHERE expires_at > now()) THEN
                RAISE EXCEPTION 'Cannot remove unexpired token revocations';
            END IF;
        END
        $$;
    """)
    op.drop_table("revoked_tokens")
