"""Sales data model."""
from __future__ import annotations
import uuid
from datetime import datetime, date
from decimal import Decimal
from sqlalchemy import String, Integer, ForeignKey, DateTime, Date, Numeric, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base


class SalesData(Base):
    """Sales data model (time-series)."""
    __tablename__ = "sales_data"
    __table_args__ = (
        UniqueConstraint("account_id", "date", "asin", name="uq_sales_data_account_date_asin"),
    )

    # Composite primary key (id, date) — table is RANGE-partitioned on `date`
    # (migration 023); PostgreSQL requires the partition key in the PK.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("amazon_accounts.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True, nullable=False, index=True)
    asin: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    sku: Mapped[str] = mapped_column(String(100), nullable=True)

    # Metrics
    # Sourcing-only Vendor reports expose shipped metrics but omit ordered metrics.
    units_ordered: Mapped[int | None] = mapped_column(Integer, default=0)
    units_ordered_b2b: Mapped[int | None] = mapped_column(Integer, default=0)
    ordered_product_sales: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=0)
    ordered_product_sales_b2b: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=0)
    total_order_items: Mapped[int | None] = mapped_column(Integer, default=0)

    # Vendor-only sell-through (SOURCING view, matches Vendor Central "Ricavi
    # spediti"); null for sellers and not-yet-resynced rows. Displayed revenue
    # prefers shipped over ordered (see app/services/sales_metrics.py).
    shipped_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=True)
    shipped_units: Mapped[int] = mapped_column(Integer, nullable=True)
    shipped_cogs: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=True)

    # Traffic (from salesAndTrafficByDate / byAsin)
    browser_sessions: Mapped[int] = mapped_column(Integer, default=0)
    mobile_sessions: Mapped[int] = mapped_column(Integer, default=0)
    page_views: Mapped[int] = mapped_column(Integer, default=0)

    # Currency
    currency: Mapped[str] = mapped_column(String(3), default="EUR")

    # Set on the daily aggregate when a complete daily child-ASIN report was imported.
    asin_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last change to a previously published Seller total. Older ASIN detail
    # remains available but cannot prove this day until it is reconciled.
    asin_revision_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    # Relationships
    account: Mapped["AmazonAccount"] = relationship("AmazonAccount", back_populates="sales_data")


from app.models.amazon_account import AmazonAccount


class SellerAsinPeriod(Base):
    """The latest child-ASIN report for a seller and requested date range."""
    __tablename__ = "seller_asin_periods"

    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True)
    start_date: Mapped[date] = mapped_column(Date, primary_key=True)
    end_date: Mapped[date] = mapped_column(Date, primary_key=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSONB)
