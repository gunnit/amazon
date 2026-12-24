"""Amazon SP-API client wrapper using python-amazon-sp-api."""
from __future__ import annotations

import csv
import functools
import gzip
import hashlib
import io
import json
import logging
import math
import re
import time
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import chain, takewhile
from typing import Optional, List, Dict, Any
from urllib.parse import quote, unquote

from app.core.amazon.catalog_metrics import catalog_fields, catalog_reference_price
from app.core.amazon.aplus import summarize_aplus_documents

try:
    from sp_api.base import (
        Marketplaces,
        SellingApiException,
        SellingApiRequestThrottledException,
    )
    from sp_api.api import (
        Reports,
        Inventories,
        CatalogItems,
        Products,
        Orders,
        VendorOrders,
    )
except ImportError:  # pragma: no cover - supports local tests without python-amazon-sp-api
    class SellingApiException(Exception):
        pass

    class SellingApiRequestThrottledException(SellingApiException):
        pass

    class _MarketplaceValue:
        def __init__(self, code: str, marketplace_id: str):
            self.code = code
            self.marketplace_id = marketplace_id

    class Marketplaces:
        IT = _MarketplaceValue("IT", "APJ6JRA9NG5V4")
        DE = _MarketplaceValue("DE", "A1PA6795UKMFR9")
        FR = _MarketplaceValue("FR", "A13V1IB3VIYZZH")
        ES = _MarketplaceValue("ES", "A1RKKUPIHCS9HS")
        UK = _MarketplaceValue("UK", "A1F83G8C2ARO7P")
        US = _MarketplaceValue("US", "ATVPDKIKX0DER")
        CA = _MarketplaceValue("CA", "A2EUQ1WTGCTBG2")
        MX = _MarketplaceValue("MX", "A1AM78C64UM0Y8")
        BR = _MarketplaceValue("BR", "A2Q3Y263D00KWC")
        JP = _MarketplaceValue("JP", "A1VC38T7YXB528")
        AU = _MarketplaceValue("AU", "A39IBJ37TRP1C6")
        IN = _MarketplaceValue("IN", "A21TJRUUN4KGV")
        AE = _MarketplaceValue("AE", "A2VIGQ35RCS4UG")
        SG = _MarketplaceValue("SG", "A19VAU5U5O7RUS")
        NL = _MarketplaceValue("NL", "A1805IZSGTT6HS")
        SE = _MarketplaceValue("SE", "A2NODRKZP88ZB9")
        PL = _MarketplaceValue("PL", "A1C3SOZRARQ6R3")
        TR = _MarketplaceValue("TR", "A33AVAJ2PDY3EV")
        BE = _MarketplaceValue("BE", "AMEN7PMS3EDWL")

    Reports = None
    Inventories = None
    CatalogItems = None
    Products = None
    Orders = None
    VendorOrders = None
try:
    from sp_api.api import AplusContent, DataKiosk, Finances, ListingsItems, ProductFees
except ImportError:  # pragma: no cover - supports tests with a minimal sp_api stub
    AplusContent = None
    DataKiosk = None
    Finances = None
    ListingsItems = None
    ProductFees = None
try:
    from sp_api.api import Feeds, ProductTypeDefinitions
except ImportError:  # pragma: no cover - supports tests with a minimal sp_api stub
    Feeds = None
    ProductTypeDefinitions = None

from app.config import settings
from app.core.exceptions import AmazonAPIError

logger = logging.getLogger(__name__)

RETURN_REASON_ALIASES: Dict[str, str] = {
    "damaged": "Damaged",
    "damaged by carrier": "Damaged",
    "defective": "Defective",
    "customer damaged": "Customer Damaged",
    "wrong item": "Wrong Item",
    "wrong item sent": "Wrong Item",
    "not as described": "Not As Described",
    "arrived too late": "Arrived Late",
    "late delivery": "Arrived Late",
    "no longer needed": "No Longer Needed",
    "unwanted item": "No Longer Needed",
    "better price available": "Better Price Available",
    "performance or quality not adequate": "Performance Or Quality Not Adequate",
    "missing parts or accessories": "Missing Parts Or Accessories",
}

# Map country codes to SP-API Marketplace enums
MARKETPLACE_MAP: Dict[str, Marketplaces] = {
    "IT": Marketplaces.IT,
    "DE": Marketplaces.DE,
    "FR": Marketplaces.FR,
    "ES": Marketplaces.ES,
    "UK": Marketplaces.UK,
    "GB": Marketplaces.UK,
    "US": Marketplaces.US,
    "CA": Marketplaces.CA,
    "MX": Marketplaces.MX,
    "BR": Marketplaces.BR,
    "JP": Marketplaces.JP,
    "AU": Marketplaces.AU,
    "IN": Marketplaces.IN,
    "AE": Marketplaces.AE,
    "SG": Marketplaces.SG,
    "NL": Marketplaces.NL,
    "SE": Marketplaces.SE,
    "PL": Marketplaces.PL,
    "TR": Marketplaces.TR,
    "BE": Marketplaces.BE,
}


def resolve_marketplace(country_code: str) -> Marketplaces:
    """Convert a country code to an SP-API Marketplaces enum."""
    mp = MARKETPLACE_MAP.get(country_code.upper())
    if not mp:
        raise AmazonAPIError(
            f"Unsupported marketplace country code: {country_code}",
            error_code="INVALID_MARKETPLACE",
        )
    return mp


MAX_SP_RETRY_AFTER_SECONDS = 30.0


def _next_page_token(response: Any, seen: set[str]) -> Optional[str]:
    """Read a token once per query from an SDK response or the raw Amazon envelope."""
    # python-amazon-sp-api 1.7.1 moves top-level pagination out of payload.
    if isinstance(response, Mapping):
        payload = response.get("payload", response)
        pagination = response.get("pagination")
        token = response.get("nextToken")
    else:
        payload = response.payload
        pagination = getattr(response, "pagination", None)
        token = getattr(response, "next_token", None)
    if isinstance(payload, Mapping):
        if pagination is None:
            pagination = payload.get("pagination")
        if token is None:
            token = payload.get("nextToken", payload.get("NextToken"))
    if pagination is not None:
        if not isinstance(pagination, Mapping):
            raise AmazonAPIError("Invalid Amazon pagination", error_code="INVALID_PAGINATION")
        token = pagination.get("nextToken", token)
    if token is None:
        return None
    if not isinstance(token, str) or not token.strip() or token in seen:
        raise AmazonAPIError("Invalid or repeated Amazon pagination token", error_code="INVALID_PAGINATION")
    seen.add(token)
    return token


