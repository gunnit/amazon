"""Preserve Amazon search terms separately for each reported department."""
from alembic import op
import sqlalchemy as sa

revision = "042_brand_search_departments"
down_revision = "041_ads_report_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("UPDATE brand_search_terms SET department = '' WHERE department IS NULL")
    op.alter_column("brand_search_terms", "department", nullable=False, server_default="")
    op.drop_constraint("uq_brand_search_terms_account_week_term", "brand_search_terms")
    op.create_unique_constraint("uq_brand_search_terms_department_term", "brand_search_terms",
                                ["account_id", "week_start", "department", "search_term"])


def downgrade():
    # Create the old constraint first. PostgreSQL rejects the downgrade if two
    # real departments share a term, preserving every observed source record.
    op.create_unique_constraint("uq_brand_search_terms_account_week_term", "brand_search_terms",
                                ["account_id", "week_start", "search_term"])
    op.drop_constraint("uq_brand_search_terms_department_term", "brand_search_terms")
    op.alter_column("brand_search_terms", "department", nullable=True, server_default=None)
