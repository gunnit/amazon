"""Account-scoped receipts for the weekly Vendor Retail inventory report."""
from datetime import date, datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VendorInventoryReportRequest(Base):
    __tablename__ = "vendor_inventory_report_requests"
    __table_args__ = (
        UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_inventory_report"),
        Index("ix_vendor_inventory_due", "status", "poll_after"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    marketplace_id: Mapped[str] = mapped_column(String(50))
    grant_fingerprint: Mapped[str] = mapped_column(String(64))
    report_id: Mapped[str] = mapped_column(String(128))
    distributor_view: Mapped[str] = mapped_column(String(24))
    week_end: Mapped[date]
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    poll_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12), default="pending")
    last_error_code: Mapped[str | None] = mapped_column(String(80))
