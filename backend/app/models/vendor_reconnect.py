"""Read-only validation of replacement Vendor SP-API grants before an administrator promotes them."""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class VendorReconnectCandidate(Base):
    __tablename__ = "vendor_reconnect_candidates"
    __table_args__ = (
        UniqueConstraint("consent_nonce", name="uq_vendor_reconnect_consent"),
        Index("ix_vendor_reconnect_queue", "status", "last_checked_at", "created_at"),
        Index(
            "ix_vendor_reconnect_active_account",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'verified')"),
        ),
        Index("ix_vendor_reconnect_account_history", "organization_id", "account_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    marketplace_id: Mapped[str] = mapped_column(String(50))
    marketplace_country: Mapped[str] = mapped_column(String(10))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    prior_partner_id: Mapped[str] = mapped_column(String(100))
    returned_partner_id: Mapped[str] = mapped_column(String(100))
    incumbent_token_fingerprint: Mapped[str] = mapped_column(String(64))
    candidate_token_encrypted: Mapped[str | None] = mapped_column(Text)
    consent_nonce: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    report_date: Mapped[date] = mapped_column(Date)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sales_report_id: Mapped[str | None] = mapped_column(String(128))
    rejected_sales_report_id: Mapped[str | None] = mapped_column(String(128))
    sales_verified_date: Mapped[date | None] = mapped_column(Date)
    inventory_report_id: Mapped[str | None] = mapped_column(String(128))
    sales_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inventory_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_code: Mapped[str | None] = mapped_column(String(80))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
