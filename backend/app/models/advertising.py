"""Advertising models."""
from __future__ import annotations
import uuid
from datetime import datetime, date
from decimal import Decimal
from sqlalchemy import String, Integer, ForeignKey, DateTime, Date, Index, Numeric, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base


class AdvertisingReportRequest(Base):
    """Amazon report receipt retained through processing and later overlapping revisions."""
    __tablename__ = "advertising_report_requests"
    __table_args__ = (
        UniqueConstraint("account_id", "profile_id", "report_id", name="uq_ads_request_provider_id"),
        Index("ix_ads_requests_resume", "status", "account_id", "last_checked_at"),
        Index("ix_ads_requests_window", "account_id", "profile_id", "report_type", "start_date", "end_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    profile_id: Mapped[str] = mapped_column(String(100))
    report_type: Mapped[str] = mapped_column(String(80))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    report_id: Mapped[str] = mapped_column(String(128))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(String(12), server_default="pending")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(80))


class AdvertisingReportRetry(Base):
    """Ads submissions deferred before the worker received a report ID."""
    __tablename__ = "advertising_report_retries"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    profile_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    report_type: Mapped[str] = mapped_column(String(80), primary_key=True)
    start_date: Mapped[date] = mapped_column(Date, primary_key=True)
    end_date: Mapped[date] = mapped_column(Date, primary_key=True)
    retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    first_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transient_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class AdvertisingCampaign(Base):
    """Advertising campaign model."""
    __tablename__ = "advertising_campaigns"
    __table_args__ = (
        UniqueConstraint("account_id", "campaign_id", name="uq_ad_campaign_account_campaign"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("amazon_accounts.id", ondelete="CASCADE"), index=True
    )
    campaign_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    campaign_name: Mapped[str] = mapped_column(String(255), nullable=True)
    campaign_type: Mapped[str] = mapped_column(String(50), nullable=True)  # sponsoredProducts, sponsoredBrands, sponsoredDisplay
    state: Mapped[str] = mapped_column(String(20), nullable=True)  # enabled, paused, archived
    daily_budget: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=True)
    targeting_type: Mapped[str] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    # Relationships
    account: Mapped["AmazonAccount"] = relationship("AmazonAccount", back_populates="advertising_campaigns")
    metrics: Mapped[list["AdvertisingMetrics"]] = relationship(
        "AdvertisingMetrics", back_populates="campaign", cascade="all, delete-orphan"
    )


class AdvertisingMetrics(Base):
    """Advertising metrics model (time-series)."""
    __tablename__ = "advertising_metrics"
    __table_args__ = (
        UniqueConstraint("campaign_id", "date", name="uq_ad_metrics_campaign_date"),
    )

    # Composite primary key (id, date) — table is RANGE-partitioned on `date`
    # (migration 023); PostgreSQL requires the partition key in the PK.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("advertising_campaigns.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True, nullable=False, index=True)

    # Performance Metrics
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0)
    # Reporting v1 supplies only the native window. NULL means unreported.
    attributed_sales_1d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_sales_7d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_sales_14d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_sales_30d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_orders_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_units_ordered_1d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_units_ordered_7d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_units_ordered_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_units_ordered_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Calculated metrics
    ctr: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    cpc: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    acos: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    roas: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    # Relationships
    campaign: Mapped["AdvertisingCampaign"] = relationship("AdvertisingCampaign", back_populates="metrics")


class AdvertisingMetricsByAsin(Base):
    """Advertised ASIN metrics from Sponsored Products and Sponsored Display."""
    __tablename__ = "advertising_metrics_by_asin"
    __table_args__ = (
        UniqueConstraint("campaign_id", "asin", "date", name="uq_ad_asin_metrics_campaign_asin_date"),
    )

    # Composite primary key (id, date) — table is RANGE-partitioned on `date`
    # (migration 023); PostgreSQL requires the partition key in the PK.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("amazon_accounts.id", ondelete="CASCADE"), index=True
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("advertising_campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    asin: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True, nullable=False, index=True)

    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=0)
    attributed_sales_7d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_units_ordered_7d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_sales_14d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_units_ordered_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_orders_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)

    ctr: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    cpc: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    acos: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)
    roas: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)

    account: Mapped["AmazonAccount"] = relationship("AmazonAccount")
    campaign: Mapped["AdvertisingCampaign"] = relationship("AdvertisingCampaign")


class AdvertisingKeywordMetrics(Base):
    """Daily Sponsored Products and Sponsored Brands metrics for targeted keywords."""
    __tablename__ = "advertising_keyword_metrics"

    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("advertising_campaigns.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    keyword: Mapped[str] = mapped_column(String, primary_key=True)
    match_type: Mapped[str] = mapped_column(String(50), primary_key=True)
    impressions: Mapped[int] = mapped_column(Integer)
    clicks: Mapped[int] = mapped_column(Integer)
    cost: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    attributed_sales_7d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_units_ordered_7d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_sales_14d: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    attributed_units_ordered_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_orders_14d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributed_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)


from app.models.amazon_account import AmazonAccount
