"""Accepted SP-API Vendor Sales documents, including their applied account-days."""
import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, JSON, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


RETURN_EVIDENCE_STATUS = "returns_only"
RETURN_REPLAY_STATUS = "return_retry"
RETURN_EVIDENCE_STATUSES = (RETURN_EVIDENCE_STATUS, RETURN_REPLAY_STATUS)
PENDING_SALES_STATUSES = ("pending", RETURN_REPLAY_STATUS)


class VendorSalesReportRequest(Base):
    __tablename__ = "vendor_sales_report_requests"
    __table_args__ = (
        UniqueConstraint("account_id", "marketplace_id", "report_id", name="uq_vendor_sales_provider_report"),
        Index("ix_vendor_sales_resume", "status", "account_id", "last_checked_at"),
        Index("ix_vendor_sales_window", "account_id", "marketplace_id", "distributor_view", "start_date", "end_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    marketplace_id: Mapped[str] = mapped_column(String(32))
    retired_by_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("vendor_reconnect_candidates.id", deferrable=True, initially="DEFERRED")
    )
    report_id: Mapped[str] = mapped_column(String(128))
    distributor_view: Mapped[str] = mapped_column(String(24))
    report_period: Mapped[str] = mapped_column(String(8), default="DAY")
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(12), default="pending")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    poll_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    sourcing_only: Mapped[bool] = mapped_column(Boolean, default=False)
    applied_dates: Mapped[list[str]] = mapped_column(JSON, default=list)
    applied_returns: Mapped[dict[str, list[str]]] = mapped_column(JSON, default=dict)
    applied_return_totals: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
