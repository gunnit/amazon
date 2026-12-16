"""Receipts for on-demand Amazon Vendor reports, scoped to a specific authorization."""
from datetime import date, datetime
import uuid

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VendorInsight(Base):
    __tablename__ = "vendor_insights"
    __table_args__ = (
        UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_insight_report"),
        CheckConstraint(
            "(kind = 'forecast' AND start_date IS NULL AND end_date IS NULL) OR "
            "(kind IN ('traffic', 'margin') AND start_date IS NOT NULL AND end_date IS NOT NULL "
            "AND end_date - start_date BETWEEN 0 AND 14)",
            name="valid_window",
        ),
        CheckConstraint("status IN ('pending', 'ready', 'error')", name="valid_status"),
        Index("ix_vendor_insight_due", "status", "poll_after"),
        Index("ix_vendor_insight_scope", "account_id", "marketplace_id", "grant_fingerprint", "kind",
              "start_date", "end_date", "requested_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    marketplace_id: Mapped[str] = mapped_column(String(50))
    grant_fingerprint: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(12))
    start_date: Mapped[date | None]
    end_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(String(12))
    report_id: Mapped[str | None] = mapped_column(String(128))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    poll_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(80))
    rows: Mapped[list[dict]] = mapped_column(JSONB, default=list)
