"""Amazon Advertising API client."""
from __future__ import annotations

import functools
import gzip
import json
import logging
import re
import time
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import settings
from app.core.exceptions import AmazonAPIError

logger = logging.getLogger(__name__)

TOKEN_URL = "https://api.amazon.com/auth/o2/token"

ADS_API_ENDPOINTS: dict[str, str] = {
    "NA": "https://advertising-api.amazon.com",
    "EU": "https://advertising-api-eu.amazon.com",
    "FE": "https://advertising-api-fe.amazon.com",
}

ADS_REGION_BY_COUNTRY: dict[str, str] = {
    "US": "NA",
    "CA": "NA",
    "MX": "NA",
    "BR": "NA",
    "IT": "EU",
    "DE": "EU",
    "FR": "EU",
    "ES": "EU",
    "UK": "EU",
    "GB": "EU",
    "NL": "EU",
    "SE": "EU",
    "PL": "EU",
    "BE": "EU",
    "TR": "EU",
    "JP": "FE",
    "AU": "FE",
    "SG": "FE",
    # The Ads API serves India and the Middle East from the EU host
    # (unlike SP-API, which groups them with the Far East).
    "IN": "EU",
    "AE": "EU",
}

ADS_MARKETPLACE_BY_COUNTRY: dict[str, str] = {
    "US": "ATVPDKIKX0DER",
    "CA": "A2EUQ1WTGCTBG2",
    "MX": "A1AM78C64UM0Y8",
    "BR": "A2Q3Y263D00KWC",
    "IT": "APJ6JRA9NG5V4",
    "DE": "A1PA6795UKMFR9",
    "FR": "A13V1IB3VIYZZH",
    "ES": "A1RKKUPIHCS9HS",
    "UK": "A1F83G8C2ARO7P",
    "GB": "A1F83G8C2ARO7P",
    "NL": "A1805IZSGTT6HS",
    "SE": "A2NODRKZP88ZB9",
    "PL": "A1C3SOZRARQ6R3",
    "BE": "AMEN7PMS3EDWL",
    "TR": "A33AVAJ2PDY3EV",
    "JP": "A1VC38T7YXB528",
    "AU": "A39IBJ37TRP1C6",
    "IN": "A21TJRUUN4KGV",
    "SG": "A19VAU5U5O7RUS",
    "AE": "A2VIGQ35RCS4UG",
}


def resolve_ads_base_url(country_code: str) -> str:
    """Resolve the Ads API endpoint for a marketplace country."""
    if settings.AMAZON_ADS_API_BASE_URL:
        return settings.AMAZON_ADS_API_BASE_URL.rstrip("/")

    region = ADS_REGION_BY_COUNTRY.get(country_code.upper())
    if not region:
        raise AmazonAPIError(
            f"Unsupported Advertising marketplace country code: {country_code}",
            error_code="INVALID_ADS_MARKETPLACE",
        )
    return ADS_API_ENDPOINTS[region]


