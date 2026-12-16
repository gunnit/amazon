from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.v1 import vendor_insights as api
from app.core.amazon.sp_api_client import SPAPIClient
from app.core.exceptions import AmazonAPIError
from app.models.user import UserRole
from app.services import vendor_insight_documents as docs
from app.services.data_extraction import DAILY_TOTAL_ASIN

D = date(2026, 12, 1)
DAY = dict(startDate=D.isoformat(), endDate=D.isoformat())
ASIN = 'B000TEST01'


def client_for(kind="traffic", start=D, end=D):
    client = Mock()
    client.marketplace.marketplace_id = 'MARKET'
    client._parse_report_date = SPAPIClient._parse_report_date
    client._report_json_payload = SPAPIClient._report_json_payload
    client._create_inventory_request.return_value = {"reportId": "1234"}
    scope = docs._scope(kind, start, end, "MARKET")
    state = dict(scope, reportId="1234", processingStatus="DONE", reportDocumentId="doc")
    client._get_report_status.return_value = state
    document = {"reportSpecification": dict(scope), "trafficAggregate": [dict(DAY, glanceViews=100)],
                "trafficByAsin": [dict(DAY, asin=ASIN, glanceViews=0)]}
    client._download_report_document.return_value = {"document": document}
    return client, state, document


@pytest.mark.parametrize("kind", ["traffic", "margin", "forecast"])
def test_submission_per_kind(kind):
    start = end = None if kind == "forecast" else D
    c, _, _ = client_for(kind, start, end)
    assert docs.submit(c, kind, start, end) == "1234"
    args = c._create_inventory_request.call_args.kwargs
    assert args["marketplaceIds"] == ["MARKET"]
    if kind == "forecast":
        assert args["reportOptions"] == {"sellingProgram": "RETAIL"}
        assert "dataStartTime" not in args and "dataEndTime" not in args
    else:
        assert args["reportOptions"] == {"reportPeriod": "DAY"}
        assert args["dataEndTime"] == args["dataStartTime"] == D.isoformat()


def test_daily_coverage_including_zero_and_missing_denominators():
    client, _, _ = client_for()
    rows = docs.poll(client, 'traffic', D, D, "1234")
    assert rows[0]['asin'] is None and rows[1]['asin'] == ASIN
    facts = api._attach_sales(rows, {(D, DAILY_TOTAL_ASIN): 5, (D, ASIN): 2})
    assert facts[0]['conversion_pct'] == 5 and facts[1]['conversion_pct'] is None
    assert api._attach_sales(rows, {})[0]['conversion_pct'] is None
    assert api._attach_sales(rows, {(D, DAILY_TOTAL_ASIN): 0})[0]['conversion_pct'] == 0
    assert 'ordered_units' not in rows[0]


def test_margin_uses_fraction_and_preserves_missing():
    c, _, doc = client_for("margin")
    doc.update(netPureProductMarginAggregate=[dict(DAY, netPureProductMargin=0.1234)],
               netPureProductMarginByAsin=[dict(DAY, asin=ASIN, netPureProductMargin=None)])
    rows = docs.poll(c, "margin", D, D, "1234")
    assert [r["net_ppm"] for r in rows] == [12.34, None]


def test_forecast_percentiles_and_generation():
    c, _, doc = client_for("forecast", None, None)
    doc["forecastByAsin"] = [dict(asin=ASIN, startDate="2026-12-06", endDate="2026-12-12",
                                 forecastGenerationDate="2026-11-29", meanForecastUnits=1.5,
                                 p70ForecastUnits=2, p80ForecastUnits=3, p90ForecastUnits=4)]
    row, = docs.poll(c, "forecast", None, None, "1234")
    assert (row["mean"], row["p70"], row["p80"], row["p90"]) == (1.5, 2, 3, 4)
    assert row["generated_on"] == "2026-11-29"


@pytest.mark.parametrize("field,value", [
    ("reportType", "other"), ("marketplaceIds", ["wrong"]),
    ("dataStartTime", "2026-12-02"), ("dataEndTime", "2026-11-28"), ("reportOptions", {}),
])
def test_document_must_match_requested_scope(field, value):
    c, _, doc = client_for()
    doc["reportSpecification"][field] = value
    with pytest.raises(AmazonAPIError) as err:
        docs.poll(c, "traffic", D, D, "1234")
    assert err.value.error_code == "REPORT_SCOPE_MISMATCH"


@pytest.mark.parametrize("patch", [
    {"glanceViews": True}, {"glanceViews": 2.5}, {"glanceViews": -1},
    {"glanceViews": float("nan")}, {"asin": "=BAD"}, {"endDate": "2026-12-07"},
])
def test_invalid_report_is_rejected(patch):
    c, _, doc = client_for()
    doc["trafficByAsin"][0].update(patch)
    with pytest.raises(AmazonAPIError) as err:
        docs.poll(c, "traffic", D, D, "1234")
    assert err.value.error_code == "REPORT_DOCUMENT_INVALID"


def test_duplicate_day_and_asin_cannot_double_count():
    c, _, doc = client_for()
    doc["trafficByAsin"] *= 2
    with pytest.raises(AmazonAPIError):
        docs.poll(c, "traffic", D, D, "1234")


@pytest.mark.parametrize("status", ["IN_QUEUE", "IN_PROGRESS", "FATAL", "CANCELLED", "other"])
def test_pending_and_refused_reports_do_not_download(status):
    c, state, _ = client_for()
    state["processingStatus"] = status
    if status.startswith("IN_"):
        assert docs.poll(c, "traffic", D, D, "1234") is None
    else:
        with pytest.raises(AmazonAPIError):
            docs.poll(c, "traffic", D, D, "1234")
    c._download_report_document.assert_not_called()


def test_window_validation():
    today = datetime.now(timezone(timedelta(hours=-8))).date()
    api._check_window("traffic", today - timedelta(days=15), today - timedelta(days=1))
    api._check_window("forecast", None, None)
    for args in (("traffic", today, today), ("margin", None, None),
                 ("margin", today - timedelta(days=16), today - timedelta(days=1)),
                 ("forecast", D, D)):
        with pytest.raises(HTTPException) as exc:
            api._check_window(*args)
        assert exc.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("post,role,status", [(True, UserRole.VIEWER, 403), (False, None, 404),
                                              (True, UserRole.MEMBER, 404), (True, UserRole.ADMIN, 404)])
async def test_request_needs_edit_access_and_active_vendor(monkeypatch, post, role, status):
    func = AsyncMock()
    monkeypatch.setattr(api, "vendor_insights", func)
    db = AsyncMock()
    db.scalar.side_effect = [role, None] if post else [None]
    with pytest.raises(HTTPException) as exc:
        await api._report(uuid4(), "forecast", None, None, SimpleNamespace(id=uuid4()),
                          SimpleNamespace(id=uuid4()), db, post)
    assert exc.value.status_code == status
    func.assert_not_called()
