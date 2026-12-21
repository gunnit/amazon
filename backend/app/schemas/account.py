"""Amazon account schemas."""
from datetime import date, datetime
from typing import Optional, List
from uuid import UUID
from pydantic import BaseModel, Field, field_validator
from enum import Enum


class AccountType(str, Enum):
    SELLER = "seller"
    VENDOR = "vendor"


class SyncStatus(str, Enum):
    PENDING = "pending"
    SYNCING = "syncing"
    SUCCESS = "success"
    ERROR = "error"


class AdsConnectionState(str, Enum):
    """Resolved state of the Amazon Ads integration for a single account."""
    OK = "ok"
    MISSING_REFRESH_TOKEN = "missing_refresh_token"
    MISSING_PROFILE = "missing_profile"
    MISSING_CLIENT_CREDENTIALS = "missing_client_credentials"
    AUTH_FAILURE = "auth_failure"


class AmazonAccountCreate(BaseModel):
    """Schema for creating an Amazon account."""
    account_name: str = Field(..., min_length=1, max_length=255)
    account_type: AccountType
    marketplace_id: str = Field(..., min_length=1)
    marketplace_country: str = Field(..., min_length=2, max_length=10)

    # Optional SP-API credentials
    refresh_token: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    advertising_profile_id: Optional[str] = None
    advertising_refresh_token: Optional[str] = None

    # Optional login credentials for web scraping
    login_email: Optional[str] = None
    login_password: Optional[str] = None

    @field_validator("refresh_token", "advertising_refresh_token", mode="before")
    @classmethod
    def _strip_token_whitespace(cls, value):
        # Pasted tokens often pick up stray newlines/spaces that Amazon
        # rejects with invalid_grant; real tokens never contain whitespace.
        if isinstance(value, str):
            value = "".join(value.split())
        return value or None


class AmazonAccountUpdate(BaseModel):
    """Schema for updating an Amazon account."""
    account_name: Optional[str] = Field(None, min_length=1, max_length=255)
    account_type: Optional[AccountType] = None
    marketplace_id: Optional[str] = None
    marketplace_country: Optional[str] = Field(None, min_length=2, max_length=10)
    is_active: Optional[bool] = None
    refresh_token: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    advertising_profile_id: Optional[str] = None
    advertising_refresh_token: Optional[str] = None
    login_email: Optional[str] = None
    login_password: Optional[str] = None

    @field_validator("refresh_token", "advertising_refresh_token", mode="before")
    @classmethod
    def _strip_token_whitespace(cls, value):
        if isinstance(value, str):
            value = "".join(value.split())
        return value or None


class AmazonOAuthStartRequest(BaseModel):
    """Begin the Login with Amazon consent flow for a new or existing account."""
    account_type: AccountType
    marketplace_id: str = Field(..., min_length=1)
    marketplace_country: str = Field(..., min_length=2, max_length=10)
    account_name: Optional[str] = Field(None, max_length=255)
    account_id: Optional[UUID] = None  # set when re-authorizing an existing account


class AmazonOAuthStartResponse(BaseModel):
    consent_url: str


class AdvertisingProfilesRequest(BaseModel):
    """Request available Advertising profiles for a refresh token or account."""
    refresh_token: Optional[str] = None
    account_id: Optional[UUID] = None
    marketplace_country: Optional[str] = Field(None, min_length=2, max_length=10)
    client_id: Optional[str] = None
    client_secret: Optional[str] = None


class AdvertisingProfileResponse(BaseModel):
    """Normalized Amazon Ads profile metadata."""
    profile_id: str
    account_name: Optional[str] = None
    country_code: Optional[str] = None
    marketplace_id: Optional[str] = None
    account_type: Optional[str] = None
    currency: Optional[str] = None
    timezone: Optional[str] = None


class AdsRefresh(BaseModel):
    window_end: date
    completed: int
    expected: int
    pending: int
    missing: list[str]
    latest_common_end: Optional[date] = None
    completed_at: Optional[datetime] = None


class AmazonAccountResponse(BaseModel):
    ads_refresh: Optional[AdsRefresh] = None
    """Schema for Amazon account response."""
    id: UUID
    organization_id: UUID
    account_name: str
    reporting_group: Optional[str] = None
    account_type: AccountType
    marketplace_id: str
    marketplace_country: str
    advertising_profile_id: Optional[str]
    is_active: bool
    last_sync_at: Optional[datetime]
    sync_status: SyncStatus
    sync_error_message: Optional[str]
    last_sync_started_at: Optional[datetime] = None
    last_sync_succeeded_at: Optional[datetime] = None
    last_sync_failed_at: Optional[datetime] = None
    last_sync_attempt_at: Optional[datetime] = None
    last_sync_heartbeat_at: Optional[datetime] = None
    sync_error_code: Optional[str] = None
    sync_error_kind: Optional[str] = None
    last_backfill_status: Optional[str] = None
    last_backfill_started_at: Optional[datetime] = None
    last_backfill_completed_at: Optional[datetime] = None
    last_backfill_records: Optional[int] = None
    last_backfill_windows_skipped: Optional[int] = None
    last_backfill_error: Optional[str] = None
    last_backfill_range_start: Optional[date] = None
    last_backfill_range_end: Optional[date] = None
    has_refresh_token: bool = False
    has_advertising_refresh_token: bool = False
    has_ads_client_credentials: bool = False
    ads_connection_state: AdsConnectionState = AdsConnectionState.MISSING_REFRESH_TOKEN
    ads_connection_detail: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AccountStatusResponse(BaseModel):
    """Schema for account status response."""
    id: UUID
    account_name: str
    marketplace_country: str
    sync_status: SyncStatus
    last_sync_at: Optional[datetime]
    sync_error_message: Optional[str]
    last_sync_started_at: Optional[datetime] = None
    last_sync_succeeded_at: Optional[datetime] = None
    last_sync_failed_at: Optional[datetime] = None
    last_sync_attempt_at: Optional[datetime] = None
    last_sync_heartbeat_at: Optional[datetime] = None
    sync_error_code: Optional[str] = None
    sync_error_kind: Optional[str] = None
    last_backfill_status: Optional[str] = None
    last_backfill_started_at: Optional[datetime] = None
    last_backfill_completed_at: Optional[datetime] = None
    last_backfill_records: Optional[int] = None
    last_backfill_windows_skipped: Optional[int] = None
    last_backfill_error: Optional[str] = None
    last_backfill_range_start: Optional[date] = None
    last_backfill_range_end: Optional[date] = None
    total_sales_30d: Optional[float] = None
    total_units_30d: Optional[int] = None
    active_asins: int = 0


class AccountSummary(BaseModel):
    """Summary of all accounts."""
    total_accounts: int
    active_accounts: int
    syncing_accounts: int
    error_accounts: int
    accounts: List[AccountStatusResponse]


class VendorReconnectResponse(BaseModel):
    """Administrator-visible lineage and proof status. Credentials are excluded."""
    model_config = {"from_attributes": True}

    id: UUID
    account_id: UUID
    marketplace_id: str
    marketplace_country: str
    prior_partner_id: str
    returned_partner_id: str
    status: str
    report_date: date
    sales_verified_date: Optional[date] = None
    created_at: datetime
    expires_at: datetime
    sales_verified_at: Optional[datetime]
    inventory_verified_at: Optional[datetime]
    verified_at: Optional[datetime]
    activated_at: Optional[datetime]
    failure_code: Optional[str]
