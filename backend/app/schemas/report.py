"""Report and data schemas."""
from datetime import datetime, date, timezone
from calendar import monthrange
from typing import Literal, Optional, List
from uuid import UUID
from decimal import Decimal
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class DateRangeParams(BaseModel):
    """Date range parameters for queries."""
    start_date: date
    end_date: date
    account_ids: Optional[List[UUID]] = None
    asins: Optional[List[str]] = None


class SalesDataResponse(BaseModel):
    """Schema for sales data response."""
    id: int
    account_id: UUID
    date: date
    asin: str
    sku: Optional[str]
    units_ordered: int | None
    units_ordered_b2b: int | None
    ordered_product_sales: Decimal | None
    ordered_product_sales_b2b: Decimal | None
    total_order_items: int | None
    shipped_revenue: Decimal | None = None
    shipped_units: int | None = None
    currency: str

    model_config = {"from_attributes": True}


class SalesDataAggregated(BaseModel):
    """Aggregated sales data."""
    date: date
    total_units: int | None
    total_sales: Decimal | None
    total_orders: int | None = Field(description="Seller order lines (totalOrderItems), not distinct orders.")
    currency: str
    shipped_account_days: int = 0
    reported_account_days: int = 0


class InventoryDataResponse(BaseModel):
    """Schema for inventory data response."""
    id: int
    account_id: UUID
    snapshot_date: date
    asin: str
    title: Optional[str] = None
    sku: Optional[str]
    fnsku: Optional[str]
    afn_fulfillable_quantity: int | None
    afn_inbound_working_quantity: int | None
    afn_inbound_shipped_quantity: int | None
    afn_reserved_quantity: int | None
    afn_total_quantity: int | None
    mfn_fulfillable_quantity: int | None
    unverified_fields: list[str] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class OrderItemResponse(BaseModel):
    """Schema for order item response."""

    id: int
    asin: Optional[str]
    sku: Optional[str]
    title: Optional[str]
    quantity: int
    item_price: Optional[Decimal]
    item_tax: Optional[Decimal]

    model_config = {"from_attributes": True}


class OrderResponse(BaseModel):
    """Schema for order response."""

    id: int
    account_id: UUID
    amazon_order_id: str
    purchase_date: datetime
    order_status: str
    fulfillment_channel: Optional[str]
    order_total: Optional[Decimal]
    currency: Optional[str]
    marketplace_id: Optional[str]
    number_of_items: int
    created_at: datetime
    items: List[OrderItemResponse] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class OrderListResponse(BaseModel):
    """Paginated order response."""

    items: List[OrderResponse]
    total: int
    limit: int
    offset: int
    has_more: bool


class AdvertisingMetricsResponse(BaseModel):
    """Schema for advertising metrics response."""
    id: int
    account_id: UUID
    campaign_id: str
    campaign_name: str
    campaign_type: str
    date: date
    impressions: int
    clicks: int
    currency: str
    attributed_sales: Decimal | None
    attributed_units: int | None
    attributed_orders: int | None
    cost: Decimal
    attributed_sales_7d: Decimal | None
    attributed_units_ordered_7d: int | None
    ctr: Optional[Decimal]
    cpc: Optional[Decimal]
    acos: Optional[Decimal]
    roas: Optional[Decimal]

    model_config = {"from_attributes": True}


class AdvertisingAggregated(BaseModel):
    """Aggregated advertising data."""
    date: date
    total_impressions: int
    total_clicks: int
    total_cost: Decimal
    total_sales: Decimal
    avg_ctr: Decimal
    avg_acos: Decimal
    avg_roas: Decimal


class ProductResponse(BaseModel):
    """Schema for product response."""
    id: UUID
    account_id: UUID
    account_type: Optional[str] = None
    asin: str
    sku: Optional[str]
    title: Optional[str]
    brand: Optional[str]
    category: Optional[str]
    current_price: Optional[Decimal]
    current_bsr: Optional[int]
    review_count: Optional[int]
    rating: Optional[Decimal]
    is_active: bool
    source: Optional[str] = None
    has_sales_in_period: Optional[bool] = None

    model_config = {"from_attributes": True}