def with_throttle_retry(max_retries: int = 3, base_delay: float = 2.0):
    """Retry API calls when Amazon Ads returns a throttling response."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except AmazonAPIError as exc:
                    if exc.error_code != "THROTTLED":
                        raise
                    last_exc = exc
                    if attempt == max_retries:
                        break
                    backoff = base_delay * (2 ** attempt)
                    retry_after = getattr(exc, "retry_after", None)
                    if retry_after is not None:
                        backoff = max(backoff, retry_after)
                    logger.warning(
                        "Amazon Ads throttled on %s, retrying in %.1fs (%s/%s)",
                        func.__name__,
                        backoff,
                        attempt + 1,
                        max_retries,
                    )
                    time.sleep(backoff)
            raise last_exc or AmazonAPIError(
                f"Amazon Ads throttled after {max_retries} retries on {func.__name__}",
                error_code="THROTTLED",
            )

        return wrapper

    return decorator


@dataclass(frozen=True)
class AdvertisingReportConfig:
    """Normalized configuration for a reporting request."""

    report_type_id: str
    ad_product: str
    group_by: list[str]
    columns: list[str]
    time_unit: str = "DAILY"
    format: str = "GZIP_JSON"
    filters: list[dict[str, Any]] | None = None


# Sponsored Products campaign report. The three keys below are aliases kept for
# backward compatibility; they intentionally share one config so the column set
# cannot drift apart. SP exposes per-window (1d/7d/14d/30d) sales and units.
_SP_CAMPAIGN_CONFIG = AdvertisingReportConfig(
    report_type_id="spCampaigns",
    ad_product="SPONSORED_PRODUCTS",
    group_by=["campaign"],
    columns=[
        "date",
        "campaignId",
        "campaignName",
        "campaignStatus",
        "impressions",
        "clicks",
        "cost",
        "sales1d",
        "sales7d",
        "sales14d",
        "sales30d",
        "purchases7d",
        "purchases14d",
        "unitsSoldClicks1d",
        "unitsSoldClicks7d",
        "unitsSoldClicks14d",
        "unitsSoldClicks30d",
    ],
)


DEFAULT_REPORT_CONFIGS: dict[str, AdvertisingReportConfig] = {
    "sp_campaigns": _SP_CAMPAIGN_CONFIG,
    "sponsored_products_campaigns": _SP_CAMPAIGN_CONFIG,
    "spCampaigns": _SP_CAMPAIGN_CONFIG,
    "sb_campaigns": AdvertisingReportConfig(
        report_type_id="sbCampaigns",
        ad_product="SPONSORED_BRANDS",
        group_by=["campaign"],
        # Sponsored Brands campaign metrics have no per-window suffixes; they are
        # reported as single unsuffixed totals.
        columns=[
            "date",
            "campaignId",
            "campaignName",
            "campaignStatus",
            "impressions",
            "clicks",
            "cost",
            "sales",
            "purchases",
            "unitsSold",
        ],
    ),
    "sd_campaigns": AdvertisingReportConfig(
        report_type_id="sdCampaigns",
        ad_product="SPONSORED_DISPLAY",
        group_by=["campaign"],
        # Sponsored Display metrics are unsuffixed with click/promoted-click
        # variants; there are no 1d/7d/14d/30d columns.
        columns=[
            "date",
            "campaignId",
            "campaignName",
            "campaignStatus",
            "impressions",
            "clicks",
            "cost",
            "sales",
            "salesClicks",
            "purchases",
            "purchasesClicks",
            "unitsSold",
            "unitsSoldClicks",
        ],
    ),
    "sp_advertised_product": AdvertisingReportConfig(
        report_type_id="spAdvertisedProduct",
        ad_product="SPONSORED_PRODUCTS",
        group_by=["advertiser"],
        columns=[
            "date",
            "campaignId",
            "advertisedAsin",
            "impressions",
            "clicks",
            "cost",
            "sales7d", "sales14d",
            "purchases7d", "purchases14d",
            "unitsSoldClicks7d", "unitsSoldClicks14d",
        ],
    ),
    "sp_keyword_targeting": AdvertisingReportConfig(
        report_type_id="spTargeting",
        ad_product="SPONSORED_PRODUCTS",
        group_by=["targeting"],
        columns=[
            "date", "campaignId", "adGroupId", "keywordId", "keyword", "matchType",
            "impressions", "clicks", "cost", "sales7d", "purchases7d", "unitsSoldClicks7d",
            "sales14d", "purchases14d", "unitsSoldClicks14d",
        ],
        filters=[{"field": "keywordType", "values": ["BROAD", "PHRASE", "EXACT"]}],
    ),
    "sb_keyword_targeting": AdvertisingReportConfig(
        report_type_id="sbTargeting",
        ad_product="SPONSORED_BRANDS",
        group_by=["targeting"],
        columns=[
            "date", "campaignId", "adGroupId", "keywordText", "matchType",
            "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
        ],
        filters=[{"field": "keywordType", "values": ["BROAD", "PHRASE", "EXACT"]}],
    ),
    "sd_advertised_product": AdvertisingReportConfig(
        report_type_id="sdAdvertisedProduct",
        ad_product="SPONSORED_DISPLAY",
        group_by=["advertiser"],
        columns=[
            "date", "campaignId", "promotedAsin", "impressions", "clicks",
            "cost", "sales", "purchases", "unitsSold",
        ],
    ),
    # Real shopper queries that triggered Sponsored Products ads, plus the
    # keyword/match-type they fired on. Feeds competitor-keyword intelligence
    # without the Brand Registry gate that Brand Analytics requires.
    "sp_search_term": AdvertisingReportConfig(
        report_type_id="spSearchTerm",
        ad_product="SPONSORED_PRODUCTS",
        group_by=["searchTerm"],
        columns=[
            "date",
            "campaignId",
            "adGroupId",
            "keywordId",
            "keyword",
            "searchTerm",
            "matchType",
            "impressions",
            "clicks",
            "cost",
            "sales7d",
            "purchases7d",
            "unitsSoldClicks7d",
        ],
    ),
    # Cross-sell signal: which ASINs shoppers actually bought after clicking an
    # ad for an advertised ASIN (purchasedAsin reveals cross-brand baskets).
    "sp_purchased_product": AdvertisingReportConfig(
        report_type_id="spPurchasedProduct",
        ad_product="SPONSORED_PRODUCTS",
        group_by=["asin"],
        columns=[
            "date",
            "campaignId",
            "advertisedAsin",
            "purchasedAsin",
            "sales7d",
            "unitsSoldClicks7d",
        ],
    ),
}


class AdvertisingAPIClient:
    """Synchronous Amazon Advertising API client for worker use."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        marketplace_country: str,
        *,
        base_url: str | None = None,
        timeout: float = 60.0,
    ):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.base_url = (base_url or resolve_ads_base_url(marketplace_country)).rstrip("/")
        self.marketplace_country = marketplace_country.upper()
        self.reporting_v1 = None
        self.timeout = timeout
        self._client = httpx.Client(timeout=self.timeout)
        self._access_token: str | None = None
        self._access_token_expires_at: datetime | None = None
        self.report_creation_times: dict[str, datetime] = {}

    def configure_reporting(self, account_type: str) -> None:
        """Select the attribution window and enable unified reporting for this account."""
        from app.core.amazon.reporting_v1 import ReportingV1

        self.reporting_v1 = ReportingV1(self, account_type)

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def _ensure_access_token(self, force_refresh: bool = False) -> str:
        """Refresh the OAuth access token when needed."""
        now = datetime.utcnow()
        if (
            not force_refresh
            and self._access_token
            and self._access_token_expires_at
            and now < self._access_token_expires_at
        ):
            return self._access_token

        response = self._client.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )

        if response.status_code >= 400:
            raise AmazonAPIError(
                f"Advertising OAuth failed ({response.status_code}): {response.text}",
                error_code="ADVERTISING_AUTH_FAILED",
            )

        payload = response.json()
        access_token = payload.get("access_token")
        expires_in = int(payload.get("expires_in", 3600))
        if not access_token:
            raise AmazonAPIError(
                "Advertising OAuth response missing access_token",
                error_code="ADVERTISING_AUTH_FAILED",
            )

        self._access_token = access_token
        self._access_token_expires_at = now + timedelta(seconds=max(expires_in - 60, 60))
        return self._access_token

    def _extract_retry_after(self, response: httpx.Response) -> float | None:
        """Read Retry-After if present."""
        retry_after = response.headers.get("Retry-After")
        if not retry_after:
            return None
        try:
            return float(retry_after)
        except (TypeError, ValueError):
            return None

    def _request(
        self,
        method: str,
        path: str,
        *,
        profile_id: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        absolute_url: bool = False,
        authenticated: bool = True,
    ) -> httpx.Response:
        """Perform a single HTTP request with auth, 401 refresh, and throttle detection."""
        url = path if absolute_url else f"{self.base_url}{path}"
        request_headers = dict(headers or {})
        if authenticated:
            request_headers["Authorization"] = f"Bearer {self._ensure_access_token()}"
            unified = path.startswith("/adsApi/v1/")
            request_headers["Amazon-Ads-ClientId" if unified else "Amazon-Advertising-API-ClientId"] = self.client_id
            if profile_id and not unified:
                request_headers["Amazon-Advertising-API-Scope"] = str(profile_id)

        response = self._client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers=request_headers,
        )

        if response.status_code == 401 and authenticated:
            request_headers["Authorization"] = f"Bearer {self._ensure_access_token(force_refresh=True)}"
            response = self._client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=request_headers,
            )

        if path.startswith("/adsApi/v1/") and response.status_code >= 400 and response.status_code != 429:
            code = {401: "ADS_UNAUTHORIZED", 403: "ADS_UNAUTHORIZED", 410: "REPORT_EXPIRED"}.get(
                response.status_code, "ADVERTISING_REQUEST_FAILED"
            )
            if method == "POST" and path == "/adsApi/v1/create/reports" and response.status_code in (500, 502, 503, 504):
                code = "ADS_CREATE_TEMPORARY"
            exc = AmazonAPIError(f"Reporting v1 returned HTTP {response.status_code} on {path}", error_code=code)
            if code == "ADS_CREATE_TEMPORARY":
                exc.retry_after = self._extract_retry_after(response)
            raise exc

        # Signed report locations must never be included in journal errors.
        if not authenticated and not response.is_success and response.status_code != 429:
            raise AmazonAPIError(f"Report download returned HTTP {response.status_code}",
                                 error_code="REPORT_DOWNLOAD_FAILED")

        if response.status_code == 429:
            target = path if authenticated else "report download"
            exc = AmazonAPIError(
                f"Advertising API throttled on {method} {target}",
                error_code="THROTTLED",
            )
            setattr(exc, "retry_after", self._extract_retry_after(response))
            raise exc

        if response.status_code in (401, 403) and authenticated:
            raise AmazonAPIError(
                f"Advertising API authorization rejected ({response.status_code}) on {method} {url}: {response.text}",
                error_code="ADS_UNAUTHORIZED",
            )

        if response.status_code == 425 and method == "POST" and path == "/reporting/reports":
            # Reporting v3 returns the existing report ID for a duplicate window/config.
            return response
        if response.status_code in (404, 410) and method == "GET" and path.startswith("/reporting/reports/"):
            raise AmazonAPIError("The requested advertising report is no longer available",
                                 error_code="REPORT_EXPIRED")
        if response.status_code >= 400:
            raise AmazonAPIError(
                f"Advertising API request failed ({response.status_code}) on {method} {url}: {response.text}",
                error_code="ADVERTISING_REQUEST_FAILED",
            )

        return response

    def _campaign_list_payload(self, next_token: str | None = None) -> dict[str, Any]:
        """Build a permissive list payload that returns active and inactive campaigns."""
        payload: dict[str, Any] = {
            # SB v4 caps maxResults at 100 (SP allows more); use the common cap.
            "maxResults": 100,
            "stateFilter": {
                "include": ["ENABLED", "PAUSED", "ARCHIVED"],
            },
        }
        if next_token:
            payload["nextToken"] = next_token
        return payload

    @with_throttle_retry(max_retries=2, base_delay=1.0)
    def list_profiles(self) -> list[dict[str, Any]]:
        """Return Advertising profiles available to the refresh token in this API region."""
        response = self._request("GET", "/v2/profiles")
        payload = response.json()
        if isinstance(payload, list):
            return payload
        return payload.get("profiles") or payload.get("items") or []

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def list_campaigns(self, profile_id: str) -> list[dict[str, Any]]:
        """Return campaigns across SP, SB, and SD for a profile."""
        campaigns: list[dict[str, Any]] = []

        # SP and SB use versioned POST endpoints. Preserve failures from these
        # calls instead of masking them with requests to legacy v2 routes.
        for campaign_type, path, media_type in (
            ("sponsoredProducts", "/sp/campaigns/list", "application/vnd.spCampaign.v3+json"),
            ("sponsoredBrands", "/sb/v4/campaigns/list", "application/vnd.sbcampaignresource.v4+json"),
        ):
            next_token: str | None = None
            seen_tokens = set()
            while True:
                response = self._request(
                    "POST", path, profile_id=profile_id,
                    json_body=self._campaign_list_payload(next_token),
                    headers={"Content-Type": media_type, "Accept": media_type},
                )
                payload = response.json()
                items = payload if isinstance(payload, list) else (
                    payload.get("campaigns")
                    or payload.get("campaignsList")
                    or payload.get("items")
                    or payload.get("content")
                    or []
                )
                for item in items:
                    normalized = dict(item)
                    normalized["campaignType"] = campaign_type
                    campaigns.append(normalized)

                if isinstance(payload, list):
                    break

                next_token = (
                    payload.get("nextToken")
                    or payload.get("nextPageToken")
                    or payload.get("cursorToken")
                )
                if not next_token:
                    break
                if next_token in seen_tokens:
                    raise AmazonAPIError(f"Repeated campaign page token on {path}", error_code="ADS_PAGINATION")
                seen_tokens.add(next_token)

        # SD returns an array, using a zero-based offset rather than a token.
        offset, count = 0, 100
        seen_pages = set()
        while True:
            page = self._request(
                "GET", "/sd/campaigns", profile_id=profile_id,
                params={"startIndex": offset, "count": count},
            ).json()
            if not isinstance(page, list):
                raise AmazonAPIError("Expected a campaign array on /sd/campaigns", error_code="ADS_PAGINATION")
            page_ids = tuple(item.get("campaignId") for item in page)
            if page_ids in seen_pages:
                raise AmazonAPIError("Repeated campaign page on /sd/campaigns", error_code="ADS_PAGINATION")
            seen_pages.add(page_ids)
            campaigns.extend({**item, "campaignType": "sponsoredDisplay"} for item in page)
            if len(page) < count:
                break
            offset += len(page)

        return campaigns

    def _normalize_date_range(self, date_range: Any) -> tuple[date, date]:
        """Accept tuple or dict date ranges."""
        if isinstance(date_range, dict):
            start_date = date_range.get("start_date") or date_range.get("startDate")
            end_date = date_range.get("end_date") or date_range.get("endDate")
        elif isinstance(date_range, (list, tuple)) and len(date_range) == 2:
            start_date, end_date = date_range
        else:
            raise AmazonAPIError(
                "date_range must be a dict or a 2-item tuple/list",
                error_code="INVALID_REPORT_RANGE",
            )

        if isinstance(start_date, str):
            start_date = date.fromisoformat(start_date)
        if isinstance(end_date, str):
            end_date = date.fromisoformat(end_date)

        if not isinstance(start_date, date) or not isinstance(end_date, date):
            raise AmazonAPIError(
                "date_range must contain valid dates",
                error_code="INVALID_REPORT_RANGE",
            )

        if start_date > end_date:
            raise AmazonAPIError(
                "Report start_date must be on or before end_date",
                error_code="INVALID_REPORT_RANGE",
            )

        return start_date, end_date

    def _resolve_report_config(self, report_type: str | dict[str, Any]) -> AdvertisingReportConfig:
        """Resolve a supported report type into a reporting configuration."""
        if isinstance(report_type, dict):
            try:
                return AdvertisingReportConfig(
                    report_type_id=report_type["reportTypeId"],
                    ad_product=report_type["adProduct"],
                    group_by=list(report_type["groupBy"]),
                    columns=list(report_type["columns"]),
                    time_unit=report_type.get("timeUnit", "DAILY"),
                    format=report_type.get("format", "GZIP_JSON"),
                    filters=report_type.get("filters"),
                )
            except KeyError as exc:
                raise AmazonAPIError(
                    f"Unsupported report config missing {exc.args[0]}",
                    error_code="INVALID_REPORT_TYPE",
                ) from exc

        config = DEFAULT_REPORT_CONFIGS.get(report_type)
        if config:
            return config

        raise AmazonAPIError(
            f"Unsupported Advertising report type: {report_type}",
            error_code="INVALID_REPORT_TYPE",
        )

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def request_report(self, profile_id: str, report_type: str | dict[str, Any], date_range: Any) -> str:
        """Request a report with inline throttle retries for callers without a retry queue."""
        return self.request_report_once(profile_id, report_type, date_range)

    def request_report_once(self, profile_id: str, report_type: str | dict[str, Any], date_range: Any) -> str:
        """Submit once so a durable caller can defer a throttle without holding locks."""
        start_date, end_date = self._normalize_date_range(date_range)
        if self.reporting_v1 is not None:
            return self.reporting_v1.submit(profile_id, report_type, start_date, end_date)

        config = self._resolve_report_config(report_type)

        body = {
            "name": f"{config.report_type_id}_{start_date.isoformat()}_{end_date.isoformat()}",
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "configuration": {
                "adProduct": config.ad_product,
                "groupBy": config.group_by,
                "columns": config.columns,
                "reportTypeId": config.report_type_id,
                "timeUnit": config.time_unit,
                "format": config.format,
            },
        }
        if config.filters:
            body["configuration"]["filters"] = config.filters
        response = self._request(
            "POST",
            "/reporting/reports",
            profile_id=profile_id,
            json_body=body,
            # Reporting v3 mandates this versioned media type on report creation.
            headers={"Content-Type": "application/vnd.createasyncreportrequest.v3+json"},
        )
        payload = response.json()
        if response.status_code == 425:
            duplicate = re.search(r"duplicate of\s*:?\s*([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b",
                                  str(payload.get("detail", "")), re.IGNORECASE)
            if duplicate:
                report_id = duplicate.group(1)
                # This ID might predate the local receipt system. Give it the
                # oldest priority until its status supplies Amazon's createdAt.
                self.report_creation_times.setdefault(report_id, datetime(1970, 1, 1, tzinfo=timezone.utc))
                return report_id
            raise AmazonAPIError("Amazon Ads returned a duplicate response without a report ID",
                                 error_code="INVALID_REPORT_ID")
        report_id = payload.get("reportId")
        if not report_id:
            raise AmazonAPIError(
                f"Advertising report request did not return reportId: {payload}",
                error_code="REPORT_CREATE_FAILED",
            )
        return str(report_id)

    def _report_location_if_ready(self, profile_id: str, report_id: str) -> str | None:
        response = self._request("GET", f"/reporting/reports/{report_id}", profile_id=profile_id)
        try:
            payload = response.json()
        except ValueError as exc:
            raise AmazonAPIError("Advertising report status is unreadable", error_code="REPORT_UNKNOWN_STATUS") from exc
        if not isinstance(payload, dict):
            raise AmazonAPIError("Advertising report status is unreadable", error_code="REPORT_UNKNOWN_STATUS")
        if payload.get("createdAt"):
            try:
                created = datetime.fromisoformat(str(payload["createdAt"]).replace("Z", "+00:00"))
                self.report_creation_times[report_id] = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            except ValueError:
                pass  # Keep the original, conservative receipt time.
        status = str(payload.get("status") or payload.get("processingStatus") or "").upper()
        if status in {"COMPLETED", "SUCCESS", "DONE"}:
            location = payload.get("location") or payload.get("url")
            if not location:
                raise AmazonAPIError(f"Advertising report {report_id} completed without a download location",
                                     error_code="REPORT_NO_DOCUMENT")
            return str(location)
        if status in {"FAILED", "FAILURE", "CANCELLED"}:
            raise AmazonAPIError(f"Advertising report {report_id} ended with status {status}",
                                 error_code=f"REPORT_{status}")
        if status in {"PENDING", "PROCESSING", "IN_PROGRESS", "QUEUED"}:
            return None
        raise AmazonAPIError("Advertising report has an unrecognized status", error_code="REPORT_UNKNOWN_STATUS")

    def _poll_report_location(self, profile_id: str, report_id: str) -> str:
        """Wait for a report to complete and return its download URL."""
        poll_interval = settings.AMAZON_ADS_REPORT_POLL_INTERVAL_SECONDS
        max_attempts = settings.AMAZON_ADS_REPORT_POLL_MAX_ATTEMPTS
        for attempt in range(max_attempts):
            location = self._report_location_if_ready(profile_id, report_id)
            if location is not None:
                return location
            if attempt < max_attempts - 1:
                time.sleep(poll_interval)

        raise AmazonAPIError(
            f"Advertising report {report_id} timed out after {max_attempts * poll_interval}s",
            error_code="REPORT_TIMEOUT",
        )

    def _decode_report_content(self, response: httpx.Response) -> Any:
        """Decode report bytes into JSON.

        Detect gzip by magic bytes rather than the Content-Encoding header:
        httpx transparently inflates responses that advertise Content-Encoding,
        whereas the presigned S3 report URL serves raw .gz bytes with no such
        header. The magic-byte check is correct for both and avoids a
        double-decompress crash.
        """
        raw = response.content
        try:
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, OSError, EOFError, zlib.error) as exc:
            raise AmazonAPIError(
                f"Failed to parse Advertising report payload: {exc}",
                error_code="REPORT_PARSE_FAILED",
            ) from exc

    def _download_report_location(self, location: str) -> Any:
        response = self._request(
            "GET",
            location,
            absolute_url=True,
            authenticated=False,
        )
        return self._decode_report_content(response)

    def download_report_if_ready(self, profile_id: str, report_id: str) -> Any:
        """Check status once; a later scheduled run resumes a pending report."""
        if report_id.startswith("v1:"):
            if self.reporting_v1 is None:
                raise AmazonAPIError("Reporting account required", error_code="ADS_PROFILE_CHANGED")
            return self.reporting_v1.download_if_ready(profile_id, report_id)
        # Unprefixed receipts were issued by v3 before cutover. Drain them in place.
        location = self._report_location_if_ready(profile_id, report_id)
        if location is None:
            return None
        payload = self._download_report_location(location)
        if payload is None:
            raise AmazonAPIError("Amazon returned an empty JSON document", error_code="REPORT_PARSE_FAILED")
        return payload

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def download_report(self, profile_id: str, report_id: str) -> Any:
        """Poll until a report is ready, then download and decode the GZIP JSON payload."""
        if report_id.startswith("v1:"):
            for attempt in range(settings.AMAZON_ADS_REPORT_POLL_MAX_ATTEMPTS):
                rows = self.download_report_if_ready(profile_id, report_id)
                if rows is not None:
                    return rows
                if attempt + 1 < settings.AMAZON_ADS_REPORT_POLL_MAX_ATTEMPTS:
                    time.sleep(settings.AMAZON_ADS_REPORT_POLL_INTERVAL_SECONDS)
            raise AmazonAPIError("Advertising report timed out", error_code="REPORT_TIMEOUT")
        return self._download_report_location(self._poll_report_location(profile_id, report_id))
