"""Poll scoped Sponsored Products receipts. Cache IDs only, never signed URLs.

https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/AmazonAdsAPIALLReportsContract_prod_3p.json
"""
import gzip
import hashlib
import io
import json
import os
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter

from app.core.amazon.advertising_client import ADS_API_ENDPOINTS, AdvertisingAPIClient
from app.core.exceptions import AmazonAPIError
from app.services.ads_automation.optimizer import Amount, Identifier, history_period
from app.services.ads_automation.reports import HISTORY_REPORTS, AdsId, Products, Targeting, request_reports

# No wildcard S3 hosts. Other delivery locations require independent verification.
DOWNLOAD_HOST = "flexible-api-storage-eu-west-1-prod.s3.eu-west-1.amazonaws.com"
MAX_COMPRESSED = 32 * 1024 * 1024
MAX_JSON = 64 * 1024 * 1024
SPEND = "spCampaigns"
REPORT_KEYS = {**HISTORY_REPORTS, SPEND: "sp_campaigns"}
ADS_ID = TypeAdapter(AdsId)
AMOUNT = TypeAdapter(Amount)


class Pending(Exception):
    """Retry on a later collector run. Do not busy-poll the API."""


class ReportError(ValueError):
    """A credential-free error safe to surface to the collector operator."""


def _check(condition):
    if not condition:
        raise ReportError("Report Ads incompleto o provenienza non verificabile.")


def _unique(pairs):
    obj = dict(pairs)
    _check(len(pairs) == len(obj))
    return obj


def _date(value):
    moment = datetime.fromisoformat(value)
    _check(moment.utcoffset() is not None)
    return moment.astimezone(UTC)


