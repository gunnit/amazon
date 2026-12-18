"""Keep unavailable Amazon Ads attribution windows distinct from measured zero."""
from alembic import op

revision = "056_ads_native_windows"
down_revision = "055_campaign_periods"
branch_labels = None
depends_on = None

_CAMPAIGN = tuple(f"attributed_{metric}_{window}d" for metric in ("sales", "units_ordered")
                  for window in (1, 7, 14, 30))
_BREAKDOWN = ("attributed_sales_7d", "attributed_units_ordered_7d")


def _alter(table, columns, *changes):
    clauses = ", ".join(f"ALTER COLUMN {column} {change}" for column in columns for change in changes)
    op.execute(f"ALTER TABLE {table} {clauses}")


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Campaign windows are already nullable in 002. Remove the old implicit
    # zeroes for new inserts without rewriting any historical measurements.
    _alter("advertising_metrics", _CAMPAIGN, "DROP DEFAULT")
    _alter("advertising_metrics_by_asin", _BREAKDOWN, "DROP NOT NULL", "DROP DEFAULT")
    _alter("advertising_keyword_metrics", _BREAKDOWN, "DROP NOT NULL")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    # PostgreSQL rejects SET NOT NULL if native-only rows exist. Do not
    # silently turn unreported attribution into fabricated zeroes on rollback.
    _alter("advertising_keyword_metrics", _BREAKDOWN, "SET NOT NULL")
    _alter("advertising_metrics_by_asin", _BREAKDOWN, "SET NOT NULL", "SET DEFAULT 0")
    _alter("advertising_metrics", _CAMPAIGN, "SET DEFAULT 0")