def with_throttle_retry(max_retries: int = 3, base_delay: float = 2.0):
    """Decorator for retrying on SP-API throttling exceptions with exponential backoff."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except SellingApiRequestThrottledException as e:
                    last_exc = e
                    if attempt == max_retries:
                        break
                    backoff = base_delay * (2 ** attempt)
                    # The SDK passes requests' case-insensitive header mapping.
                    # Bound provider-directed sleeps in synchronous workers.
                    headers = getattr(e, "headers", None) or {}
                    retry_after = headers.get("Retry-After") if isinstance(headers, Mapping) else None
                    if retry_after:
                        try:
                            retry_after = float(retry_after)
                            if math.isfinite(retry_after) and retry_after > 0:
                                backoff = max(backoff, min(retry_after, MAX_SP_RETRY_AFTER_SECONDS))
                        except (ValueError, TypeError, OverflowError):
                            pass
                    logger.warning(
                        f"SP-API throttled on {func.__name__}, "
                        f"attempt {attempt + 1}/{max_retries}, "
                        f"retrying in {backoff:.1f}s"
                    )
                    time.sleep(backoff)
                except SellingApiException as e:
                    raise AmazonAPIError(
                        f"SP-API error on {func.__name__}: {e}",
                        error_code=getattr(e, "code", None) or "SP_API_ERROR",
                    ) from e
            raise AmazonAPIError(
                f"SP-API throttled after {max_retries} retries on {func.__name__}: {last_exc}",
                error_code="THROTTLED",
            )

        return wrapper
    return decorator


class _ReportReader(io.RawIOBase):
    """Adapt HTTP chunks for bounded reads from gzip and ijson."""

    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.pending = memoryview(b"")
        self.digest = hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buf):
        if not self.pending:
            self.pending = memoryview(next(self.chunks, b""))
            self.digest.update(self.pending)
        count = min(len(buf), len(self.pending))
        buf[:count] = self.pending[:count]
        self.pending = self.pending[count:]
        return count


class SPAPIClient:
    """Synchronous SP-API client for use in Celery workers."""

    def __init__(self, credentials: dict, marketplace: Marketplaces, account_type: str = "seller"):
        self.marketplace = marketplace
        self.credentials = credentials
        self.account_type = account_type  # "seller" or "vendor"

        # Build kwargs for SP-API constructors
        self._api_kwargs: Dict[str, Any] = {
            "marketplace": self.marketplace,
            "refresh_token": credentials["refresh_token"],
            "credentials": {
                "lwa_app_id": credentials.get("lwa_app_id"),
                "lwa_client_secret": credentials.get("lwa_client_secret"),
            },
        }

        # Add AWS credentials only if provided
        aws_access = credentials.get("aws_access_key")
        aws_secret = credentials.get("aws_secret_key")
        role_arn = credentials.get("role_arn")
        if aws_access and aws_secret and role_arn:
            self._api_kwargs["credentials"]["aws_access_key"] = aws_access
            self._api_kwargs["credentials"]["aws_secret_key"] = aws_secret
            self._api_kwargs["credentials"]["role_arn"] = role_arn

    @property
    def is_vendor(self) -> bool:
        return self.account_type == "vendor"

    def _reports_api(self) -> Reports:
        if Reports is None:
            raise AmazonAPIError("Reports API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Reports(**self._api_kwargs)

    def _inventories_api(self) -> Inventories:
        if Inventories is None:
            raise AmazonAPIError("Inventories API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Inventories(**self._api_kwargs)

    def _catalog_api(self, version: str = "2022-04-01") -> CatalogItems:
        if CatalogItems is None:
            raise AmazonAPIError("Catalog Items API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return CatalogItems(**self._api_kwargs, version=version)

    def _products_api(self) -> Products:
        if Products is None:
            raise AmazonAPIError("Products API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Products(**self._api_kwargs)

    def _orders_api(self) -> Orders:
        if Orders is None:
            raise AmazonAPIError("Orders API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Orders(**self._api_kwargs, timeout=30)

    def _vendor_orders_api(self) -> VendorOrders:
        if VendorOrders is None:
            raise AmazonAPIError("Vendor Orders API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return VendorOrders(**self._api_kwargs)

    def _listings_api(self) -> ListingsItems:
        if ListingsItems is None:
            raise AmazonAPIError("Listings Items API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return ListingsItems(**self._api_kwargs)

    def _feeds_api(self) -> Feeds:
        if Feeds is None:
            raise AmazonAPIError("Feeds API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Feeds(**self._api_kwargs)

    def _product_type_definitions_api(self) -> ProductTypeDefinitions:
        if ProductTypeDefinitions is None:
            raise AmazonAPIError("Product Type Definitions API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return ProductTypeDefinitions(**self._api_kwargs)

    def _product_fees_api(self) -> ProductFees:
        if ProductFees is None:
            raise AmazonAPIError("Product Fees API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return ProductFees(**self._api_kwargs)

    def _aplus_content_api(self) -> AplusContent:
        if AplusContent is None:
            raise AmazonAPIError("A+ Content API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return AplusContent(**self._api_kwargs)

    def _finances_api(self) -> Finances:
        if Finances is None:
            raise AmazonAPIError("Finances API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return Finances(**self._api_kwargs)

    def _data_kiosk_api(self) -> DataKiosk:
        if DataKiosk is None:
            raise AmazonAPIError("Data Kiosk API client is not available in installed sp_api package", error_code="API_CLIENT_UNAVAILABLE")
        return DataKiosk(**self._api_kwargs)

    @staticmethod
    def _format_datetime(value: date | datetime | str) -> str:
        """Format a date-like value for SP-API request parameters."""
        if isinstance(value, date) and not isinstance(value, datetime):
            value = datetime.combine(value, datetime.min.time())
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            else:
                value = value.astimezone(timezone.utc)
            return value.isoformat().replace("+00:00", "Z")
        return str(value)

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _create_report_request(self, api: Reports, **create_params) -> Dict[str, Any]:
        """Create a report and return the raw payload."""
        return api.create_report(**create_params).payload

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _get_report_status(self, api: Reports, report_id: str) -> Dict[str, Any]:
        """Fetch the current processing status for a report."""
        return api.get_report(report_id).payload

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _download_report_document(self, api: Reports, document_id: str) -> Dict[str, Any]:
        """Download a report document and return the raw payload."""
        return api.get_report_document(document_id, download=True).payload

    def _describe_failed_report(self, api: Reports, status_payload: Dict[str, Any]) -> str:
        """Build a human-readable reason for a FATAL/CANCELLED report.

        Amazon attaches the actual failure reason (e.g. "data not yet available")
        to the report document even when processing ends in FATAL. Download it so
        the reason shows up in logs/errors instead of an opaque status."""
        document_id = status_payload.get("reportDocumentId")
        if not document_id:
            return ""
        try:
            payload = self._download_report_document(api, document_id)
            text = self._extract_report_document_text(payload).strip()
        except Exception as exc:  # best-effort: never mask the original failure
            return f" (could not read failure document: {exc})"
        if not text:
            return ""
        try:
            parsed = json.loads(text)
            detail = parsed.get("errorDetails") or parsed.get("messages") or parsed
            text = json.dumps(detail) if not isinstance(detail, str) else detail
        except (json.JSONDecodeError, TypeError):
            pass
        return f" Reason: {text[:1000]}"

    @staticmethod
    def _normalize_report_key(value: Optional[str]) -> str:
        """Normalize report headers for easier lookups."""
        cleaned = (value or "").strip().lstrip("\ufeff").lower()
        return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")

    @classmethod
    def _pick_report_value(cls, row: Dict[str, Any], *keys: str) -> Any:
        """Return the first populated value for a set of possible report keys."""
        for key in keys:
            value = row.get(cls._normalize_report_key(key))
            if value not in (None, ""):
                return value
        return None

    @staticmethod
    def _parse_int(value: Any) -> int:
        """Parse an integer-like report value, defaulting blanks to zero."""
        if value in (None, ""):
            return 0
        try:
            return int(Decimal(str(value).strip()))
        except Exception:
            return 0

    @staticmethod
    def _normalize_text_label(value: Any) -> Optional[str]:
        """Normalize free-form text from reports while preserving meaning."""
        if value in (None, ""):
            return None
        cleaned = re.sub(r"\s+", " ", str(value).strip())
        return cleaned or None

    @classmethod
    def _normalize_asin(cls, value: Any) -> Optional[str]:
        """Normalize ASIN-like identifiers for consistent storage."""
        label = cls._normalize_text_label(value)
        if not label:
            return None
        return label.upper()

    @classmethod
    def _normalize_return_reason(cls, value: Any) -> Optional[str]:
        """Canonicalize common return-reason variants for analytics."""
        label = cls._normalize_text_label(value)
        if not label:
            return None

        lookup_key = re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()
        if lookup_key in RETURN_REASON_ALIASES:
            return RETURN_REASON_ALIASES[lookup_key]

        if label.isupper() or label.islower():
            return label.replace("_", " ").replace("-", " ").title()
        return label

    @staticmethod
    def _parse_report_date(value: Any) -> Optional[date]:
        """Parse a date from delimited report content."""
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value

        text = str(value).strip()
        if not text:
            return None

        # Merchant-fulfilled returns use English month names even in EU
        # marketplaces. Parse them independently of the host's LC_TIME.
        named = re.fullmatch(r"([0-9]{1,2})-([A-Za-z]{3})-([0-9]{4})", text)
        if named:
            months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
            day, month, year = named.groups()
            try:
                return date(int(year), months.index(month.lower()) + 1, int(day))
            except ValueError:
                return None

        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            pass

        iso_candidate = text[:10]
        try:
            return date.fromisoformat(iso_candidate)
        except ValueError:
            pass

        for fmt in (
            "%m/%d/%Y",
            "%m/%d/%Y %H:%M:%S",
            "%d/%m/%Y",
            "%d/%m/%Y %H:%M:%S",
            "%d-%m-%Y",
            "%d-%m-%Y %H:%M:%S",
            "%Y/%m/%d",
            "%Y/%m/%d %H:%M:%S",
        ):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        return None

    def _extract_report_document_text(self, report_data: Any) -> str:
        """Extract report text from a downloaded document payload."""
        document = report_data
        if isinstance(report_data, dict):
            document = report_data.get("document", report_data)

        if isinstance(document, str):
            return document

        if isinstance(document, (bytes, bytearray)):
            for encoding in ("utf-8-sig", "utf-8", "iso-8859-1"):
                try:
                    return document.decode(encoding)
                except Exception:
                    continue

        raise AmazonAPIError(
            f"Unsupported report document payload type: {type(document).__name__}",
            error_code="REPORT_PARSE_FAILED",
        )

    def _parse_delimited_report_rows(self, document_text: str) -> List[Dict[str, str]]:
        """Parse TSV/CSV report contents into normalized dict rows."""
        sample = document_text[:4096]
        delimiter = "\t" if "\t" in sample else ","
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters="\t,;")
            delimiter = dialect.delimiter
        except csv.Error:
            pass

        reader = csv.DictReader(io.StringIO(document_text), delimiter=delimiter)
        if not reader.fieldnames:
            return []

        rows: List[Dict[str, str]] = []
        for raw_row in reader:
            row = {
                self._normalize_report_key(key): (value.strip() if isinstance(value, str) else value)
                for key, value in raw_row.items()
                if key
            }
            if any(value not in (None, "") for value in row.values()):
                rows.append(row)
        return rows

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def smoke_test(self) -> dict:
        """Check the Reports access needed for the account's primary sync.

        Procurement and Seller Orders have separate permissions. Neither
        should block retail analytics when its permission is missing.
        """
        try:
            report = "GET_VENDOR_SALES_REPORT" if self.is_vendor else "GET_SALES_AND_TRAFFIC_REPORT"
            response = self._reports_api().get_reports(
                reportTypes=[report], marketplaceIds=[self.marketplace.marketplace_id], pageSize=1,
            )
            if not isinstance((response.payload or {}).get("reports"), list):
                raise ValueError("Missing reports collection")
            return {
                "status": "ok",
                "report_type": report,
                "marketplace": self.marketplace.name,
                "account_type": self.account_type,
                "timestamp": datetime.utcnow().isoformat(),
            }
        except SellingApiRequestThrottledException:
            raise  # Let the retry decorator handle it
        except Exception as e:
            raise AmazonAPIError(
                f"SP-API authentication failed: {e}",
                error_code="AUTH_FAILED",
            ) from e

    def request_and_download_report(
        self,
        report_type: str,
        start_date: date,
        end_date: date,
        report_options: Optional[dict] = None,
    ) -> dict:
        """Request a report, poll until done, and download the result."""
        api = self._reports_api()
        doc_id = self._poll_report_document_id(
            api, report_type, start_date, end_date, report_options
        )
        return self._download_report_document(api, doc_id)

    def _poll_report_document_id(
        self,
        api: Reports,
        report_type: str,
        start_date: date,
        end_date: date,
        report_options: Optional[dict] = None,
    ) -> str:
        """Request a report and poll until DONE; return the document id."""
        create_params = {
            "reportType": report_type,
            "dataStartTime": start_date.isoformat(),
            "dataEndTime": end_date.isoformat(),
            "marketplaceIds": [self.marketplace.marketplace_id],
        }
        if report_options:
            create_params["reportOptions"] = report_options

        # Create report
        logger.info(f"Creating report {report_type} for {start_date} to {end_date}")
        create_payload = self._create_report_request(api, **create_params)
        report_id = create_payload.get("reportId")
        if not report_id:
            raise AmazonAPIError(
                f"No reportId returned when creating {report_type}",
                error_code="REPORT_CREATE_FAILED",
            )

        # Poll for completion
        poll_interval = settings.SP_API_REPORT_POLL_INTERVAL_SECONDS
        max_attempts = settings.SP_API_REPORT_POLL_MAX_ATTEMPTS
        for attempt in range(max_attempts):
            time.sleep(poll_interval)
            status_payload = self._get_report_status(api, report_id)
            status = status_payload.get("processingStatus")
            logger.debug(
                f"Report {report_id} status: {status} (attempt {attempt + 1}/{max_attempts})"
            )

            if status == "DONE":
                doc_id = status_payload.get("reportDocumentId")
                if not doc_id:
                    raise AmazonAPIError(
                        f"Report {report_id} DONE but no reportDocumentId",
                        error_code="REPORT_NO_DOCUMENT",
                    )
                return doc_id
            elif status in ("FATAL", "CANCELLED"):
                reason = self._describe_failed_report(api, status_payload)
                logger.warning(
                    "Report %s (%s) ended with status %s.%s",
                    report_id,
                    report_type,
                    status,
                    reason,
                )
                raise AmazonAPIError(
                    f"Report {report_id} ended with status {status}.{reason}",
                    error_code=f"REPORT_{status}",
                )

        raise AmazonAPIError(
            f"Report {report_id} timed out after {max_attempts * poll_interval}s",
            error_code="REPORT_TIMEOUT",
        )

    def _request_report_document_meta(
        self,
        report_type: str,
        start_date: date,
        end_date: date,
        report_options: Optional[dict] = None,
    ) -> dict:
        """Request a report and return the document METADATA (url, compression)
        without loading its content into memory."""
        api = self._reports_api()
        doc_id = self._poll_report_document_id(
            api, report_type, start_date, end_date, report_options
        )
        return {**api.get_report_document(doc_id).payload, "reportDocumentId": doc_id}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _data_kiosk_create_query(self, query: str, token: Optional[str]) -> Dict[str, Any]:
        return self._data_kiosk_api().create_query(query=query, pagination_token=token).payload

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _data_kiosk_get_query(self, query_id: str) -> Dict[str, Any]:
        response = self._data_kiosk_api().get_query(query_id)
        # python-amazon-sp-api separates top-level pagination from payload.
        payload = dict(response.payload)
        if getattr(response, "pagination", None):
            payload["pagination"] = response.pagination
        return payload

    def _data_kiosk_document_text(self, document_id: str) -> str:
        response = self._data_kiosk_api().get_document(document_id, download=True)
        content = (response.payload or {}).get("document") or b""
        if isinstance(content, bytes):
            try:
                content = content.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise AmazonAPIError("Invalid Data Kiosk encoding", error_code="DATA_KIOSK_INVALID") from exc
        if not isinstance(content, str) or not content.strip():
            raise AmazonAPIError("Missing Data Kiosk document content", error_code="DATA_KIOSK_INVALID")
        return content

    def run_data_kiosk_query(self, query: str) -> List[Dict[str, Any]]:
        """Submit a Data Kiosk GraphQL query, poll until done, return JSONL rows.

        Mirrors request_and_download_report: same poll settings, same error
        taxonomy. A DONE query without a data document means an empty result
        set (e.g. no sales in the window) and returns []."""
        rows = []
        token = None
        seen = set()
        while True:
            page = self._data_kiosk_page(query, token)
            document_id = page.get("dataDocumentId")
            if document_id:
                text = self._data_kiosk_document_text(document_id)
                for line in text.splitlines():
                    if line.strip():
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError as exc:
                            raise AmazonAPIError("Invalid Data Kiosk JSONL", error_code="DATA_KIOSK_INVALID") from exc
                        if not isinstance(row, dict):
                            raise AmazonAPIError("Invalid Data Kiosk row", error_code="DATA_KIOSK_INVALID")
                        rows.append(row)
            token = _next_page_token(page, seen)
            if not token:
                return rows

    def _data_kiosk_page(self, query: str, token: Optional[str]) -> Dict[str, Any]:
        create_payload = self._data_kiosk_create_query(query, token)
        query_id = create_payload.get("queryId")
        if not query_id:
            raise AmazonAPIError(
                "No queryId returned when creating Data Kiosk query",
                error_code="DATA_KIOSK_CREATE_FAILED",
            )

        poll_interval = settings.SP_API_REPORT_POLL_INTERVAL_SECONDS
        max_attempts = settings.SP_API_REPORT_POLL_MAX_ATTEMPTS
        for attempt in range(max_attempts):
            time.sleep(poll_interval)
            status_payload = self._data_kiosk_get_query(query_id)
            status = status_payload.get("processingStatus")
            logger.debug(
                f"Data Kiosk query {query_id} status: {status} "
                f"(attempt {attempt + 1}/{max_attempts})"
            )

            if status == "DONE":
                if status_payload.get("errorDocumentId"):
                    raise AmazonAPIError("Data Kiosk returned query errors", error_code="DATA_KIOSK_INVALID")
                return status_payload

            if status in ("FATAL", "CANCELLED"):
                detail = ""
                error_document_id = status_payload.get("errorDocumentId")
                if error_document_id:
                    try:
                        detail = " " + self._data_kiosk_document_text(error_document_id)[:500]
                    except Exception:
                        pass
                raise AmazonAPIError(
                    f"Data Kiosk query {query_id} ended with status {status}.{detail}",
                    error_code=f"DATA_KIOSK_{status}",
                )

        raise AmazonAPIError(
            f"Data Kiosk query {query_id} timed out after {max_attempts * poll_interval}s",
            error_code="DATA_KIOSK_TIMEOUT",
        )

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_sales_report(self, start_date: date, end_date: date) -> Dict[str, List[Dict]]:
        """Get sales and traffic report data (by date and by ASIN)."""
        report_data = self.request_and_download_report(
            report_type="GET_SALES_AND_TRAFFIC_REPORT",
            start_date=start_date,
            end_date=end_date,
            report_options={
                "dateGranularity": "DAY",
                "asinGranularity": "CHILD",
            },
        )

        # The downloaded report may be:
        # 1) raw JSON string
        # 2) metadata dict with JSON payload inside "document"
        if isinstance(report_data, str):
            report_data = json.loads(report_data)
        elif isinstance(report_data, dict) and "document" in report_data:
            document = report_data.get("document")
            if isinstance(document, (bytes, bytearray)):
                document = document.decode("utf-8")
            if isinstance(document, str):
                report_data = json.loads(document)
            elif isinstance(document, dict):
                report_data = document

        by_date = report_data.get("salesAndTrafficByDate", [])
        by_asin = report_data.get("salesAndTrafficByAsin", [])

        logger.info(
            f"Sales report returned {len(by_date)} daily rows and {len(by_asin)} ASIN rows"
        )
        return {"by_date": by_date, "by_asin": by_asin}

    @with_throttle_retry(max_retries=1, base_delay=180.0)
    def _orders_page(self, api, params):
        # The pinned SDK exposes only v0 helpers. Reuse its authenticated
        # GET transport, including the configured regional endpoint. Retry
        # only this page (default searchOrders refill is 0.0056 requests/s).
        from app.core.amazon.seller_orders import ORDERS_PATH

        return api._request(ORDERS_PATH, params=dict(params), add_marketplace=False)

    def fetch_orders(
        self,
        created_after: datetime,
        created_before: datetime,
        *,
        by_update: bool = False,
    ) -> List[Dict[str, Any]]:
        """Read all searchOrders pages by purchase time or last update."""
        from app.core.amazon.seller_orders import normalize_order

        if self.is_vendor:
            raise AmazonAPIError(
                "Orders API is only available for seller accounts",
                error_code="UNSUPPORTED_ACCOUNT_TYPE",
            )

        api = self._orders_api()
        marketplace = self.marketplace.marketplace_id
        prefix = "lastUpdated" if by_update else "created"
        params = {
            prefix + "After": self._format_datetime(created_after),
            prefix + "Before": self._format_datetime(created_before),
            "marketplaceIds": marketplace,
            "includedData": "FULFILLMENT" if by_update else "FULFILLMENT,PROCEEDS",
        }
        all_orders = []
        seen = set()
        while True:
            response = self._orders_page(api, params)
            orders = (response.payload or {}).get("orders")
            if not isinstance(orders, list):
                raise AmazonAPIError("Missing Seller orders collection", error_code="INVALID_ORDER")
            all_orders.extend(normalize_order(order, marketplace, status_only=by_update) for order in orders)
            token = _next_page_token(response, seen)
            if not token:
                return all_orders
            # Preserve filters on every page, including the date dimension.
            params["paginationToken"] = token

    def fetch_inventory_report(self) -> List[Dict[str, Any]]:
        """Fetch and parse the FBA inventory report via the Reports API."""
        api = self._reports_api()
        report_type = "GET_FBA_MYI_ALL_INVENTORY_DATA"

        logger.info("Creating inventory report %s", report_type)
        create_payload = self._create_report_request(
            api,
            reportType=report_type,
            marketplaceIds=[self.marketplace.marketplace_id],
        )
        report_id = create_payload.get("reportId")
        if not report_id:
            raise AmazonAPIError(
                f"No reportId returned when creating {report_type}",
                error_code="REPORT_CREATE_FAILED",
            )

        delay_seconds = 2.0
        max_delay_seconds = float(max(settings.SP_API_REPORT_POLL_INTERVAL_SECONDS, 2))
        max_attempts = settings.SP_API_REPORT_POLL_MAX_ATTEMPTS

        for attempt in range(max_attempts):
            time.sleep(delay_seconds)
            status_payload = self._get_report_status(api, report_id)
            status = status_payload.get("processingStatus")
            logger.debug(
                "Inventory report %s status: %s (attempt %s/%s)",
                report_id,
                status,
                attempt + 1,
                max_attempts,
            )

            if status == "DONE":
                document_id = status_payload.get("reportDocumentId")
                if not document_id:
                    raise AmazonAPIError(
                        f"Inventory report {report_id} completed without a document ID",
                        error_code="REPORT_NO_DOCUMENT",
                    )
                report_payload = self._download_report_document(api, document_id)
                document_text = self._extract_report_document_text(report_payload)
                rows = self._parse_delimited_report_rows(document_text)

                items: List[Dict[str, Any]] = []
                for row in rows:
                    asin = (row.get("asin") or "").strip()
                    if not asin:
                        continue

                    working_inbound = self._parse_int(row.get("afn-inbound-working-quantity"))
                    shipped_inbound = self._parse_int(row.get("afn-inbound-shipped-quantity"))
                    receiving_inbound = self._parse_int(row.get("afn-inbound-receiving-quantity"))
                    inbound_quantity = (
                        self._parse_int(row.get("inbound-quantity"))
                        if row.get("inbound-quantity") not in (None, "")
                        else working_inbound + shipped_inbound + receiving_inbound
                    )

                    items.append(
                        {
                            "asin": asin,
                            "sku": row.get("sku") or row.get("seller-sku"),
                            "fnsku": row.get("fnsku") or row.get("fn-sku"),
                            "fulfillment_channel": row.get("fulfillment-channel") or "AFN",
                            "quantity": self._parse_int(
                                row.get("afn-fulfillable-quantity") or row.get("quantity")
                            ),
                            "reserved_quantity": self._parse_int(
                                row.get("afn-reserved-quantity") or row.get("reserved-quantity")
                            ),
                            "inbound_working_quantity": working_inbound + receiving_inbound,
                            "inbound_shipped_quantity": shipped_inbound,
                            "inbound_quantity": inbound_quantity,
                        }
                    )

                logger.info("Inventory report returned %d rows", len(items))
                return items

            if status == "DONE_NO_DATA":
                logger.info("Inventory report %s completed with no data", report_id)
                return []

            if status in ("FATAL", "CANCELLED"):
                reason = self._describe_failed_report(api, status_payload)
                logger.warning(
                    "Inventory report %s ended with status %s.%s", report_id, status, reason
                )
                raise AmazonAPIError(
                    (
                        "Amazon did not generate the FBA inventory report "
                        f"GET_FBA_MYI_ALL_INVENTORY_DATA for marketplace {self.marketplace.marketplace_id}. "
                        f"Report {report_id} ended with status {status}.{reason}"
                    ),
                    error_code=f"INVENTORY_REPORT_{status}",
                )

            delay_seconds = min(delay_seconds * 2, max_delay_seconds)

        raise AmazonAPIError(
            f"Inventory report {report_id} timed out after {max_attempts} polling attempts",
            error_code="REPORT_TIMEOUT",
        )

    def fetch_returns_report(self) -> List[Dict[str, Any]]:
        """Fetch and parse the FBA customer returns report via the Reports API."""
        if self.is_vendor:
            raise AmazonAPIError(
                "Returns report is only available for seller accounts",
                error_code="UNSUPPORTED_ACCOUNT_TYPE",
            )

        api = self._reports_api()
        report_type = "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA"

        logger.info("Creating returns report %s", report_type)
        create_payload = self._create_report_request(
            api,
            reportType=report_type,
            marketplaceIds=[self.marketplace.marketplace_id],
        )
        report_id = create_payload.get("reportId")
        if not report_id:
            raise AmazonAPIError(
                f"No reportId returned when creating {report_type}",
                error_code="REPORT_CREATE_FAILED",
            )

        delay_seconds = 2.0
        max_delay_seconds = float(max(settings.SP_API_REPORT_POLL_INTERVAL_SECONDS, 2))
        max_attempts = settings.SP_API_REPORT_POLL_MAX_ATTEMPTS

        for attempt in range(max_attempts):
            time.sleep(delay_seconds)
            status_payload = self._get_report_status(api, report_id)
            status = status_payload.get("processingStatus")
            logger.debug(
                "Returns report %s status: %s (attempt %s/%s)",
                report_id,
                status,
                attempt + 1,
                max_attempts,
            )

            if status == "DONE":
                document_id = status_payload.get("reportDocumentId")
                if not document_id:
                    raise AmazonAPIError(
                        f"Returns report {report_id} completed without a document ID",
                        error_code="REPORT_NO_DOCUMENT",
                    )

                report_payload = self._download_report_document(api, document_id)
                document_text = self._extract_report_document_text(report_payload)
                rows = self._parse_delimited_report_rows(document_text)

                returns: List[Dict[str, Any]] = []
                for row in rows:
                    return_date = self._parse_report_date(
                        self._pick_report_value(
                            row,
                            "return-date",
                            "return-request-date",
                            "return date",
                        )
                    )
                    if return_date is None:
                        logger.debug("Skipping return row without return date: %s", row)
                        continue

                    returns.append(
                        {
                            "amazon_order_id": self._normalize_text_label(
                                self._pick_report_value(row, "amazon-order-id", "order-id", "order id")
                            ),
                            "asin": self._normalize_asin(self._pick_report_value(row, "asin")),
                            "sku": self._normalize_text_label(self._pick_report_value(row, "sku", "seller-sku")),
                            "return_date": return_date,
                            "quantity": self._parse_int(
                                self._pick_report_value(row, "quantity", "quantity-returned")
                            ),
                            "reason": self._normalize_return_reason(
                                self._pick_report_value(row, "reason", "return-reason")
                            ),
                            "disposition": self._normalize_text_label(
                                self._pick_report_value(row, "disposition", "status")
                            ),
                            "detailed_disposition": self._normalize_text_label(
                                self._pick_report_value(
                                    row,
                                    "detailed-disposition",
                                    "detailed disposition",
                                )
                            ),
                        }
                    )

                logger.info("Returns report returned %d normalized rows", len(returns))
                return returns

            if status == "DONE_NO_DATA":
                logger.info("Returns report %s completed with no data", report_id)
                return []

            if status in ("FATAL", "CANCELLED"):
                reason = self._describe_failed_report(api, status_payload)
                logger.warning(
                    "Returns report %s ended with status %s.%s", report_id, status, reason
                )
                raise AmazonAPIError(
                    f"Returns report {report_id} ended with status {status}.{reason}",
                    error_code=f"REPORT_{status}",
                )

            delay_seconds = min(delay_seconds * 2, max_delay_seconds)

        raise AmazonAPIError(
            f"Returns report {report_id} timed out after {max_attempts} polling attempts",
            error_code="REPORT_TIMEOUT",
        )

    def fetch_mfn_returns_report(
        self, start_date: date, end_date: date
    ) -> List[Dict[str, Any]]:
        """Fetch and parse the merchant-fulfilled returns flat file.

        The FBA returns report is permanently CANCELLED for MFN-only sellers;
        this date-ranged report is the MFN counterpart and returns the same
        normalized row shape as fetch_returns_report."""
        if self.is_vendor:
            raise AmazonAPIError(
                "Returns report is only available for seller accounts",
                error_code="UNSUPPORTED_ACCOUNT_TYPE",
            )

        report_data = self.request_and_download_report(
            report_type="GET_FLAT_FILE_RETURNS_DATA_BY_RETURN_DATE",
            start_date=start_date,
            end_date=end_date,
        )
        document_text = self._extract_report_document_text(report_data)
        rows = self._parse_delimited_report_rows(document_text)

        returns: List[Dict[str, Any]] = []
        for row in rows:
            return_date = self._parse_report_date(
                self._pick_report_value(row, "return-request-date", "return-date")
            )
            if return_date is None:
                logger.debug("Skipping MFN return row without return date: %s", row)
                continue

            returns.append(
                {
                    "amazon_order_id": self._normalize_text_label(
                        self._pick_report_value(row, "order-id", "amazon-order-id")
                    ),
                    "asin": self._normalize_asin(self._pick_report_value(row, "asin")),
                    "sku": self._normalize_text_label(
                        self._pick_report_value(row, "merchant-sku", "sku", "seller-sku")
                    ),
                    "return_date": return_date,
                    "quantity": self._parse_int(
                        self._pick_report_value(row, "return-quantity", "quantity")
                    )
                    or 1,
                    "reason": self._normalize_return_reason(
                        self._pick_report_value(row, "return-reason", "reason")
                    ),
                    "disposition": self._normalize_text_label(
                        self._pick_report_value(row, "resolution")
                    ),
                    "detailed_disposition": None,
                }
            )

        logger.info("MFN returns report returned %d normalized rows", len(returns))
        return returns

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_inventory_summaries(self) -> List[Dict]:
        """Get FBA inventory summaries with pagination."""
        api = self._inventories_api()
        all_items = []
        next_token = None
        seen_tokens = set()

        while True:
            kwargs = {
                "details": True,
                "granularityType": "Marketplace",
                "granularityId": self.marketplace.marketplace_id,
                "marketplaceIds": [self.marketplace.marketplace_id],
            }
            if next_token:
                kwargs["nextToken"] = next_token

            response = api.get_inventory_summary_marketplace(**kwargs)
            payload = response.payload

            items = payload.get("inventorySummaries", [])
            all_items.extend(items)

            next_token = _next_page_token(response, seen_tokens)
            if not next_token:
                break

        logger.info(f"Inventory returned {len(all_items)} items")
        return all_items

    def get_catalog_item_details(self, asin: str) -> Optional[Dict]:
        """Best-effort lookup. Let quota failures reach the retry loop first."""
        try:
            return self._request_catalog_details(asin)
        except Exception as e:
            logger.warning(f"Failed to get catalog details for {asin}: {e}")
            return None

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _request_catalog_details(self, asin: str) -> Optional[Dict]:
        response = self._catalog_api().get_catalog_item(
            asin=asin,
            marketplaceIds=self.marketplace.marketplace_id,
            includedData=["summaries", "salesRanks", "classifications", "attributes"],
        )
        item = response.payload
        return item if isinstance(item, dict) and item.get("asin") == asin else None

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_catalog_item_full(self, asin: str) -> Optional[Dict]:
        """Catalog item with every section the catalogue monitor reads.

        Unlike ``get_catalog_item_details`` this raises ``AmazonAPIError`` on
        non-throttle failures so a scan can tell "unreadable" from "empty".
        """
        api = self._catalog_api()
        response = api.get_catalog_item(
            asin=asin,
            marketplaceIds=self.marketplace.marketplace_id,
            includedData=[
                "attributes", "images", "relationships", "summaries",
                "classifications", "productTypes", "salesRanks", "identifiers",
            ],
        )
        return response.payload

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_catalog_metrics_batch(self, asins: list[str], *, full: bool = False) -> dict[str, dict]:
        """Amazon Catalog Items accepts up to 20 comma-separated ASINs per request."""
        if not asins:
            return {}
        if len(asins) > 20:
            raise ValueError("Catalog Items supports at most 20 identifiers")
        requested = {asin for asin in asins if re.fullmatch(r"[A-Z0-9]{10}", asin)}
        if not requested:
            return {}
        response = self._catalog_api().search_catalog_items(
            identifiers=",".join(sorted(requested)), identifiersType="ASIN",
            marketplaceIds=self.marketplace.marketplace_id, pageSize=20,
            includedData=("summaries,attributes,salesRanks,classifications,images,relationships,productTypes,identifiers"
                          if full else "summaries,attributes,salesRanks,classifications"),
        )
        return {row["asin"]: row for row in (response.payload or {}).get("items", [])
                if isinstance(row, dict) and row.get("asin") in requested}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_competitive_pricing(self, asin: str) -> Optional[Decimal]:
        """Get competitive pricing for a product."""
        try:
            if self.is_vendor:
                return None

            api = self._products_api()
            response = api.get_competitive_pricing_for_asins([asin])
            price = self._extract_price_amount(response.payload)
            if price is not None:
                return price

            # Fallback: lowest offers by ASIN often contain pricing when
            # competitive pricing does not expose it in CompetitivePrices.
            offers_response = api.get_item_offers(asin=asin, item_condition="New")
            price = self._extract_price_amount(offers_response.payload)
            if price is not None:
                return price

            return None
        except SellingApiRequestThrottledException:
            raise
        except AmazonAPIError:
            raise
        except Exception as e:
            logger.warning(f"Failed to get competitive pricing for {asin}: {e}")
            return None

    @staticmethod
    def _extract_asin_from_payload(payload: Any) -> Optional[str]:
        """Extract an ASIN from Product Pricing or batch-offers payload fragments."""
        if not isinstance(payload, dict):
            return None

        for key in ("ASIN", "asin", "Asin"):
            asin = payload.get(key)
            if isinstance(asin, str) and asin.strip():
                return asin.strip().upper()

        identifiers = payload.get("Identifiers")
        if isinstance(identifiers, dict):
            marketplace_asin = (
                identifiers.get("MarketplaceASIN")
                or identifiers.get("MarketplaceAsin")
                or identifiers.get("marketplaceAsin")
            )
            if isinstance(marketplace_asin, dict):
                asin = marketplace_asin.get("ASIN") or marketplace_asin.get("asin")
                if isinstance(asin, str) and asin.strip():
                    return asin.strip().upper()

        identifier = payload.get("Identifier")
        if isinstance(identifier, dict):
            asin = SPAPIClient._extract_asin_from_payload(identifier)
            if asin:
                return asin

        product = payload.get("Product")
        if isinstance(product, dict):
            asin = SPAPIClient._extract_asin_from_payload(product)
            if asin:
                return asin

        return None

    @staticmethod
    def _extract_asin_from_uri(uri: Optional[str]) -> Optional[str]:
        """Parse an ASIN from a Product Pricing item-offers URI."""
        if not uri:
            return None

        marker = "/items/"
        if marker not in uri:
            return None

        tail = uri.split(marker, 1)[1]
        asin = tail.split("/", 1)[0]
        asin = unquote(asin).strip()
        return asin.upper() if asin else None

    @staticmethod
    def _chunk_values(values: List[str], size: int = 20) -> List[List[str]]:
        """Split a list into fixed-size chunks."""
        return [values[index:index + size] for index in range(0, len(values), size)]

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _get_competitive_pricing_batch_payload(self, asins: List[str]) -> Any:
        """Fetch competitive pricing for a batch of ASINs."""
        api = self._products_api()
        response = api.get_competitive_pricing_for_asins(asins)
        return response.payload or []

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _get_item_offers_batch_payload(self, asins: List[str]) -> Any:
        """Fetch item offers for a batch of ASINs."""
        requests_ = [
            {
                "uri": f"/products/pricing/v0/items/{quote(asin, safe='')}/offers",
                "method": "GET",
                "MarketplaceId": self.marketplace.marketplace_id,
                "ItemCondition": "New",
                "CustomerType": "Consumer",
            }
            for asin in asins
        ]
        api = self._products_api()
        response = api.get_item_offers_batch(requests_=requests_)
        return response.payload or {}

    def get_market_prices_for_asins(self, asins: List[str]) -> Dict[str, Decimal]:
        """Resolve market prices for many ASINs with batched Pricing API calls."""
        if self.is_vendor:
            return {}

        normalized_asins = list(dict.fromkeys(str(asin).strip().upper() for asin in asins if asin))
        if not normalized_asins:
            return {}

        prices: Dict[str, Decimal] = {}

        for chunk in self._chunk_values(normalized_asins, size=20):
            competitive_payload = self._get_competitive_pricing_batch_payload(chunk)
            competitive_entries = (
                competitive_payload
                if isinstance(competitive_payload, list)
                else competitive_payload.get("payload", [])
            )

            for entry in competitive_entries:
                asin = self._extract_asin_from_payload(entry)
                price = self._extract_price_amount(entry)
                if asin and price is not None:
                    prices[asin] = price

            unresolved = [asin for asin in chunk if asin not in prices]
            if not unresolved:
                continue

            offers_payload = self._get_item_offers_batch_payload(unresolved)
            offer_responses = (
                offers_payload.get("responses")
                if isinstance(offers_payload, dict)
                else None
            ) or []

            for response_entry in offer_responses:
                status = response_entry.get("status") or {}
                status_code = status.get("statusCode") or status.get("StatusCode") or 0
                if status_code and int(status_code) >= 400:
                    continue

                body = response_entry.get("body") or {}
                body_payload = body.get("payload") or body
                asin = (
                    self._extract_asin_from_payload(body_payload)
                    or self._extract_asin_from_payload(response_entry.get("request"))
                    or self._extract_asin_from_uri((response_entry.get("request") or {}).get("uri"))
                )
                price = self._extract_price_amount(body_payload)
                if asin and price is not None:
                    prices[asin] = price

        return prices

    @staticmethod
    def _extract_price_amount(payload: Any) -> Optional[Decimal]:
        """New consumer offer, preferring the featured offer's delivered price."""
        def amount(money):
            if not isinstance(money, dict):
                return None
            try:
                value = Decimal(str(money.get("Amount")))
            except InvalidOperation:
                return None
            return value if value.is_finite() and value >= 0 else None

        def prices(rows):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                condition = row.get("condition") or row.get("Condition") or "New"
                if str(condition).lower() != "new" or str(row.get("CompetitivePriceId", "1")) != "1":
                    continue
                if str(row.get("offerType") or row.get("OfferType") or "B2C").upper() == "B2B":
                    continue
                price = row.get("Price") or row
                if not isinstance(price, dict):
                    continue
                value = amount(price.get("LandedPrice"))
                if value is None:
                    value = amount(price.get("ListingPrice"))
                    if value is not None:
                        value += amount(price.get("Shipping")) or Decimal(0)
                if value is not None and value > 0:
                    yield value

        for entry in payload if isinstance(payload, list) else [payload]:
            if not isinstance(entry, dict):
                continue
            body = entry.get("payload") or entry
            if not isinstance(body, dict):
                continue
            summary = body.get("Summary") or {}
            offers = body.get("Offers") or []
            competitive = (body.get("Product") or body).get("CompetitivePricing") or {}
            winners = [o for o in offers if isinstance(o, dict) and o.get("IsBuyBoxWinner") is True]
            for group in (summary.get("BuyBoxPrices") or [], winners, competitive.get("CompetitivePrices") or [],
                          summary.get("LowestPrices") or [], offers):
                value = min(prices(group), default=None)
                if value is not None:
                    return value
        return None

    @staticmethod
    def _extract_offer_snapshot(payload: Any) -> Dict[str, Any]:
        """Extract current offer and Buy Box metadata from Product Pricing."""
        offers = None
        if isinstance(payload, dict):
            offers = payload.get("Offers") or payload.get("offers")
            if offers is None:
                payload_node = payload.get("payload")
                if isinstance(payload_node, dict):
                    offers = payload_node.get("Offers") or payload_node.get("offers")
        if not isinstance(offers, list):
            offers = []

        snapshot: Dict[str, Any] = {
            "seller_count": len(offers) if offers else None,
            "offer_count": len(offers) if offers else None,
            "buy_box_owner_name": None,
            "buy_box_seller_id": None,
            "buy_box_price": None,
            "fulfillment_channel": None,
            "is_fba": None,
            "raw_payload": payload if isinstance(payload, dict) else {"payload": payload},
        }

        buy_box_offer = None
        for offer in offers:
            if not isinstance(offer, dict):
                continue
            if offer.get("IsBuyBoxWinner") is True or offer.get("isBuyBoxWinner") is True:
                buy_box_offer = offer
                break

        if buy_box_offer:
            seller = (
                buy_box_offer.get("SellerId")
                or buy_box_offer.get("sellerId")
            )
            seller_name = (
                buy_box_offer.get("SellerName")
                or buy_box_offer.get("sellerName")
            )
            fulfillment_channel = (
                buy_box_offer.get("FulfillmentChannel")
                or buy_box_offer.get("fulfillmentChannel")
            )
            is_fba = buy_box_offer.get("IsFulfilledByAmazon")
            if not isinstance(is_fba, bool):
                is_fba = None
                if fulfillment_channel:
                    channel = str(fulfillment_channel).upper()
                    if channel in {"AMAZON", "AFN", "MERCHANT", "MFN"}:
                        is_fba = channel in {"AMAZON", "AFN"}
            price = SPAPIClient._extract_price_amount({"Offers": [buy_box_offer]})

            snapshot.update(
                {
                    "buy_box_owner_name": seller_name or seller,
                    "buy_box_seller_id": str(seller) if seller else None,
                    "buy_box_price": float(price) if price is not None else None,
                    "fulfillment_channel": str(fulfillment_channel) if fulfillment_channel else None,
                    "is_fba": is_fba,
                }
            )

        return snapshot

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_item_offer_snapshot(self, asin: str) -> Dict[str, Any]:
        """Fetch current offer and Buy Box snapshot for an ASIN."""
        if self.is_vendor:
            raise AmazonAPIError(
                "Product Pricing offers are only available for seller accounts",
                error_code="UNSUPPORTED_ACCOUNT_TYPE",
            )
        api = self._products_api()
        response = api.get_item_offers(asin=asin, item_condition="New")
        return self._extract_offer_snapshot(response.payload)

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def estimate_fba_fee_for_asin(
        self,
        asin: str,
        price: float,
        currency: str = "EUR",
    ) -> Optional[Decimal]:
        """Estimate FBA fees with Product Fees API.

        The returned value is an estimate, not an actual settlement/finance
        fee. Actual fee reports should override it when available.
        """
        if self.is_vendor:
            return None
        response = self._product_fees_api().get_product_fees_estimate_for_asin(
            asin,
            price=float(price),
            currency=currency,
            marketplace_id=self.marketplace.marketplace_id,
            is_fba=True,
        )
        payload = response.payload
        # (priority, amount): TotalFeesEstimate is the canonical total; FeeAmount
        # entries are per-fee details. The response echoes the request (including
        # the listing price) under FeesEstimateRequest, so that subtree — and
        # bare "Amount" keys in general — must never be treated as a fee.
        candidates: List[tuple] = []
        _FEE_KEYS = {"TotalFeesEstimate": 0, "FinalFee": 1, "FeeAmount": 2}

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
                return
            if not isinstance(node, dict):
                return
            for key, priority in _FEE_KEYS.items():
                value = node.get(key)
                if isinstance(value, dict):
                    amount = value.get("Amount") or value.get("amount")
                    if amount is not None:
                        try:
                            candidates.append((priority, Decimal(str(amount))))
                        except Exception:
                            pass
            for key, value in node.items():
                if key == "FeesEstimateRequest":
                    continue
                if isinstance(value, (dict, list)):
                    walk(value)

        walk(payload)
        return min(candidates)[1] if candidates else None

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_aplus_publish_record_count(self, asin: str) -> int:
        """Number of A+ publish records on the first page for an ASIN (0 when none).

        nextPageToken is ignored: the count is a presence signal, not a total.
        """
        response = self._aplus_content_api().search_content_publish_records(
            marketplaceId=self.marketplace.marketplace_id, asin=asin,
        )
        return len((response.payload or {}).get("publishRecordList") or [])

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_aplus_content_for_asin(self, asin: str) -> Dict[str, Any]:
        """Inspect documents Amazon lists as published for this ASIN and marketplace.

        Report the richest individual document. Adding modules across translations
        would inflate the quality score for a single product page.
        """
        api = self._aplus_content_api()
        marketplace_id = self.marketplace.marketplace_id
        params = {"marketplaceId": marketplace_id, "asin": asin}
        keys = set()
        first_page_count = None
        seen_tokens = set()
        while True:
            payload = api.search_content_publish_records(**params).payload or {}
            records = payload.get("publishRecordList")
            if payload.get("warnings") or not isinstance(records, list):
                raise ValueError("Amazon did not return A+ publish records.")
            if first_page_count is None:
                first_page_count = len(records)
            for record in records:
                if record.get("asin") != asin or record.get("marketplaceId") != marketplace_id:
                    raise ValueError("Unexpected ASIN or marketplace in A+ publish records.")
                key = record.get("contentReferenceKey")
                if not isinstance(key, str) or not key:
                    raise ValueError("Amazon returned an A+ record without a document reference.")
                keys.add(key)
            token = payload.get("nextPageToken")
            if not token:
                break
            if token in seen_tokens:
                raise ValueError("Amazon repeated an A+ pagination token.")
            seen_tokens.add(token)
            params = {"pageToken": token}

        def published_documents():
            for key in sorted(keys):
                payload = api.get_content_document(
                    key, marketplaceId=marketplace_id, includedDataSet="CONTENTS,METADATA",
                ).payload or {}
                record = payload.get("contentRecord") or {}
                metadata = record.get("contentMetadata") or {}
                # An edit can return the newest draft while the previous revision
                # is still published under this same key. It cannot be compared.
                if (payload.get("warnings") or record.get("contentReferenceKey") != key
                        or metadata.get("status") != "APPROVED" or metadata.get("marketplaceId") != marketplace_id):
                    raise ValueError("Amazon did not confirm the published A+ revision.")
                yield record.get("contentDocument") or {}

        return summarize_aplus_documents(published_documents(), first_page_count)

    def _extract_catalog_price_amount(self, payload: Any) -> Optional[Decimal]:
        """Extract a representative price from Catalog Items attributes."""
        return catalog_reference_price(payload or {}, self.marketplace.marketplace_id)

    @with_throttle_retry(max_retries=3, base_delay=3.0)
    def search_competitor_asins(
        self,
        keywords: str,
        source_asin: str,
        source_brand: Optional[str] = None,
        max_results: int = 10,
    ) -> List[Dict]:
        """Search catalog for competitor products, excluding the source ASIN.

        Returns list of dicts with: asin, title, brand, classifications.
        """
        try:
            api = self._catalog_api()
            response = api.search_catalog_items(
                keywords=keywords,
                marketplaceIds=self.marketplace.marketplace_id,
                includedData=["summaries", "salesRanks", "classifications"],
                pageSize=min(max_results + 5, 20),  # fetch extra to filter
            )
            items = response.payload.get("items", [])
            results = []
            for item in items:
                asin = item.get("asin", "")
                if asin == source_asin:
                    continue  # skip the source product

                fields = catalog_fields(item, self.marketplace.marketplace_id)
                brand = fields["brand"]

                # Optionally skip same-brand products
                if source_brand and brand and brand.lower() == source_brand.lower():
                    continue

                result = {
                    "asin": asin,
                    **fields,
                    "classifications": item.get("classifications", []),
                    "salesRanks": item.get("salesRanks", []),
                }
                results.append(result)

            # Rank by sales signal before truncating: keyword relevance order
            # returns lookalike titles; BSR order returns actual competitors.
            departments = {r["bsr_category"] for r in results if r["bsr"] is not None}
            if len(departments) == 1 and None not in departments:
                results.sort(key=lambda r: r["bsr"] if r["bsr"] is not None else float("inf"))
            results = results[:max_results]

            logger.info(
                f"Competitor search for '{keywords[:50]}' returned "
                f"{len(results)} results (source={source_asin})"
            )
            return results
        except SellingApiRequestThrottledException:
            raise
        except AmazonAPIError:
            raise
        except Exception as e:
            logger.exception(f"Catalog search failed for '{keywords[:50]}': {e}")
            raise AmazonAPIError(
                f"Catalog search failed: {e}",
                error_code="CATALOG_SEARCH_FAILED",
            )

    @with_throttle_retry(max_retries=3, base_delay=3.0)
    def search_catalog_by_keyword(
        self,
        keywords: str,
        max_results: int = 20,
        brand_names: Optional[List[str]] = None,
    ) -> List[Dict]:
        """Search catalog by keyword/brand and return products with metrics.

        Unlike search_competitor_asins, this does NOT filter out any
        specific ASIN or brand — it returns all matching products.
        Used by Market Tracker 360. ``brand_names`` applies Amazon's own
        server-side brand filter, which beats client-side substring matching.
        """
        try:
            api = self._catalog_api()
            results = []
            seen_asins = set()
            page_token = None
            seen_tokens = set()
            max_pages = max(1, min(6, ((max_results - 1) // 20) + 2))

            for _ in range(max_pages):
                request_kwargs = {
                    "keywords": keywords,
                    "marketplaceIds": self.marketplace.marketplace_id,
                    "includedData": ["summaries", "salesRanks", "classifications", "attributes"],
                    "pageSize": min(max_results, 20),
                }
                if brand_names:
                    request_kwargs["brandNames"] = ",".join(brand_names)
                if page_token:
                    request_kwargs["pageToken"] = page_token

                response = api.search_catalog_items(**request_kwargs)
                payload = response.payload or {}
                items = payload.get("items", [])
                for item in items:
                    asin = item.get("asin", "")
                    if not asin or asin in seen_asins:
                        continue
                    seen_asins.add(asin)

                    result = {
                        "asin": asin,
                        **catalog_fields(item, self.marketplace.marketplace_id),
                        "price": None,  # Current offer prices come from Product Pricing.
                    }
                    results.append(result)

                    if len(results) >= max_results:
                        break

                if len(results) >= max_results:
                    break

                page_token = _next_page_token(response, seen_tokens)
                if not page_token:
                    break

            logger.info(
                "Market search for '%s' returned %s results",
                keywords[:50],
                len(results),
            )
            return results
        except SellingApiRequestThrottledException:
            raise
        except AmazonAPIError:
            raise
        except Exception as e:
            logger.exception(f"Market search failed for '{keywords[:50]}': {e}")
            raise AmazonAPIError(
                f"Market search failed: {e}",
                error_code="MARKET_SEARCH_FAILED",
            )

    # ---- Vendor-specific methods ----

    def resolve_vendor_code(self) -> Optional[str]:
        """Look back up to 90 days for an unambiguous recent selling party."""
        if not self.is_vendor:
            return None
        end = datetime.now(timezone.utc).date()
        earliest = end - timedelta(days=89)
        while end >= earliest:
            start = max(earliest, end - timedelta(days=6))
            orders = self.get_vendor_purchase_orders(start, end)
            # An unfiltered Vendor Orders request can return several vendor
            # codes. Never choose an arbitrary code from the latest batch.
            codes = {self._vendor_party_id(order) for order in orders} - {None}
            if codes:
                return codes.pop() if len(codes) == 1 else None
            end = start - timedelta(days=1)
        return None

    @staticmethod
    def _vendor_party_id(order: dict) -> Optional[str]:
        return ((order.get("orderDetails") or {}).get("sellingParty") or {}).get("partyId") or None

    @with_throttle_retry(max_retries=1)
    def _vendor_order_page(self, api, deadline, **params):
        # A cancelled asyncio.to_thread cannot stop an in-flight SDK call.
        # Check the shared deadline again before each page and throttle retry.
        remaining = 12 if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Vendor purchase order lookup timed out")
        api.timeout = (min(5, remaining), min(10, remaining))
        payload = api.get_purchase_orders(**params).payload
        if not isinstance(payload, dict) or not isinstance(payload.get("orders"), list):
            raise AmazonAPIError("Invalid Vendor purchase order response", error_code="VENDOR_PO_INVALID")
        return payload

    def get_vendor_purchase_orders(
        self,
        start_date: date,
        end_date: date,
        *,
        deadline: float | None = None,
        max_pages: int | None = None,
    ) -> List[Dict]:
        """Read all pages of at most seven UTC days within the six-month PO history."""
        from dateutil.relativedelta import relativedelta

        now = datetime.now(timezone.utc)
        if start_date > end_date or start_date > now.date() or start_date < now.date() - relativedelta(months=6):
            # Do not return a truncated period as if it had complete coverage.
            raise AmazonAPIError("Vendor purchase order range unavailable", error_code="VENDOR_PO_RANGE")
        api = self._vendor_orders_api()
        orders = {}
        cursor = start_date
        end_date = min(end_date, now.date())
        while cursor <= end_date:
            last = min(cursor + timedelta(days=6), end_date)
            params = {
                "createdAfter": datetime.combine(cursor, datetime.min.time(), timezone.utc).isoformat(),
                "createdBefore": min(now, datetime.combine(last, datetime.max.time(), timezone.utc)).isoformat(),
            }
            tokens = set()
            while True:
                if max_pages is not None:
                    if max_pages <= 0:
                        raise AmazonAPIError("Vendor order page limit reached", error_code="VENDOR_PO_LIMIT")
                    max_pages -= 1
                payload = self._vendor_order_page(api, deadline, **params)
                for order in payload["orders"]:
                    if not isinstance(order, dict) or not order.get("purchaseOrderNumber"):
                        raise AmazonAPIError("Invalid Vendor purchase order", error_code="VENDOR_PO_INVALID")
                    orders[(self._vendor_party_id(order), order["purchaseOrderNumber"])] = order
                token = _next_page_token(payload, tokens)
                if not token:
                    break
                params["nextToken"] = token
            cursor = last + timedelta(days=1)

        logger.info("Vendor purchase orders returned %s orders", len(orders))
        return list(orders.values())

    def request_vendor_sales_report(self, start: date, end: date, view: str) -> str:
        return self._request_vendor_retail_report("GET_VENDOR_SALES_REPORT", "DAY", start, end, view)

    def request_vendor_inventory_report(self, start: date, end: date, view: str) -> str:
        return self._request_vendor_retail_report("GET_VENDOR_INVENTORY_REPORT", "WEEK", start, end, view)

    @with_throttle_retry(max_retries=1)
    def _create_inventory_request(self, api: Reports, **params) -> Dict[str, Any]:
        # Bound connect/read inside the SDK. Only an explicit throttling refusal
        # is safe to retry, never a timeout after Amazon might have accepted it.
        api.timeout = (5, 10)
        return api.create_report(**params).payload

    def _request_vendor_retail_report(self, report_type: str, period: str, start: date, end: date, view: str) -> str:
        """Submit one scoped request without waiting for Amazon's processing queue."""
        create = self._create_inventory_request if report_type == "GET_VENDOR_INVENTORY_REPORT" else self._create_report_request
        body = create(
            self._reports_api(), reportType=report_type, dataStartTime=start.isoformat(),
            dataEndTime=end.isoformat(), marketplaceIds=[self.marketplace.marketplace_id],
            reportOptions={"reportPeriod": period, "sellingProgram": "RETAIL", "distributorView": view},
        )
        if not body.get("reportId"):
            raise AmazonAPIError("Missing Vendor report ID", error_code="REPORT_CREATE_FAILED")
        return str(body["reportId"])

    def check_vendor_sales_report(self, report_id: str, start: date, end: date, view: str):
        return self._check_vendor_retail_report("GET_VENDOR_SALES_REPORT", "DAY", report_id, start, end, view)

    def check_vendor_inventory_report(self, report_id: str, start: date, end: date, view: str):
        return self._check_vendor_retail_report("GET_VENDOR_INVENTORY_REPORT", "WEEK", report_id, start, end, view)

    def _check_vendor_retail_report(self, report_type: str, period: str, report_id: str, start: date, end: date, view: str):
        """Check once and return the validated document and Amazon creation timestamp."""
        api = self._reports_api()
        if report_type == "GET_VENDOR_INVENTORY_REPORT":
            api.timeout = (5, 10)
        state = self._get_report_status(api, report_id)
        market = [self.marketplace.marketplace_id]
        if (state.get("reportId") != report_id or state.get("reportType") != report_type
                or state.get("marketplaceIds") != market
                or ("dataStartTime" in state and self._parse_report_date(state["dataStartTime"]) != start)
                or ("dataEndTime" in state and self._parse_report_date(state["dataEndTime"]) != end)):
            raise AmazonAPIError("Unexpected Vendor report scope", error_code="REPORT_SCOPE_MISMATCH")
        status = state.get("processingStatus")
        if status in {"IN_QUEUE", "IN_PROGRESS"}:
            return None
        if status in {"FATAL", "CANCELLED"}:
            reason = self._describe_failed_report(api, state)
            raise AmazonAPIError(f"Vendor report {status}: {reason}", error_code=f"REPORT_{status}")
        if status != "DONE" or not state.get("reportDocumentId"):
            raise AmazonAPIError("Unexpected Vendor report status", error_code="REPORT_STATUS_INVALID")
        try:
            document = self._report_json_payload(self._download_report_document(api, state["reportDocumentId"]))
        except (ValueError, UnicodeError) as exc:
            raise AmazonAPIError("Unreadable Vendor document", error_code="REPORT_DOCUMENT_INVALID") from exc
        spec = document.get("reportSpecification") or {}
        if not isinstance(spec, dict) or not isinstance(spec.get("reportOptions"), dict):
            raise AmazonAPIError("Missing Vendor document scope", error_code="REPORT_SCOPE_MISMATCH")
        opts = spec["reportOptions"]
        if (spec.get("marketplaceIds") != market or spec.get("reportType") != report_type
                or self._parse_report_date(spec.get("dataStartTime")) != start
                or self._parse_report_date(spec.get("dataEndTime")) != end
                or opts.get("reportPeriod") != period or opts.get("distributorView") != view
                or opts.get("sellingProgram") != "RETAIL"):
            raise AmazonAPIError("Unexpected Vendor document scope", error_code="REPORT_SCOPE_MISMATCH")
        try:
            created = datetime.fromisoformat(state["createdTime"].replace("Z", "+00:00"))
            if created.tzinfo is None:
                raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise AmazonAPIError("Missing Vendor report creation time", error_code="REPORT_STATUS_INVALID") from exc
        return document, created

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_vendor_sales_report(
        self,
        start_date: date,
        end_date: date,
        distributor_view: str = "MANUFACTURING",
        report_period: str = "DAY",
    ) -> Dict[str, Any]:
        """Get vendor sales data via the Reports API.

        Uses GET_VENDOR_SALES_REPORT (the live, non-deprecated report). Each
        reportPeriod has a maximum window length enforced by Amazon: DAY allows
        at most 15 days per request (verified live 2026-06-11; longer windows
        return FATAL), MONTH requires whole-calendar-month alignment. Data also
        settles with a few days of lag, so the caller must exclude the most
        recent unsettled days.

        MANUFACTURING covers ASINs made by the vendor regardless of supplier
        and is required for ordered units and revenue. Both views provide
        shipped metrics. The importer uses SOURCING for shipments to reflect
        ASINs supplied directly by the vendor group."""
        report_data = self.request_and_download_report(
            report_type="GET_VENDOR_SALES_REPORT",
            start_date=start_date,
            end_date=end_date,
            report_options={
                "reportPeriod": report_period,
                "sellingProgram": "RETAIL",
                "distributorView": distributor_view,
            },
        )

        if isinstance(report_data, str):
            report_data = json.loads(report_data)
        elif isinstance(report_data, dict) and "document" in report_data:
            document = report_data.get("document")
            if isinstance(document, (bytes, bytearray)):
                document = document.decode("utf-8")
            if isinstance(document, str):
                report_data = json.loads(document)
            elif isinstance(document, dict):
                report_data = document

        logger.info(f"Vendor sales report returned data keys: {list(report_data.keys()) if isinstance(report_data, dict) else 'non-dict'}")
        return report_data if isinstance(report_data, dict) else {}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_vendor_inventory_report(
        self,
        start_date: date,
        end_date: date,
        distributor_view: str = "MANUFACTURING",
    ) -> Dict[str, Any]:
        """Get vendor inventory data via GET_VENDOR_INVENTORY_REPORT.

        The WEEK period only accepts whole Sunday→Saturday windows; anything
        else ends FATAL with "prohibited date range" (verified live 2026-08-01)."""
        report_data = self.request_and_download_report(
            report_type="GET_VENDOR_INVENTORY_REPORT",
            start_date=start_date,
            end_date=end_date,
            report_options={
                "reportPeriod": "WEEK",
                "sellingProgram": "RETAIL",
                "distributorView": distributor_view,
            },
        )
        return self._report_json_payload(report_data)

    # ------------------------------------------------------------------
    # Brand Analytics (Brand Registry) — search terms + market basket
    # ------------------------------------------------------------------

    @staticmethod
    def _report_json_payload(report_data: Any) -> dict:
        """Unwrap a downloaded JSON report document into a dict."""
        if isinstance(report_data, str):
            report_data = json.loads(report_data)
        elif isinstance(report_data, dict) and "document" in report_data:
            document = report_data.get("document")
            if isinstance(document, (bytes, bytearray)):
                document = document.decode("utf-8")
            if isinstance(document, str):
                report_data = json.loads(document)
            elif isinstance(document, dict):
                report_data = document
        return report_data if isinstance(report_data, dict) else {}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_brand_analytics_search_terms(
        self,
        start_date: date,
        end_date: date,
        *,
        report_period: str = "WEEK",
        keep_asins: Optional[set] = None,
        max_terms: Optional[int] = 1000,
    ) -> Dict[str, Any]:
        """Fetch the Brand Analytics Search Terms report (brand-owner only).

        Returns the top search terms with their search frequency rank and the
        top three click/conversion-share ASINs per term, so competitors ranking
        on the brand's terms are visible. Requires Brand Registry enrollment;
        non-brand-owner accounts get a permission error which the caller guards
        against via the persisted ``brand_analytics_available`` capability.

        The report covers the WHOLE marketplace (millions of rows), so it is
        parsed directly from two bounded reads of the same Amazon document.
        ``keep_asins`` keeps only terms whose top-3 clicked ASINs intersect the
        given set (aggregates are computed over kept terms); ``max_terms`` caps
        the returned list.

        The window must match ``report_period``: WEEK windows align to whole
        Amazon reporting weeks; the caller is responsible for passing an aligned
        range or Amazon returns FATAL."""
        document_meta = self._request_report_document_meta(
            report_type="GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
            start_date=start_date,
            end_date=end_date,
            report_options={"reportPeriod": report_period},
        )
        return self.read_brand_search_document(document_meta, start_date, end_date, report_period, keep_asins, max_terms)

    def read_brand_search_document(self, document_meta, start_date, end_date, report_period, keep_asins, max_terms):
        """Read a fresh or replayed report without staging a marketplace-sized file.

        Amazon may interleave peers and owned ASINs. The first pass finds owned
        terms and checks the scope. The second collects their peers. Only return
        results if both reads refer to exactly the same bytes.
        """
        import httpx
        import ijson
        import zlib

        if keep_asins is None and max_terms is None:
            raise AmazonAPIError("An ASIN scope or term limit is required", error_code="INVALID_SEARCH_TERMS_REPORT")
        meta = dict(document_meta)
        digest = None
        layout = {}

        def records():
            nonlocal digest
            with self._open_search_document(http, meta) as (stream, checksum):
                yield from self._search_document_rows(stream, layout)
                if digest is None:
                    self._check_search_scope(layout, start_date, end_date, report_period)
                    digest = checksum.digest()
                elif digest != checksum.digest():
                    raise AmazonAPIError(
                        "Search Terms report changed between passes",
                        error_code="INVALID_SEARCH_TERMS_REPORT",
                    )

        try:
            with httpx.Client(timeout=120, headers={"Accept-Encoding": "identity"}) as http:
                return self._group_search_terms(records, keep_asins, max_terms)
        except httpx.HTTPError:
            raise AmazonAPIError("Search Terms download interrupted", error_code="REPORT_DOWNLOAD_FAILED") from None
        except (gzip.BadGzipFile, EOFError, zlib.error, ijson.JSONError):
            raise AmazonAPIError(
                "Invalid or incomplete Search Terms report", error_code="INVALID_SEARCH_TERMS_REPORT"
            ) from None

    @contextmanager
    def _open_search_document(self, http, meta):
        document_id = meta.get("reportDocumentId")
        for attempt in range(2):
            if not meta.get("url"):
                raise AmazonAPIError("Report document has no download url", error_code="REPORT_NO_URL")
            with ExitStack() as stack:
                response = stack.enter_context(http.stream("GET", meta["url"]))
                if response.status_code in (401, 403) and document_id and not attempt:
                    # The first pass can outlast the signed URL. Refresh the
                    # link for the same document, never request a new report.
                    meta.update(self._reports_api().get_report_document(document_id).payload)
                    continue
                if response.status_code != 200:
                    raise AmazonAPIError(
                        f"Search Terms download failed (HTTP {response.status_code})",
                        error_code="REPORT_DOWNLOAD_FAILED",
                    )
                reader = _ReportReader(response.iter_raw(chunk_size=64 * 1024))
                stream = stack.enter_context(io.BufferedReader(reader))
                if ((meta.get("compressionAlgorithm") or "").upper() == "GZIP"
                        or response.headers.get("content-encoding", "").lower() == "gzip"):
                    stream = stack.enter_context(gzip.GzipFile(fileobj=stream, mode="rb"))
                yield stream, reader.digest
                return

    def _check_search_scope(self, layout, start_date, end_date, report_period):
        spec = layout.get("spec") or {}
        if (spec.get("marketplaceIds") != [self.marketplace.marketplace_id]
                or spec.get("reportType") != "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT"
                or (spec.get("reportOptions") or {}).get("reportPeriod") != report_period
                or str(spec.get("dataStartTime"))[:10] != start_date.isoformat()
                or str(spec.get("dataEndTime"))[:10] != end_date.isoformat()):
            raise AmazonAPIError("Search Terms report scope does not match the request", error_code="INVALID_SEARCH_TERMS_REPORT")

    @staticmethod
    def _search_document_rows(stream, layout):
        """Inspect the root fields in either order, materializing only one row at a time."""
        import ijson

        if "rows" in layout:
            yield from ijson.items(stream, layout["rows"] + ".item")
            return

        paths = {"dataByDepartmentAndSearchTerm", "dataByAsin", "searchTerms"}
        events = ijson.parse(stream)
        for prefix, event, value in events:
            if prefix == "reportSpecification" and event == "start_map":
                if "spec" in layout:
                    raise AmazonAPIError("Ambiguous Search Terms scope", error_code="INVALID_SEARCH_TERMS_REPORT")
                layout["spec"] = next(ijson.items(chain([(prefix, event, value)], events), prefix))
            elif prefix in paths and event == "start_array":
                if "rows" in layout:
                    raise AmazonAPIError("Ambiguous Search Terms rows", error_code="INVALID_SEARCH_TERMS_REPORT")
                layout["rows"] = prefix
                rows = takewhile(lambda item: item[1] != "end_array" or item[0] != prefix, events)
                yield from ijson.items(rows, prefix + ".item")
        if "rows" not in layout:
            raise AmazonAPIError("Search Terms report has no rows collection", error_code="INVALID_SEARCH_TERMS_REPORT")

    @classmethod
    def _parse_brand_analytics_search_terms_stream(
        cls,
        fh,
        *,
        keep_asins: Optional[set] = None,
        max_terms: Optional[int] = 1000,
    ) -> Dict[str, Any]:
        """Incrementally parse a search-terms report document from a file.

        Same output shape as ``_parse_brand_analytics_search_terms`` plus
        ``terms_scanned``; memory stays constant regardless of document size."""
        layout = {}

        def records():
            fh.seek(0)
            return cls._search_document_rows(fh, layout)

        return cls._group_search_terms(records, keep_asins, max_terms)

    @classmethod
    def _group_search_terms(cls, records, keep_asins, max_terms):
        # Amazon emits one row per clicked ASIN. Its rows need not be adjacent.
        # First identify the small owned set, then collect all its peers without
        # materializing the marketplace-wide report.
        keep = None if keep_asins is None else {str(asin).upper() for asin in keep_asins}
        groups = {}
        scanned = 0
        def key(row):
            return (cls._normalize_text_label(row.get("departmentName")), cls._normalize_text_label(row.get("searchTerm") or row.get("search_term")))

        for row in records():
            scanned += 1
            if not isinstance(row, dict):
                continue
            if keep is not None:
                flat_asin = row.get("clickedAsin")
                if flat_asin:
                    if str(flat_asin).upper() not in keep:
                        continue
                elif not any(str(row.get(f"clickedAsin{i}") or row.get(f"#{i}ClickedItemAsin") or "").upper() in keep
                             for i in (1, 2, 3)):
                    continue
            elif max_terms is not None and len(groups) >= max_terms:
                # Drain the first read to validate the report scope and digest.
                continue
            group_key = key(row)
            if group_key[1]:
                groups[group_key] = {}

        for row in records():
            if not isinstance(row, dict):
                continue
            group = groups.get(key(row))
            if group is None:
                continue
            parsed = cls._parse_search_term_record(row)
            if parsed and parsed["top_clicked_asins"]:
                if not group:
                    group.update(parsed, top_clicked_asins={})
                for entry in parsed["top_clicked_asins"]:
                    if keep is not None:
                        entry["is_brand_asin"] = entry["asin"] in keep
                    group["top_clicked_asins"][entry["rank"]] = entry

        totals = {"click_share": [], "conversion_share": []}
        terms = []
        for group in groups.values():
            if not group:
                continue
            clicked = group["top_clicked_asins"]
            group["top_clicked_asins"] = [clicked[rank] for rank in sorted(clicked)]
            own = [entry for entry in clicked.values() if keep is None or entry["asin"] in keep]
            for field, values in totals.items():
                if own and all(entry[field] is not None for entry in own):
                    values.append(sum(entry[field] for entry in own))
            terms.append(group)
        terms.sort(key=lambda t: (t["search_frequency_rank"] or float("inf"), t["department"] or "", t["search_term"]))
        terms = terms[:max_terms]
        return {"source": "brand_analytics_search_terms", "terms_scanned": scanned, "term_count": len(terms),
                "terms": terms, "aggregate_click_share": cls._mean_share(totals["click_share"]),
                "aggregate_conversion_share": cls._mean_share(totals["conversion_share"])}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_brand_analytics_market_basket(
        self, start_date: date, end_date: date, *, report_period: str = "MONTH"
    ) -> Dict[str, Any]:
        """Fetch the Brand Analytics Market Basket report (brand-owner only).

        Returns the products most frequently purchased in the same basket as the
        brand's ASINs (cross-brand "bought together"). Requires Brand Registry."""
        report_data = self.request_and_download_report(
            report_type="GET_BRAND_ANALYTICS_MARKET_BASKET_REPORT",
            start_date=start_date,
            end_date=end_date,
            report_options={"reportPeriod": report_period},
        )
        return self._parse_brand_analytics_market_basket(self._report_json_payload(report_data))

    @classmethod
    def _parse_brand_analytics_search_terms(cls, payload: dict) -> Dict[str, Any]:
        """Normalize the Search Terms report into a compact signal block.

        The report nests records under ``dataByDepartmentAndSearchTerm``; each
        record carries the search term, its frequency rank, and up to three
        click/conversion-share ASINs. We surface the brand's aggregate
        click/conversion/cart-add share where the report exposes it, plus the
        ranked terms with their top competitor ASINs."""
        records = (
            payload.get("dataByDepartmentAndSearchTerm")
            or payload.get("dataByAsin")
            or payload.get("searchTerms")
            or []
        )
        return cls._group_search_terms(lambda: iter(records), None, None)

    @classmethod
    def _parse_search_term_record(cls, record: Any) -> Optional[Dict[str, Any]]:
        """Normalize one search-terms report record; None when unusable."""
        if not isinstance(record, dict):
            return None
        term = cls._normalize_text_label(
            record.get("searchTerm") or record.get("search_term")
        )
        if not term:
            return None
        top_asins: List[Dict[str, Any]] = []
        flat = cls._normalize_asin(record.get("clickedAsin"))
        if flat:
            rank = cls._parse_int(record.get("clickShareRank"))
            if rank and rank > 0:
                top_asins.append({"rank": rank, "asin": flat, "product_title": cls._normalize_text_label(record.get("clickedItemName")),
                                  "click_share": cls._coerce_share(record.get("clickShare")),
                                  "conversion_share": cls._coerce_share(record.get("conversionShare"))})
        for slot in (1, 2, 3):
            asin = cls._normalize_asin(record.get(f"clickedAsin{slot}") or record.get(f"#{slot}ClickedItemAsin"))
            if not asin:
                continue
            top_asins.append(
                {
                    "rank": slot,
                    "asin": asin,
                    "product_title": cls._normalize_text_label(
                        record.get(f"clickedItemName{slot}") or record.get(f"#{slot}ProductTitle")
                    ),
                    "click_share": cls._coerce_share(
                        record.get(f"clickShare{slot}", record.get(f"#{slot}ClickShare"))
                    ),
                    "conversion_share": cls._coerce_share(
                        record.get(f"conversionShare{slot}", record.get(f"#{slot}ConversionShare"))
                    ),
                }
            )
        return {
            "search_term": term,
            "search_frequency_rank": cls._parse_int(
                record.get("searchFrequencyRank") or record.get("search_frequency_rank")
            )
            or None,
            "department": cls._normalize_text_label(
                record.get("departmentName") or record.get("reportingDate")
            ),
            "top_clicked_asins": top_asins,
        }

    @classmethod
    def _parse_brand_analytics_market_basket(cls, payload: dict) -> Dict[str, Any]:
        """Normalize the Market Basket report into co-purchased ASIN pairs."""
        records = (
            payload.get("dataByAsin")
            or payload.get("marketBasket")
            or payload.get("dataByDepartmentAndSearchTerm")
            or []
        )
        # Amazon emits one row per ASIN pair and reporting period. Preserve
        # the period when the same ASIN appears in successive weeks.
        grouped = {}
        for record in records:
            if not isinstance(record, dict):
                continue
            asin = cls._normalize_asin(record.get("asin") or record.get("purchasedAsin"))
            if not asin:
                continue
            start, end = record.get("startDate"), record.get("endDate")
            pairs = grouped.setdefault((asin, start, end), {})
            combo = cls._normalize_asin(record.get("purchasedWithAsin"))
            rank = cls._parse_int(record.get("purchasedWithRank"))
            if combo and rank > 0:
                pairs[(rank, combo)] = cls._coerce_share(record.get("combinationPct"))
            # Retain support for historical exports with numbered columns.
            for slot in (1, 2, 3):
                combo = cls._normalize_asin(
                    record.get(f"purchasedWithAsin{slot}") or record.get(f"#{slot}PurchasedWithAsin")
                )
                if combo:
                    pairs[(slot, combo)] = cls._coerce_share(
                        record.get(f"purchasedWithRate{slot}", record.get(f"#{slot}PurchasedWithRate"))
                    )

        baskets = []
        for (asin, start, end), pairs in grouped.items():
            basket = {"asin": asin, "purchased_with": [
                {"rank": rank, "asin": combo, "combination_percent": share}
                for (rank, combo), share in sorted(pairs.items())
            ]}
            if start or end:
                basket.update(start_date=start, end_date=end)
            baskets.append(basket)

        return {
            "source": "brand_analytics_market_basket",
            "basket_count": len(baskets),
            "baskets": baskets,
        }

    @staticmethod
    def _coerce_share(value: Any) -> Optional[float]:
        """Parse a share/rate value into a float, defaulting blanks to None."""
        if value in (None, ""):
            return None
        try:
            return float(Decimal(str(value).strip().rstrip("%")))
        except Exception:
            return None

    @staticmethod
    def _mean_share(values: List[float]) -> Optional[float]:
        if not values:
            return None
        return round(sum(values) / len(values), 4)

    # ------------------------------------------------------------------
    # Listings Items API — write operations
    # ------------------------------------------------------------------

    def _merchant_listings_rows(self) -> List[Dict[str, str]]:
        """Create + download GET_MERCHANT_LISTINGS_ALL_DATA and return raw rows.

        Best-effort: any FATAL / DONE_NO_DATA / throttle-exhausted / timeout
        outcome yields ``[]`` with a warning, never an exception. The report is
        created once so callers that need both the seller id and the listing
        rows can share a single download."""
        api = self._reports_api()
        try:
            create_payload = self._create_report_request(
                api,
                reportType="GET_MERCHANT_LISTINGS_ALL_DATA",
                marketplaceIds=[self.marketplace.marketplace_id],
            )
        except Exception as exc:  # best-effort (incl. throttle exhaustion)
            logger.warning("Merchant listings report could not be created: %s", exc)
            return []

        report_id = create_payload.get("reportId")
        if not report_id:
            logger.warning("Merchant listings report returned no reportId")
            return []

        delay = 2.0
        max_delay = float(max(settings.SP_API_REPORT_POLL_INTERVAL_SECONDS, 2))
        try:
            for _ in range(settings.SP_API_REPORT_POLL_MAX_ATTEMPTS):
                time.sleep(delay)
                status_payload = self._get_report_status(api, report_id)
                status = status_payload.get("processingStatus")
                if status == "DONE":
                    document_id = status_payload.get("reportDocumentId")
                    if not document_id:
                        return []
                    text = self._extract_report_document_text(
                        self._download_report_document(api, document_id)
                    )
                    return self._parse_delimited_report_rows(text)
                if status in ("FATAL", "CANCELLED", "DONE_NO_DATA"):
                    logger.warning(
                        "Merchant listings report %s ended with status %s", report_id, status
                    )
                    return []
                delay = min(delay * 2, max_delay)
        except Exception as exc:  # best-effort (incl. throttle exhaustion)
            logger.warning("Merchant listings report %s polling failed: %s", report_id, exc)
            return []

        logger.warning("Merchant listings report %s timed out while polling", report_id)
        return []

    def fetch_merchant_listings(self) -> List[Dict[str, Any]]:
        """Return every seller listing from GET_MERCHANT_LISTINGS_ALL_DATA.

        Each entry is ``{asin, sku, title, price, quantity, status}``. Vendor
        accounts return ``[]`` without creating a report. Best-effort: a failed
        or empty report yields ``[]`` (see ``_merchant_listings_rows``)."""
        if self.is_vendor:
            return []

        listings: List[Dict[str, Any]] = []
        for row in self._merchant_listings_rows():
            asin = self._normalize_asin(self._pick_report_value(row, "asin", "asin1"))
            if not asin:
                continue
            listings.append(
                {
                    "asin": asin,
                    "sku": self._normalize_text_label(
                        self._pick_report_value(row, "seller-sku", "sku")
                    ),
                    "title": self._normalize_text_label(
                        self._pick_report_value(row, "item-name", "title")
                    ),
                    "price": self._pick_report_value(row, "price"),
                    "quantity": self._pick_report_value(row, "quantity"),
                    "fulfillment_channel": self._pick_report_value(row, "fulfillment-channel"),
                    "status": self._normalize_text_label(
                        self._pick_report_value(row, "status", "item-condition")
                    ),
                }
            )
        return listings

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def resolve_seller_id(self) -> Optional[str]:
        """Resolve the concrete merchant (seller) token for a seller account.

        OAuth normally supplies this identifier. Some merchant listings
        exports also include it. Orders v2026-01-01 has no seller ID field.

        Returns the token if found, otherwise ``None`` (best-effort)."""
        if self.is_vendor:
            return None

        token_pattern = re.compile(r"^A[A-Z0-9]{12,18}$")

        try:
            for row in self._merchant_listings_rows():
                candidate = self._pick_report_value(
                    row, "seller-id", "merchant-id", "merchant-identifier"
                )
                if candidate and token_pattern.match(str(candidate).strip()):
                    return str(candidate).strip()
        except Exception as exc:  # best-effort
            logger.info("Seller id resolution via listings report failed: %s", exc)

        return None

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_listing(self, seller_id: str, sku: str, included_data: Optional[List[str]] = None) -> Dict[str, Any]:
        """Fetch a listing item, including attributes, for a given SKU."""
        api = self._listings_api()
        kwargs: Dict[str, Any] = {
            "marketplaceIds": [self.marketplace.marketplace_id],
            "includedData": included_data or ["summaries", "attributes", "issues", "offers", "relationships", "productTypes"],
        }
        response = api.get_listings_item(sellerId=seller_id, sku=sku, **kwargs)
        return response.payload or {}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def patch_listing(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        patches: List[Dict[str, Any]],
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Partially update a listing via JSON-patch operations on top-level attributes.

        ``mode="VALIDATION_PREVIEW"`` validates without writing. Amazon answers
        HTTP 200 with ``status`` ACCEPTED, VALID or INVALID; the payload is
        returned as is so callers must check ``status`` and ``issues``.
        """
        if not patches:
            raise AmazonAPIError("No patches supplied", error_code="INVALID_PATCH")

        api = self._listings_api()
        body = {
            "productType": product_type,
            "patches": patches,
        }
        kwargs: Dict[str, Any] = {}
        if mode:
            kwargs["mode"] = mode
        response = api.patch_listings_item(
            sellerId=seller_id,
            sku=sku,
            marketplaceIds=[self.marketplace.marketplace_id],
            body=body,
            **kwargs,
        )
        return response.payload or {}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def put_listing(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        attributes: Dict[str, Any],
        mode: Optional[str] = None,
        requirements: str = "LISTING",
    ) -> Dict[str, Any]:
        """Create or fully replace a listing; ``mode`` as in ``patch_listing``."""
        body = {
            "productType": product_type,
            "requirements": requirements,
            "attributes": attributes,
        }
        kwargs: Dict[str, Any] = {}
        if mode:
            kwargs["mode"] = mode
        response = self._listings_api().put_listings_item(
            sellerId=seller_id,
            sku=sku,
            marketplaceIds=[self.marketplace.marketplace_id],
            body=body,
            **kwargs,
        )
        return response.payload or {}

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def _search_listings_page(self, api, **params):
        return api.search_listings_items(**params)

    def search_listings_by_asins(
        self, seller_id: str, asins: List[str], *, deadline: float | None = None, max_pages: int | None = None
    ) -> List[Dict[str, Any]]:
        """Seller's listings (summaries and issues) for the given ASINs, 20 per call."""
        api = self._listings_api()
        items: List[Dict[str, Any]] = []
        for chunk in self._chunk_values(list(asins), 20):
            # The pinned SDK serializes includedData, but passes identifiers through.
            params = {
                "sellerId": seller_id,
                "marketplaceIds": [self.marketplace.marketplace_id],
                "identifiers": ",".join(chunk),
                "identifiersType": "ASIN",
                "includedData": ["summaries", "issues"],
                "pageSize": 20,
            }
            seen_tokens = set()
            while True:
                if max_pages is not None:
                    if max_pages <= 0:
                        raise AmazonAPIError("Listings page limit reached", error_code="LISTINGS_LIMIT")
                    max_pages -= 1
                if deadline is None:
                    response = self._search_listings_page(api, **params)
                else:
                    # Interactive reads must not repeat a batch after throttling.
                    # Cancellation of the caller alone cannot stop an SDK thread.
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Listings lookup timed out")
                    api.timeout = (min(5, remaining), min(10, remaining))
                    response = api.search_listings_items(**params)
                    if not isinstance(response.payload, dict) or not isinstance(response.payload.get("items"), list):
                        raise AmazonAPIError("Invalid Listings response", error_code="LISTINGS_INVALID")
                items.extend((response.payload or {}).get("items") or [])
                token = _next_page_token(response, seen_tokens)
                if not token:
                    break
                params["pageToken"] = token
        return items

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def search_product_types(self, query: str, locale: str) -> list[dict]:
        """Localized product types available in this marketplace."""
        response = self._product_type_definitions_api().search_definitions_product_types(
            marketplaceIds=[self.marketplace.marketplace_id], keywords=query, locale=locale,
        )
        return (response.payload or {}).get("productTypes") or []

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_product_type_definition(
        self, product_type: str, seller_id: Optional[str] = None, locale: str = "it_IT"
    ) -> Dict[str, Any]:
        """Product type definition (schema link and property groups) for LISTING."""
        kwargs: Dict[str, Any] = {
            "marketplaceIds": [self.marketplace.marketplace_id],
            "requirements": "LISTING",
            "requirementsEnforced": "ENFORCED",
            "locale": locale,
        }
        if seller_id:
            kwargs["sellerId"] = seller_id
        response = self._product_type_definitions_api().get_definitions_product_type(
            productType=product_type, **kwargs
        )
        return response.payload or {}

    def fetch_json_schema(self, url: str) -> Dict[str, Any]:
        """Download a product type JSON schema from its (pre-signed) link."""
        import httpx

        response = httpx.get(url, timeout=30)
        response.raise_for_status()
        return response.json()

    def fetch_schema_fields(self, url: str) -> tuple[list[str], list[str]]:
        """Read only root requirements and property names for the catalogue scan.

        Nested schemas, translations and enum lists can be large. Consume the
        entire response to detect truncation before returning cacheable results.
        """
        import httpx
        import ijson

        required = set()
        properties = set()
        try:
            with httpx.stream("GET", url, timeout=30) as response:
                response.raise_for_status()
                stream = _ReportReader(response.iter_bytes(chunk_size=65536))
                events = ijson.parse(stream)
                if next(events, None) != ("", "start_map", None):
                    raise ValueError("Invalid product type schema")
                for path, event, value in events:
                    if path == "properties":
                        if event == "map_key":
                            properties.add(value)
                        elif event not in ("start_map", "end_map"):
                            raise ValueError("Invalid product type properties")
                    elif path == "required" and event not in ("start_array", "end_array"):
                        raise ValueError("Invalid product type requirements")
                    elif path == "required.item":
                        if event != "string":
                            raise ValueError("Invalid required attribute")
                        required.add(value)
        except (ijson.JSONError, httpx.HTTPError):
            # A signed URL from a failed download must never reach scan logs.
            raise ValueError("Product type schema download failed") from None
        return sorted(required), sorted(properties)

    # ---- Feeds ----

    def submit_json_listings_feed(self, document: Dict[str, Any]) -> str:
        """Upload a JSON_LISTINGS_FEED document and return the feed id.

        Not retried on throttling: creating a feed is not idempotent, so a
        retry could create a second feed. Errors surface as AmazonAPIError.
        """
        content_type = "application/json; charset=UTF-8"
        # Bytes, so the library does not re-encode the upload as iso-8859-1.
        payload = io.BytesIO(json.dumps(document).encode("utf-8"))
        try:
            _document_response, feed_response = self._feeds_api().submit_feed(
                "JSON_LISTINGS_FEED",
                payload,
                content_type,
                marketplaceIds=[self.marketplace.marketplace_id],
            )
        except SellingApiRequestThrottledException as e:
            raise AmazonAPIError(
                f"SP-API throttled on submit_json_listings_feed: {e}",
                error_code="THROTTLED",
            ) from e
        except SellingApiException as e:
            raise AmazonAPIError(
                f"SP-API error on submit_json_listings_feed: {e}",
                error_code=getattr(e, "code", None) or "SP_API_ERROR",
            ) from e
        return (feed_response.payload or {})["feedId"]

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def list_recent_feeds(self, page_size: int = 1) -> List[Dict[str, Any]]:
        """Most recent JSON_LISTINGS_FEED feeds (also a Feeds access check)."""
        response = self._feeds_api().get_feeds(
            feedTypes=["JSON_LISTINGS_FEED"], pageSize=page_size
        )
        return (response.payload or {}).get("feeds") or []

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_feed_status(self, feed_id: str) -> Dict[str, Any]:
        payload = self._feeds_api().get_feed(feed_id).payload or {}
        return {
            "processingStatus": payload.get("processingStatus"),
            "resultFeedDocumentId": payload.get("resultFeedDocumentId"),
        }

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def get_feed_result(self, document_id: str) -> Dict[str, Any]:
        """Download and parse the JSON processing report of a finished feed."""
        return json.loads(self._feeds_api().get_feed_result_document(document_id))

    def update_listing_attributes(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        attributes: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Replace top-level listing attributes (title, bullet points, description, keywords, ...)."""
        patches = [
            {"op": "replace", "path": f"/attributes/{name}", "value": value if isinstance(value, list) else [value]}
            for name, value in attributes.items()
        ]
        return self.patch_listing(seller_id, sku, product_type, patches)

    def update_listing_price(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        price: Decimal | float,
        currency: str,
    ) -> Dict[str, Any]:
        """Set the purchasable offer price on a listing."""
        marketplace_id = self.marketplace.marketplace_id
        offer_value = [
            {
                "marketplace_id": marketplace_id,
                "currency": currency,
                "our_price": [{"schedule": [{"value_with_tax": str(price)}]}],
            }
        ]
        patches = [
            {"op": "replace", "path": "/attributes/purchasable_offer", "value": offer_value}
        ]
        return self.patch_listing(seller_id, sku, product_type, patches)

    def set_listing_quantity(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        quantity: int,
        fulfillment_channel_code: str = "DEFAULT",
    ) -> Dict[str, Any]:
        """Set merchant-fulfilled stock quantity (0 = effectively inactive)."""
        marketplace_id = self.marketplace.marketplace_id
        availability = [
            {
                "marketplace_id": marketplace_id,
                "fulfillment_channel_code": fulfillment_channel_code,
                "quantity": max(0, int(quantity)),
            }
        ]
        patches = [
            {"op": "replace", "path": "/attributes/fulfillment_availability", "value": availability}
        ]
        return self.patch_listing(seller_id, sku, product_type, patches)

    def update_listing_images(
        self,
        seller_id: str,
        sku: str,
        product_type: str,
        main_image_url: Optional[str],
        other_image_urls: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Patch the listing's main and alternate product images.

        Amazon accepts up to 8 alternate images (`other_product_image_locator_1`..`_8`).
        Each URL must be a publicly reachable HTTPS URL pointing to JPG/PNG.
        """
        patches: List[Dict[str, Any]] = []
        if main_image_url:
            patches.append({
                "op": "replace",
                "path": "/attributes/main_product_image_locator",
                "value": [{"media_location": main_image_url}],
            })

        for idx, url in enumerate((other_image_urls or [])[:8], start=1):
            patches.append({
                "op": "replace",
                "path": f"/attributes/other_product_image_locator_{idx}",
                "value": [{"media_location": url}],
            })

        if not patches:
            raise AmazonAPIError("No image URLs supplied", error_code="INVALID_PATCH")

        return self.patch_listing(seller_id, sku, product_type, patches)

    @with_throttle_retry(max_retries=3, base_delay=2.0)
    def delete_listing(self, seller_id: str, sku: str) -> Dict[str, Any]:
        """Remove a listing (hard-delete from Amazon catalogue for this seller)."""
        api = self._listings_api()
        response = api.delete_listings_item(
            sellerId=seller_id,
            sku=sku,
            marketplaceIds=[self.marketplace.marketplace_id],
        )
        return response.payload or {}
