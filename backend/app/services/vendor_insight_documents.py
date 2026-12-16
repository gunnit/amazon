"""Scoped Amazon Vendor Analytics report submission and document validation."""
from datetime import date
from math import isfinite
import re

from app.core.exceptions import AmazonAPIError

_TYPES = {
    "traffic": "GET_VENDOR_TRAFFIC_REPORT",
    "margin": "GET_VENDOR_NET_PURE_PRODUCT_MARGIN_REPORT",
    "forecast": "GET_VENDOR_FORECASTING_REPORT",
}


def _scope(kind, start, end, marketplace):
    params = {"reportType": _TYPES[kind], "marketplaceIds": [marketplace]}
    if kind == "forecast":
        if start is not None or end is not None:
            raise ValueError("Forecast only supports the latest publication")
        params["reportOptions"] = {"sellingProgram": "RETAIL"}
    else:
        if not start or not end or not 0 <= (end - start).days < 15:
            raise ValueError("Daily Vendor reports support 1 to 15 days")
        params.update(dataStartTime=start.isoformat(), dataEndTime=end.isoformat(),
                      reportOptions={"reportPeriod": "DAY"})
    return params


def submit(client, kind, start, end):
    params = _scope(kind, start, end, client.marketplace.marketplace_id)
    # This helper bounds the SDK timeout and retries only an explicit throttle.
    result = client._create_inventory_request(client._reports_api(), **params)
    rid = result.get("reportId")
    if not isinstance(rid, str) or not rid.strip() or len(rid) > 128:
        raise AmazonAPIError("Missing Vendor report id", error_code="REPORT_CREATE_FAILED")
    return rid


def _check_scope(client, data, expected, *, document=False):
    if not isinstance(data, dict) or any(data.get(k) != expected[k] for k in ("reportType", "marketplaceIds")):
        raise AmazonAPIError("Unexpected report scope", error_code="REPORT_SCOPE_MISMATCH")
    for key in ("dataStartTime", "dataEndTime"):
        if key in expected and (document or key in data):
            if client._parse_report_date(data.get(key)) != date.fromisoformat(expected[key]):
                raise AmazonAPIError("Unexpected report dates", error_code="REPORT_SCOPE_MISMATCH")
    if document:
        opts = data.get("reportOptions")
        if not isinstance(opts, dict) or any(opts.get(k) != v for k, v in expected["reportOptions"].items()):
            raise AmazonAPIError("Unexpected report options", error_code="REPORT_SCOPE_MISMATCH")


def _number(raw, *, signed=False):
    if raw is None:
        return None
    if type(raw) not in (int, float) or not isfinite(raw) or (raw < 0 and not signed):
        raise ValueError("Invalid metric")
    return raw


def _normalize(doc, kind, start, end):
    if kind == "forecast":
        groups = [("forecastByAsin", False)]
    else:
        prefix = "traffic" if kind == "traffic" else "netPureProductMargin"
        groups = [(prefix + "Aggregate", True), (prefix + "ByAsin", False)]
    result, seen, editions = [], set(), set()
    for key, aggregate in groups:
        if not isinstance(doc.get(key), list):
            raise ValueError("Missing report rows")
        for raw in doc[key]:
            if not isinstance(raw, dict):
                raise ValueError("Invalid report row")
            first, last = date.fromisoformat(raw["startDate"]), date.fromisoformat(raw["endDate"])
            if kind == "forecast":
                if (last - first).days != 6:
                    raise ValueError("Invalid forecast week")
            elif first != last or not start <= first <= end:
                raise ValueError("Unexpected daily date")
            asin = raw.get("asin")
            if aggregate:
                if asin is not None:
                    raise ValueError("Unexpected aggregate ASIN")
            elif not isinstance(asin, str) or not re.fullmatch(r"[A-Z0-9]{10}", asin):
                raise ValueError("Missing or invalid ASIN")
            if (first, asin) in seen:
                raise ValueError("Duplicate daily or weekly value")
            seen.add((first, asin))
            row = dict(asin=asin, start_date=first.isoformat(), end_date=last.isoformat())
            if kind == "traffic":
                views = _number(raw["glanceViews"])
                if views is not None and not float(views).is_integer():
                    raise ValueError("Invalid view count")
                row["glance_views"] = views
            elif kind == "margin":
                margin = _number(raw["netPureProductMargin"], signed=True)
                row["net_ppm"] = round(margin * 100, 6) if margin is not None else None
            else:
                edition = date.fromisoformat(raw["forecastGenerationDate"])
                editions.add(edition)
                if len(editions) > 1:
                    raise ValueError("Mixed forecast generations")
                row["generated_on"] = edition.isoformat()
                for metric in ("mean", "p70", "p80", "p90"):
                    row[metric] = _number(raw.get(metric + "ForecastUnits"))
                if not any(row[k] is not None for k in ("mean", "p70", "p80", "p90")):
                    raise ValueError("Missing forecast values")
            result.append(row)
    return result


def poll(client, kind, start, end, report_id):
    expected = _scope(kind, start, end, client.marketplace.marketplace_id)
    api = client._reports_api()
    api.timeout = (5, 10)
    state = client._get_report_status(api, report_id)
    _check_scope(client, state, expected)
    if state.get("reportId") != report_id:
        raise AmazonAPIError("Different report id", error_code="REPORT_SCOPE_MISMATCH")
    status = state.get("processingStatus")
    if status in ("IN_QUEUE", "IN_PROGRESS"):
        return None
    if status in ("FATAL", "CANCELLED"):
        raise AmazonAPIError("Amazon did not generate the report", error_code="REPORT_" + status)
    if status != "DONE" or not state.get("reportDocumentId"):
        raise AmazonAPIError("Invalid report state", error_code="REPORT_STATUS_INVALID")
    payload = client._download_report_document(api, state["reportDocumentId"])
    try:
        doc = client._report_json_payload(payload)
        if not isinstance(doc, dict):
            raise ValueError("Invalid report document")
        _check_scope(client, doc.get("reportSpecification"), expected, document=True)
        return _normalize(doc, kind, start, end)
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise AmazonAPIError("Invalid Vendor report", error_code="REPORT_DOCUMENT_INVALID") from exc