def _safe_path(location: str, now: datetime) -> str:
    _check(isinstance(location, str) and location.isascii() and len(location) <= 16384
           and not re.search(r"[\x00-\x20\x7f\\#]", location))
    url = urlsplit(location)
    _check(url.scheme == "https" and url.netloc == DOWNLOAD_HOST
           and url.path.startswith("/") and not url.path.startswith("//") and len(url.path) > 1)
    args = _unique(parse_qsl(url.query, strict_parsing=True, keep_blank_values=True, max_num_fields=32))
    _check(args["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256" and args["X-Amz-SignedHeaders"] == "host")
    _check(re.fullmatch(r"[a-f0-9]{64}", args["X-Amz-Signature"]))
    signed = datetime.strptime(args["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    _check(re.fullmatch(r"[A-Z0-9]+/" + signed.strftime("%Y%m%d") + "/eu-west-1/s3/aws4_request",
                        args["X-Amz-Credential"]))
    seconds = int(args["X-Amz-Expires"])
    _check(0 < seconds <= 604800 and signed <= now < signed + timedelta(seconds=seconds))
    return url.path + "?" + url.query


def _download(location, now, file_size):
    path = _safe_path(location, now)
    # httpx normally logs request URLs at INFO. Use a fresh TLS connection to
    # the fixed host, with neither Ads headers, cookies nor automatic redirects.
    conn = HTTPSConnection(DOWNLOAD_HOST, timeout=30)
    try:
        conn.set_debuglevel(0)
        conn.request("GET", path)
        response = conn.getresponse()
        _check(response.status == 200 and not response.getheader("Location"))
        raw = response.read(MAX_COMPRESSED + 1)
    finally:
        conn.close()
    _check(len(raw) <= MAX_COMPRESSED and raw.startswith(b"\x1f\x8b"))
    _check(file_size is None or (type(file_size) is int and file_size == len(raw)))
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as archive:
        data = archive.read(MAX_JSON + 1)
    _check(len(data) <= MAX_JSON)
    rows = json.loads(data, parse_float=Decimal, object_pairs_hook=_unique)
    _check(isinstance(rows, list) and rows)
    return rows


def _validate(ids, names):
    _check(isinstance(ids, dict) and ids.keys() == names)
    for kind, receipt in ids.items():
        _check(isinstance(receipt, str) and len(receipt) <= 128 and re.fullmatch(
            rf"v1:{REPORT_KEYS[kind]}:[0-9a-f]{{16}}:[a-zA-Z0-9_.-]+", receipt,
        ))
        _check(not receipt.split(":")[-1].startswith("example-"))
    _check(len({receipt.split(":")[-1] for receipt in ids.values()}) == len(names))


def _check_config(reporter, report_type, report, period):
    _check(report["format"] == "GZIP_JSON" and report["periods"] == [
        {"datePeriod": {"startDate": period[0].isoformat(), "endDate": period[1].isoformat()}}
    ])
    expected = reporter.query(REPORT_KEYS[report_type])
    query = report["query"]
    fields = query["fields"]
    _check(isinstance(fields, list) and len(fields) == len(set(fields))
           and set(fields) == set(expected["fields"]) and {**query, "fields": expected["fields"]} == expected)
    # A campaign-level total cannot establish the ad-group, keyword or product.
    if report_type != SPEND:
        _check("adGroup.id" in fields)
    if report_type == "spTargeting":
        _check({"adGroupTarget.id", "targeting.value", "targetingMatchType.value"} <= set(fields))
    elif report_type == "spAdvertisedProduct":
        _check({"advertisedProduct.id", "advertisedProductMarketplace.value"} <= set(fields))
    for warning in report.get("warnings") or []:
        _check(not {"NO_PERMISSION", "DATE_LIMITED"}.intersection(warning["warningCodes"]))


def _poll(client, profile_id, report_type, receipt, now, zone, period, cache, clock):
    try:
        payload = client.reporting_v1.retrieve(profile_id, receipt)
    except AmazonAPIError as exc:
        if exc.error_code == "REPORT_EXPIRED":
            cache.unlink(missing_ok=True)
        raise
    _check(payload["reportId"] == receipt.split(":")[-1])
    _check_config(client.reporting_v1, report_type, payload, period)
    created = _date(payload["creationDateTime"])
    _check(created.astimezone(zone).date() == now.astimezone(zone).date()
           and timedelta(0) <= now - created <= timedelta(hours=24))
    _check(created <= _date(payload["lastUpdatedDateTime"]) <= clock())
    if payload["status"] in ("PENDING", "PROCESSING"):
        return None
    if payload["status"] == "FAILED":
        cache.unlink(missing_ok=True)
    _check(payload["status"] == "COMPLETED" and not payload.get("failureReason") and not payload.get("failureCode"))
    if payload.get("completedDateTime"):
        _check(created <= _date(payload["completedDateTime"]) <= clock())
    # The collector requests non-partitioned GZIP_JSON. Never sign a partial report.
    parts = payload["completedReportParts"]
    _check(isinstance(parts, list) and len(parts) == 1)
    part = parts[0]
    size = part["sizeInBytes"]
    _check(type(size) is int and 0 < size <= MAX_COMPRESSED)
    return created, part["url"], size, _date(part["urlExpirationDateTime"])


def _fetch(client, profile_id, account_id, account_type, timezone, now, cache_dir, campaign_id=None):
    try:
        started = monotonic()
        _check(client.base_url == ADS_API_ENDPOINTS["EU"] and not client._client.follow_redirects)
        _check(now.utcoffset() is not None and client.client_id and client.refresh_token)
        profile_id = ADS_ID.validate_python(profile_id)
        account_id = TypeAdapter(Identifier).validate_python(account_id)
        zone = ZoneInfo(timezone)
        now = now.astimezone(UTC)
        today = now.astimezone(zone).date()
        spend = campaign_id is not None
        if spend:
            campaign_id = ADS_ID.validate_python(campaign_id)
        period = (today, today) if spend else history_period(today, account_type)
        names = {SPEND} if spend else HISTORY_REPORTS.keys()
        hour = now.astimezone(zone).replace(minute=0, second=0, microsecond=0).astimezone(UTC)

        def clock():
            # A status response may mint its signed URL after polling starts.
            point = now + timedelta(seconds=monotonic() - started)
            _check(point.astimezone(zone).date() == today and (not spend or point < hour + timedelta(hours=1)))
            return point

        scope = ["reporting-v1", client.base_url, client.marketplace_country, client.client_id,
                 client.refresh_token, account_id, profile_id,
                 account_type, timezone, *map(str, period), hour.isoformat() if spend else None]
        key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cache = cache_dir / f"ads-{key}.json"
        _check(not cache.is_symlink())
        if not cache.exists():
            if spend:
                # The campaign report is profile-wide. Reuse its ID across
                # campaigns in this profile, then select exactly one row.
                client.configure_reporting(account_type)
                ids = {SPEND: client.request_report(profile_id, "sp_campaigns", period)}
            else:
                ids = request_reports(client, profile_id=profile_id, account_type=account_type,
                                      timezone=timezone, now=now)
            _validate(ids, names)
            with NamedTemporaryFile("w", dir=cache_dir, encoding="utf-8", delete=False) as pending:
                json.dump(ids, pending)
            os.replace(pending.name, cache)
            raise Pending("Report Ads richiesti. Riprova alla prossima raccolta.")
        _check(cache.stat().st_size <= 1024)
        ids = json.loads(cache.read_bytes(), object_pairs_hook=_unique)
        _validate(ids, names)
        client.configure_reporting(account_type)
        statuses = {
            kind: _poll(client, profile_id, kind, ids[kind], now, zone, period, cache, clock)
            for kind in names
        }
        if not all(statuses.values()):
            raise Pending("Report Ads in elaborazione.")

        def rows(kind):
            _, url, size, expiry = statuses[kind]
            instant = clock()
            _check(instant < expiry)
            result = []
            for row in _download(url, instant, size):
                _check(row["budgetCurrency.value"] == "EUR")
                normalized = client.reporting_v1.normalize(profile_id, REPORT_KEYS[kind], row)
                if normalized is not None:
                    normalized.pop("_reporting_v1", None)  # Scheduler metadata is not signed evidence.
                    result.append(normalized)
            clock()  # No handover across a reporting boundary.
            return result

        if spend:
            created = statuses[SPEND][0]
            if created < hour:
                # Amazon may deduplicate today's request to an older receipt.
                cache.unlink(missing_ok=True)
                raise ReportError("Report della spesa Ads precedente all’ora corrente.")
            amounts = []
            for row in rows(SPEND):
                _check(row["date"] == today.isoformat())
                if ADS_ID.validate_python(row["campaignId"]) == campaign_id:
                    amounts.append(AMOUNT.validate_python(row["cost"]))
            _check(len(amounts) == 1)
            return amounts[0], created

        def loaded(kind, model):
            # The digest binds the private cache. Signed evidence carries Amazon's
            # verified original report ID so it can be reconciled with the provider.
            receipt = model(
                account_id=account_id, profile_id=profile_id, report_type=kind, report_id=ids[kind].split(":")[-1],
                start_date=period[0], end_date=period[1], created_at=statuses[kind][0], rows=rows(kind),
            )
            _check(all(period[0] <= row.date <= period[1] for row in receipt.rows))
            return receipt

        return loaded("spTargeting", Targeting), loaded("spAdvertisedProduct", Products)
    except (Pending, ReportError):
        raise
    except Exception:
        # Client errors, parse errors and validation errors can include the
        # original provider payload, presigned URL or authentication material.
        raise ReportError("Impossibile verificare o scaricare i report Ads.") from None


def fetch_reports(
    client: AdvertisingAPIClient, profile_id: str, account_id: str, account_type: str,
    timezone: str, now: datetime, cache_dir: Path,
) -> tuple[Targeting, Products]:
    """Submit once per scoped mature window, then poll both IDs on each run."""
    return _fetch(client, profile_id, account_id, account_type, timezone, now, cache_dir)


def fetch_spend(
    client: AdvertisingAPIClient, profile_id: str, account_id: str, campaign_id: str,
    timezone: str, now: datetime, cache_dir: Path, *, account_type: str,
) -> tuple[Decimal, datetime]:
    """Return one explicit local-day campaign cost and its provider creation time."""
    _check(campaign_id is not None)
    return _fetch(client, profile_id, account_id, account_type, timezone, now, cache_dir, campaign_id)