class ReportScheduleCreate(BaseModel):
    """Legacy placeholder schema for creating a report schedule."""
    account_ids: List[UUID]
    report_type: str
    schedule_cron: str
    email_recipients: Optional[List[str]] = None


class ReportScheduleResponse(BaseModel):
    """Legacy placeholder schema for report schedule response."""
    id: UUID
    account_id: UUID
    job_type: str
    schedule_cron: Optional[str]
    is_enabled: bool
    last_run_at: Optional[datetime]
    last_run_status: Optional[str]
    next_run_at: Optional[datetime]

    model_config = {"from_attributes": True}


ScheduledReportType = Literal["sales", "inventory", "advertising", "quarterly_review"]
ScheduledReportFrequency = Literal["weekly", "monthly", "quarterly"]
ScheduledReportFormat = Literal["excel", "pdf", "pptx"]
ScheduledReportRunStatus = Literal["pending", "processing", "generated", "delivered", "failed"]


class ScheduledReportParameters(BaseModel):
    """Supported runtime parameters for scheduled reports."""

    group_by: Literal["day", "week", "month"] = "day"
    low_stock_only: bool = False
    language: Literal["en", "it"] = "en"
    include_comparison: bool = True
    brand: Optional[str] = Field(default=None, max_length=255)
    category: Optional[str] = Field(default=None, max_length=255)
    asins: Optional[List[str]] = Field(default=None, max_length=500)
    competitor_asins: Optional[List[str]] = Field(default=None, max_length=100)
    presentation_mode: bool = False


class WeeklyScheduleConfig(BaseModel):
    """Weekly schedule settings."""

    weekday: int = Field(..., ge=0, le=6)
    hour: int = Field(..., ge=0, le=23)
    minute: int = Field(..., ge=0, le=59)


class MonthlyScheduleConfig(BaseModel):
    """Monthly schedule settings."""

    day_of_month: int = Field(..., ge=1, le=31)
    hour: int = Field(..., ge=0, le=23)
    minute: int = Field(..., ge=0, le=59)


class QuarterlyScheduleConfig(BaseModel):
    """Quarterly schedule settings: runs on the first day of each quarter."""

    hour: int = Field(..., ge=0, le=23)
    minute: int = Field(..., ge=0, le=59)


class ScheduledReportCreate(BaseModel):
    """Create payload for a recurring operational report."""

    name: str = Field(..., min_length=1, max_length=255)
    report_types: List[ScheduledReportType]
    frequency: ScheduledReportFrequency
    format: ScheduledReportFormat
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    account_ids: List[UUID] = Field(default_factory=list)
    recipients: List[EmailStr] = Field(default_factory=list)
    parameters: ScheduledReportParameters = Field(default_factory=ScheduledReportParameters)
    schedule_config: dict
    is_enabled: bool = True

    @field_validator("report_types")
    @classmethod
    def validate_report_types(cls, value: List[ScheduledReportType]) -> List[ScheduledReportType]:
        if not value:
            raise ValueError("At least one report type is required")
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_schedule_config(self) -> "ScheduledReportCreate":
        if self.frequency == "weekly":
            WeeklyScheduleConfig(**self.schedule_config)
        elif self.frequency == "quarterly":
            QuarterlyScheduleConfig(**self.schedule_config)
        else:
            MonthlyScheduleConfig(**self.schedule_config)

        # Older clients use quarterly_review as the client deck identifier.
        if "quarterly_review" in self.report_types:
            if self.report_types != ["quarterly_review"]:
                raise ValueError("quarterly_review cannot be combined with other report types")
            if self.frequency != "quarterly" and self.format != "pptx":
                raise ValueError("Recurring client reviews require PPTX")
            # Older clients submit their last operational format for decks.
            self.format = "pptx"
        elif self.frequency == "quarterly":
            raise ValueError("The quarterly frequency only applies to the quarterly_review report")
        elif self.format == "pptx":
            raise ValueError("PPTX is only available for quarterly reviews")
        elif not self.recipients:
            raise ValueError("At least one recipient is required")

        if "inventory" not in self.report_types and self.parameters.low_stock_only:
            raise ValueError("low_stock_only requires the inventory report")
        if "sales" not in self.report_types and self.parameters.group_by != "day":
            raise ValueError("group_by only applies to the sales report")
        return self


