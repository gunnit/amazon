"""Resume slow Seller reports from Amazon's per-seller Reports API queue."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import gzip
import io
from time import monotonic, sleep

from app.config import settings
from app.core.exceptions import AmazonAPIError

REPORTS = {
    "fba": "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA",
    "mfn": "GET_FLAT_FILE_RETURNS_DATA_BY_RETURN_DATE",
}
PENDING = {"IN_QUEUE", "IN_PROGRESS"}
ONE_DAY = timedelta(days=1)
MAX_DOCUMENT = 8 * 1024 * 1024


def _download(api, document_id):
    """The SDK's automatic GET ignores its configured timeout and loads the entire file."""
    import requests

    try:
        meta = api.get_report_document(document_id).payload
        url = meta["url"]
        if not url.startswith("https://") or meta.get("reportDocumentId", document_id) != document_id:
            raise ValueError("Invalid metadata")
        deadline = monotonic() + 45
        data = bytearray()
        with requests.get(url, timeout=(5, 20), stream=True, allow_redirects=False,
                          headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                raise ValueError("Download failed")
            for chunk in response.raw.stream(64 * 1024, decode_content=False):
                if monotonic() > deadline or len(data) + len(chunk) > MAX_DOCUMENT:
                    raise ValueError("Document exceeded limits")
                data.extend(chunk)
            if int(response.headers.get("content-length", len(data))) != len(data):
                raise ValueError("Incomplete document")
            encoding = meta.get("compressionAlgorithm") or response.headers.get("content-encoding", "")
        if encoding.lower() == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(MAX_DOCUMENT + 1)
        if len(data) > MAX_DOCUMENT:
            raise ValueError("Document exceeded limits")
        return bytes(data)
    except Exception:
        # Never include the signed link or row data in logs.
        raise AmazonAPIError("Seller document unavailable", error_code="REPORT_DOWNLOAD_FAILED") from None


def _utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not stamp.tzinfo:
        raise ValueError("Missing timezone")
    return stamp.astimezone(timezone.utc)


def _window(report, market, source):
    """Only trust complete UTC days from the correct, single-market report."""
    if (not report.get("reportId") or report.get("marketplaceIds") != [market]
            or report.get("reportType") != REPORTS[source]):
        return None
    try:
        first = _utc(report["dataStartTime"])
        last = _utc(report["dataEndTime"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if first.time() != time.min:
        return None
    # Legacy 60-day requests ended at midnight of the following day.
    if last.time() == time.min:
        last -= ONE_DAY
    elif last.time() < time(23, 59, 59):
        return None
    if not 0 <= (last.date() - first.date()).days < 60 or last.date() >= datetime.now(timezone.utc).date():
        return None
    return first.date(), last.date()


class SellerReturnReports:
    """One bounded lookup per seller, including reports submitted before a restart."""

    def __init__(self, client, account):
        self.client = client
        self.account_id = account.id
        self.market = client.marketplace.marketplace_id
        if client.is_vendor or self.market != account.marketplace_id:
            raise AmazonAPIError("Seller marketplace mismatch", error_code="REPORT_SCOPE_MISMATCH")
        self.api = client._reports_api()
        self.api.timeout = (5, 20)
        try:
            response = self.api.get_reports(
                reportTypes=list(REPORTS.values()), marketplaceIds=[self.market], pageSize=100,
                createdSince=(datetime.now(timezone.utc) - 3 * ONE_DAY).isoformat(),
            )
            # Do not silently duplicate a request if the list is incomplete.
            if (getattr(response, "next_token", None) or response.payload.get("nextToken")
                    or not isinstance(response.payload.get("reports"), list)):
                raise ValueError("Incomplete report list")
            self.recent = sorted(response.payload["reports"], key=lambda r: _utc(r["createdTime"]), reverse=True)
        except Exception:
            raise AmazonAPIError("Seller returns queue unavailable", error_code="RETURNS_QUEUE_UNAVAILABLE") from None

    def find(self, source, start, end, *, prior=False):
        failed = None
        for report in self.recent:
            interval = _window(report, self.market, source)
            if not interval:
                continue
            lower, upper = interval
            if prior:
                # A daily sync may roll forward before Amazon finishes yesterday's request.
                if (report.get("processingStatus") == "DONE" and ONE_DAY <= end - upper <= 2 * ONE_DAY
                        and upper - lower == end - start):
                    return report, interval
            elif lower <= start and end <= upper:
                # Resume a wider pending request too. A cancelled wider request
                # must not suppress a narrower retry.
                if report.get("processingStatus") in {"CANCELLED", "FATAL"}:
                    # A failed duplicate can be newer than a valid document
                    # for the same window. Only fall back to the failure when
                    # there is no matching result or request left to resume.
                    if interval == (start, end) and failed is None:
                        failed = (report, interval)
                    continue
                if interval == (start, end) or report.get("processingStatus") in PENDING | {"DONE"}:
                    return report, interval
        return failed or (None, None)

    def fetch(self, source: str, start: date, end: date, daily: bool):
        state, window = self.find(source, start, end)
        if state is None:
            result = self.client._create_report_request(
                self.api, reportType=REPORTS[source], marketplaceIds=[self.market],
                dataStartTime=datetime.combine(start, time.min, timezone.utc).isoformat(),
                dataEndTime=datetime.combine(end, time.max, timezone.utc).isoformat(),
            )
            if not result.get("reportId"):
                raise AmazonAPIError("Missing Seller report ID", error_code="REPORT_CREATE_FAILED")
            state = {"reportId": result["reportId"], "processingStatus": "IN_QUEUE"}
            window = (start, end)

        # Never hold the sync for the old 40 x 15s loop. A retry or tomorrow's
        # sync can resume this same ID from Amazon, including after a timeout.
        for _ in range(2):
            if state.get("processingStatus") not in PENDING:
                break
            sleep(min(15, settings.SP_API_REPORT_POLL_INTERVAL_SECONDS))
            report_id = state["reportId"]
            state = self.client._get_report_status(self.api, report_id)
            if state.get("reportId") != report_id or _window(state, self.market, source) != window:
                raise AmazonAPIError("Unexpected Seller return scope", error_code="REPORT_SCOPE_MISMATCH")
        if daily and state.get("processingStatus") in PENDING | {"CANCELLED", "FATAL"}:
            prior, prior_window = self.find(source, start, end, prior=True)
            if prior:
                state, window = prior, prior_window
        status = state.get("processingStatus")
        if status in PENDING:
            raise AmazonAPIError("Seller report still pending", error_code="REPORT_PENDING")
        if status in {"CANCELLED", "FATAL"}:
            raise AmazonAPIError("Seller report unavailable", error_code=f"REPORT_{status}")
        if status != "DONE" or not state.get("reportDocumentId"):
            raise AmazonAPIError("Invalid Seller return report", error_code="REPORT_STATUS_INVALID")
        return _download(self.api, state["reportDocumentId"]), window
