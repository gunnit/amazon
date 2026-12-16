"""Poll scoped Sponsored Products receipts. Cache IDs only, never signed URLs.

https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/OfflineReport_prod_3p.json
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

from app.core.amazon.advertising_client import ADS_API_ENDPOINTS, DEFAULT_REPORT_CONFIGS, AdvertisingAPIClient
from app.core.exceptions import AmazonAPIError
from app.services.ads_automation.optimizer import Amount, Identifier, history_period
from app.services.ads_automation.reports import AdsId, Products, Targeting, request_reports

# No wildcard S3 hosts. Other delivery locations require independent verification.
DOWNLOAD_HOST = "offline-report-storage-eu-west-1-prod.s3.eu-west-1.amazonaws.com"
MAX_COMPRESSED = 32 * 1024 * 1024
MAX_JSON = 64 * 1024 * 1024
CONFIGS = {
    "spTargeting": DEFAULT_REPORT_CONFIGS["sp_keyword_targeting"],
    "spAdvertisedProduct": DEFAULT_REPORT_CONFIGS["sp_advertised_product"],
}
SPEND = "spCampaigns"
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
    _check(all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", v) for v in ids.values()))
    _check(len(set(ids.values())) == len(names))


def _check_config(config, report_type):
    expected = DEFAULT_REPORT_CONFIGS["sp_campaigns"] if report_type == SPEND else CONFIGS[report_type]
    _check(config["reportTypeId"] == report_type and config["adProduct"] == "SPONSORED_PRODUCTS"
           and config["timeUnit"] == "DAILY" and config["format"] == "GZIP_JSON"
           and config["groupBy"] == expected.group_by)
    _check(set(config) <= {"adProduct", "columns", "filters", "format", "groupBy", "reportTypeId", "timeUnit"})
    columns = config["columns"]
    required = set(expected.columns)
    if report_type != SPEND:
        required.add("adGroupId")
    _check(isinstance(columns, list) and len(columns) == len(set(columns)) and set(columns) == required)
    filters = config.get("filters")
    if expected.filters:
        _check(isinstance(filters, list) and len(filters) == 1 and filters[0]["field"] == "keywordType"
               and sorted(filters[0]["values"]) == sorted(expected.filters[0]["values"]))
    else:
        _check(filters is None or filters == [])


def _poll(client, profile_id, report_type, receipt, now, zone, period, cache, clock):
    try:
        response = client._request(
            "GET", f"/reporting/reports/{receipt}", profile_id=profile_id,
            headers={"Accept": "application/vnd.getasyncreportresponse.v3+json"},
        )
    except AmazonAPIError as exc:
        if exc.error_code == "REPORT_EXPIRED":
            cache.unlink(missing_ok=True)
        raise
    _check(response.status_code == 200)
    payload = json.loads(response.content, object_pairs_hook=_unique)
    _check(payload["reportId"] == receipt and payload["startDate"] == period[0].isoformat()
           and payload["endDate"] == period[1].isoformat())
    _check_config(payload["configuration"], report_type)
    created = _date(payload["createdAt"])
    _check(created.astimezone(zone).date() == now.astimezone(zone).date()
           and timedelta(0) <= now - created <= timedelta(hours=24))
    _check(created <= _date(payload["updatedAt"]) <= clock())
    if payload["status"] in ("PENDING", "PROCESSING"):
        return None
    if payload["status"] == "FAILED":
        cache.unlink(missing_ok=True)
    _check(payload["status"] == "COMPLETED" and not payload.get("failureReason"))
    if payload.get("generatedAt"):
        _check(created <= _date(payload["generatedAt"]) <= clock())
    return created, payload["url"], payload.get("fileSize"), _date(payload["urlExpiresAt"])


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
        names = {SPEND} if spend else CONFIGS.keys()
        hour = now.astimezone(zone).replace(minute=0, second=0, microsecond=0).astimezone(UTC)

        def clock():
            # A status response may mint its signed URL after polling starts.
            point = now + timedelta(seconds=monotonic() - started)
            _check(point.astimezone(zone).date() == today and (not spend or point < hour + timedelta(hours=1)))
            return point

        scope = [client.base_url, client.client_id, client.refresh_token, account_id, profile_id,
                 account_type, timezone, *map(str, period), hour.isoformat() if spend else None]
        key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cache = cache_dir / f"ads-{key}.json"
        _check(not cache.is_symlink())
        if not cache.exists():
            if spend:
                # The campaign report is profile-wide. Reuse its ID across
                # campaigns in this profile, then select exactly one row.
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
            result = _download(url, instant, size)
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
            receipt = model(
                account_id=account_id, profile_id=profile_id, report_type=kind, report_id=ids[kind],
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
    timezone: str, now: datetime, cache_dir: Path,
) -> tuple[Decimal, datetime]:
    """Return one explicit local-day campaign cost and its provider creation time."""
    _check(campaign_id is not None)
    return _fetch(client, profile_id, account_id, None, timezone, now, cache_dir, campaign_id)