class ScheduledReportUpdate(BaseModel):
    """Update payload for a recurring operational report."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    report_types: Optional[List[ScheduledReportType]] = None
    frequency: Optional[ScheduledReportFrequency] = None
    format: Optional[ScheduledReportFormat] = None
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=64)
    account_ids: Optional[List[UUID]] = None
    recipients: Optional[List[EmailStr]] = None
    parameters: Optional[ScheduledReportParameters] = None
    schedule_config: Optional[dict] = None
    is_enabled: Optional[bool] = None


class ScheduledReportRunResponse(BaseModel):
    """Read model for a scheduled report execution."""

    id: str
    scheduled_report_id: str
    status: ScheduledReportRunStatus
    generation_status: str
    delivery_status: str
    progress_step: Optional[str] = None
    error_message: Optional[str] = None
    triggered_at: str
    period_start: str
    period_end: str
    completed_at: Optional[str] = None
    artifact_filename: Optional[str] = None
    download_ready: bool = False
    recipients: List[str] = Field(default_factory=list)


class ScheduledReportResponse(BaseModel):
    """Read model for a scheduled report configuration."""

    id: str
    name: str
    report_types: List[ScheduledReportType]
    frequency: ScheduledReportFrequency
    format: ScheduledReportFormat
    timezone: str
    account_ids: List[str]
    recipients: List[str]
    parameters: ScheduledReportParameters
    schedule_config: dict
    is_enabled: bool
    last_run_at: Optional[str] = None
    last_run_status: Optional[str] = None
    next_run_at: Optional[str] = None
    created_at: str
    updated_at: str


class ScheduledReportListResponse(BaseModel):
    """List wrapper for scheduled reports."""

    items: List[ScheduledReportResponse]


class QuarterlyReportRequest(BaseModel):
    """Request for an account-scoped PowerPoint review."""

    report_mode: Literal["standard", "monthly", "strategy"] = "standard"

    account_ids: List[UUID] = Field(..., min_length=1)
    year: int = Field(..., ge=2020, le=2100)
    quarter: int = Field(..., ge=1, le=4)
    brand: Optional[str] = Field(default=None, max_length=255)
    category: Optional[str] = Field(default=None, max_length=255)
    asins: Optional[List[str]] = Field(default=None, max_length=500)
    language: Literal["it", "en"] = "it"
    presentation_mode: bool = False
    competitor_asins: Optional[List[str]] = Field(default=None, max_length=100)
    start_date: Optional[date] = None
    end_date: Optional[date] = None

    @model_validator(mode="after")
    def check_period(self):
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("Both dates are required")
        if self.start_date and not date(2020, 1, 1) <= self.start_date <= self.end_date <= date(2100, 12, 31):
            raise ValueError("Invalid report period")
        if self.report_mode != "standard":
            start, end = self.start_date, self.end_date
            if len(self.account_ids) != 1:
                raise ValueError("Choose a single account")
            if (not start or not end or start.day != 1 or end.day != monthrange(end.year, end.month)[1]
                    or end >= datetime.now(timezone.utc).date()):
                raise ValueError("Choose complete, closed calendar months")
            months = (end.year - start.year) * 12 + end.month - start.month + 1
            if months > 20 or (self.report_mode == "monthly" and months != 1):
                raise ValueError("Choose one month for activity or up to 20 months for strategy")
            if self.report_mode == "monthly" and (self.asins or self.brand or self.category or self.competitor_asins):
                raise ValueError("The monthly account review cannot be filtered by products")
            self.year, self.quarter = end.year, (end.month - 1) // 3 + 1
        return self
