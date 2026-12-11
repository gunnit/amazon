"""Stage scoped Vendor grants and retain verification and activation lineage."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "044_vendor_reconnect"
down_revision = "043_vendor_sales_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "vendor_reconnect_candidates",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            UUID(as_uuid=True),
            sa.ForeignKey("amazon_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("marketplace_id", sa.String(50), nullable=False),
        sa.Column("marketplace_country", sa.String(10), nullable=False),
        sa.Column("requested_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("prior_partner_id", sa.String(100), nullable=False),
        sa.Column("returned_partner_id", sa.String(100), nullable=False),
        sa.Column("incumbent_token_fingerprint", sa.String(64), nullable=False),
        sa.Column("candidate_token_encrypted", sa.Text),
        sa.Column("consent_nonce", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report_date", sa.Date, nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("sales_report_id", sa.String(128)),
        sa.Column("inventory_report_id", sa.String(128)),
        sa.Column("sales_verified_at", sa.DateTime(timezone=True)),
        sa.Column("inventory_verified_at", sa.DateTime(timezone=True)),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("failure_code", sa.String(80)),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("activated_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.UniqueConstraint("consent_nonce", name="uq_vendor_reconnect_consent"),
    )
    op.create_index(
        "ix_vendor_reconnect_queue",
        "vendor_reconnect_candidates",
        ["status", "last_checked_at", "created_at"],
    )
    op.create_index(
        "ix_vendor_reconnect_active_account",
        "vendor_reconnect_candidates",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'verified')"),
    )
    op.create_index(
        "ix_vendor_reconnect_account_history",
        "vendor_reconnect_candidates",
        ["organization_id", "account_id", "created_at"],
    )


    op.add_column("vendor_sales_report_requests", sa.Column("retired_by_candidate_id", UUID(as_uuid=True)))
    op.create_foreign_key("fk_vendor_receipt_retired_by", "vendor_sales_report_requests", "vendor_reconnect_candidates",
                          ["retired_by_candidate_id"], ["id"], deferrable=True, initially="DEFERRED")


def downgrade():
    op.drop_constraint("fk_vendor_receipt_retired_by", "vendor_sales_report_requests", type_="foreignkey")
    op.drop_column("vendor_sales_report_requests", "retired_by_candidate_id")
    op.drop_table("vendor_reconnect_candidates")
