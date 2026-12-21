import io
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from app.services.forecast_export_service import build_forecast_workbook_bytes
from app.services.forecast_service import ForecastService


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class FakeAsyncSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.execute_calls = 0
        self.added = []
        self.flushed = False
        self.refreshed = False

    async def execute(self, query):
        self.execute_calls += 1
        if not self._responses:
            raise AssertionError("Unexpected execute call")
        return FakeResult(self._responses.pop(0))

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        self.flushed = True

    async def refresh(self, obj):
        self.refreshed = True


def _rows(count: int, start: date) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(date=start + timedelta(days=offset), value=100 + offset)
        for offset in range(count)
    ]


@pytest.mark.asyncio
async def test_generate_forecast_for_asin_with_limited_daily_history():
    account_id = uuid4()
    session = FakeAsyncSession([
        _rows(15, date(2025, 10, 1)),
    ])
    service = ForecastService(session)  # type: ignore[arg-type]

    forecast = await service.generate_forecast(
        account_id=account_id,
        asin="B0TESTASIN",
        horizon_days=14,
        model="simple",
    )

    assert session.execute_calls == 1
    assert session.flushed is True
    assert session.refreshed is True
    assert forecast.asin == "B0TESTASIN"
    assert len(forecast.predictions) == 14
    assert forecast.predictions[0]["date"] == (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    assert forecast.data_quality_notes is not None
    assert "Less than 28 days of data" in forecast.data_quality_notes
    assert "Using simplified model due to limited history" in forecast.data_quality_notes


@pytest.mark.asyncio
async def test_generate_forecast_fails_when_history_is_insufficient():
    account_id = uuid4()
    session = FakeAsyncSession([
        _rows(5, date(2025, 10, 1)),
    ])
    service = ForecastService(session)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="Insufficient historical data"):
        await service.generate_forecast(
            account_id=account_id,
            asin="B0TESTASIN",
            horizon_days=14,
            model="simple",
        )

    assert session.execute_calls == 1
    assert session.added == []


@pytest.mark.asyncio
async def test_generate_forecast_sets_confidence_level_from_mape(monkeypatch):
    account_id = uuid4()
    session = FakeAsyncSession([
        _rows(20, date(2026, 1, 1)),
    ])
    service = ForecastService(session)  # type: ignore[arg-type]

    async def fake_metrics(*args, **kwargs):
        return 12.0, 5.0

    monkeypatch.setattr(service, "_calculate_metrics", fake_metrics)

    forecast = await service.generate_forecast(
        account_id=account_id,
        asin=None,
        horizon_days=7,
        model="simple",
    )

    assert forecast.confidence_level == "high"
    assert forecast.data_quality_notes is not None
    assert "Less than 28 days of data" in forecast.data_quality_notes


def _monthly_rows(start: date, count: int) -> list[SimpleNamespace]:
    """One row per calendar month, values cycling to look like real sales."""
    rows = []
    for i in range(count):
        month_index = (start.year * 12 + start.month - 1) + i
        d = date(month_index // 12, month_index % 12 + 1, 1)
        rows.append(SimpleNamespace(date=d, value=5000 + (i % 6) * 500))
    return rows


@pytest.mark.asyncio
async def test_monthly_forecast_projects_into_the_future_when_data_is_stale():
    """A stale vendor series must never emit a single point in the past — the
    forecast has to start at the current month and go forward."""
    account_id = uuid4()
    # 24 months ending two months before today, so the last data month is stale.
    today = date.today().replace(day=1)
    last_data = date(
        (today.year * 12 + today.month - 1 - 2) // 12,
        (today.year * 12 + today.month - 1 - 2) % 12 + 1,
        1,
    )
    start = date(
        (last_data.year * 12 + last_data.month - 1 - 23) // 12,
        (last_data.year * 12 + last_data.month - 1 - 23) % 12 + 1,
        1,
    )
    session = FakeAsyncSession([_monthly_rows(start, 24)])
    service = ForecastService(session)  # type: ignore[arg-type]

    forecast = await service.generate_forecast(
        account_id=account_id,
        asin=None,
        horizon_days=90,
        model="prophet",
    )

    assert forecast.model_used == "monthly"
    pred_dates = [
        date.fromisoformat(p["date"]) if isinstance(p["date"], str) else p["date"]
        for p in forecast.predictions
    ]
    assert len(pred_dates) == 3
    # First prediction is the current month, every prediction is >= today.
    assert pred_dates[0] == today
    assert all(d >= today for d in pred_dates)
    # Months are consecutive and forward.
    assert pred_dates == sorted(pred_dates)
    assert pred_dates[0] != pred_dates[1]


@pytest.mark.asyncio
async def test_calculate_metrics_uses_prophet_for_prophet_models(monkeypatch):
    service = ForecastService(FakeAsyncSession([]))  # type: ignore[arg-type]
    historical_data = [
        {"date": date(2026, 1, 1) + timedelta(days=offset), "value": float(100 + offset)}
        for offset in range(21)
    ]
    calls = []

    async def fake_prophet(train, horizon, strategy, fallback_horizon=None):
        calls.append((len(train), horizon, strategy["label"], fallback_horizon))
        return [
            {
                "date": (train[-1]["date"] + timedelta(days=index + 1)).isoformat(),
                "value": train[-1]["value"],
                "lower": train[-1]["value"] - 5,
                "upper": train[-1]["value"] + 5,
            }
            for index in range(horizon)
        ]

    monkeypatch.setattr(service, "_prophet_forecast", fake_prophet)

    mape, rmse = await service._calculate_metrics(
        historical_data,
        model="prophet",
        strategy={"label": "medium"},
    )

    assert calls == [(14, 7, "medium", 7)]
    assert mape >= 0
    assert rmse >= 0


def _fake_forecast(predictions, horizon_days, *, model_used="prophet"):
    return SimpleNamespace(
        asin="B0TESTASIN",
        forecast_type="sales",
        model_used=model_used,
        generated_at=datetime(2026, 6, 1, 9, 0),
        forecast_horizon_days=horizon_days,
        predictions=predictions,
        mape=12.0,
        rmse=5.0,
        confidence_level="high",
        data_quality_notes=None,
    )


def _horizon_cell(workbook_bytes: bytes, horizon_label: str) -> str:
    ws = load_workbook(io.BytesIO(workbook_bytes)).worksheets[0]
    for row in ws.iter_rows(min_col=1, max_col=2):
        if row[0].value == horizon_label:
            return str(row[1].value)
    raise AssertionError(f"Horizon label {horizon_label!r} not found in summary sheet")


@pytest.mark.parametrize(
    "lang, expected",
    [("it", "3 mesi"), ("en", "3 months")],
)
def test_excel_horizon_reads_months_for_monthly_forecast(lang, expected):
    horizon_label = "Orizzonte Previsione" if lang == "it" else "Forecast Horizon"
    predictions = [
        {"date": date(2026, 6, 1).isoformat(), "value": 5000.0},
        {"date": date(2026, 7, 1).isoformat(), "value": 5200.0},
        {"date": date(2026, 8, 1).isoformat(), "value": 5100.0},
    ]
    forecast = _fake_forecast(predictions, horizon_days=90, model_used="monthly")
    workbook_bytes = build_forecast_workbook_bytes(
        forecast, "Acme", template="corporate", language=lang
    )
    assert _horizon_cell(workbook_bytes, horizon_label) == expected


@pytest.mark.parametrize(
    "lang, expected",
    [("it", "14 giorni"), ("en", "14 days")],
)
def test_excel_horizon_reads_days_for_daily_forecast(lang, expected):
    horizon_label = "Orizzonte Previsione" if lang == "it" else "Forecast Horizon"
    predictions = [
        {"date": (date(2026, 6, 1) + timedelta(days=offset)).isoformat(), "value": 100.0 + offset}
        for offset in range(14)
    ]
    forecast = _fake_forecast(predictions, horizon_days=14, model_used="simple")
    workbook_bytes = build_forecast_workbook_bytes(
        forecast, "Acme", template="corporate", language=lang
    )
    assert _horizon_cell(workbook_bytes, horizon_label) == expected


@pytest.mark.parametrize("language", ["it", "en"])
def test_exports_keep_forecast_without_model_accuracy(language, monkeypatch):
    from app.services import forecast_pdf_service as pdf
    from app.services.forecast_export_service import ForecastExportContext, _build_ai_payload

    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    forecast = _fake_forecast([{"date": tomorrow.isoformat(), "value": 100.0}], horizon_days=1)
    forecast.generated_at = datetime.now(timezone.utc)
    forecast.confidence_interval = 0.95
    forecast.data_quality_notes = ["Short history — fewer than 12 months limits reliability"]
    context = ForecastExportContext(forecast, "Acme", language, "corporate", [])
    payload = _build_ai_payload(context)
    assert payload["metrics"]["total_predicted"] == 100
    assert "confidence_level" not in payload
    assert not ({"mape", "rmse"} & payload["metrics"].keys())

    data = build_forecast_workbook_bytes(forecast, "Acme", template="corporate", language=language)
    book = load_workbook(io.BytesIO(data))
    assert any(cell.value == 100 for row in book.worksheets[1] for cell in row)
    cells = [str(cell.value) for row in book.worksheets[0] for cell in row]

    original = pdf.Table
    def capture_table(rows, **kwargs):
        cells.extend(str(cell) for row in rows for cell in row)
        return original(rows, **kwargs)

    monkeypatch.setattr(pdf, "Table", capture_table)
    document = pdf.ForecastInsightsPdfBuilder(
        title="Forecast", account_name="Acme", asin=forecast.asin,
        forecast_type="sales", model_used=forecast.model_used, horizon_days=1,
        confidence_interval=0.95, generated_at=forecast.generated_at,
        metrics={**payload["metrics"], "mape": 12, "rmse": 5}, analysis={}, language=language,
    ).build()
    assert document.startswith(b"%PDF") and "EUR 100.00" in cells
    for term in ("MAPE", "RMSE", "Confidence", "Confidenza", "Affidabilità", "Reliability"):
        assert not any(term in cell for cell in cells)


@pytest.mark.asyncio
async def test_invalid_forecast_asin_is_rejected_before_database_access():
    from app.api.v1.forecasts import generate_forecast
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as error:
        await generate_forecast(uuid4(), asin="ABC")
    assert error.value.status_code == 422


def test_saved_forecast_excludes_elapsed_days_from_workbook_peak_and_deck():
    from app.api.v1.exports import _forecast_summary_lines

    today = datetime.now(timezone.utc).date()
    predictions = [{"date": (today + timedelta(days=d)).isoformat(), "value": amount}
                   for d, amount in [(1, 27), (-1, 400), (0, 100), (2, 33)]]
    fc = _fake_forecast(predictions, 4, model_used="simple")
    fc.generated_at = datetime.combine(today, datetime.min.time())
    book = load_workbook(io.BytesIO(build_forecast_workbook_bytes(fc, "Example", template="clean", language="en")))
    summary = {r[1]: r[2] for r in book.worksheets[0].values}
    assert summary["Original forecast total"] == 560
    assert summary["Remaining forecast"] == 60
    assert summary["Peak Value"] == 33
    assert summary["Peak Day"].startswith(predictions[3]["date"])
    assert [r[-1] for r in list(book.worksheets[1].values)[1:]] == [
        "Elapsed / excluded", "Elapsed / excluded", "Included", "Included",
    ]
    line, = _forecast_summary_lines([fc], lambda en, it: en, str, str)
    assert "60.0 total" in line and predictions[0]["date"] in line
    from app.services.forecast_export_service import ForecastExportContext, _build_ai_payload

    fc.confidence_interval = 0.95
    context = ForecastExportContext(fc, "Example", "en", "clean", [])
    payload = _build_ai_payload(context)
    assert payload["predictions"] == [predictions[0], predictions[3]]
    assert payload["metrics"]["total_predicted"] == 60
    assert payload["horizon_days"] == 2

    fc.predictions = predictions[1:3]
    with pytest.raises(ValueError, match="Forecast expired"):
        _build_ai_payload(context)
    assert _forecast_summary_lines([fc], lambda en, it: en, str, str) == []
    book = load_workbook(io.BytesIO(build_forecast_workbook_bytes(fc, "Example", template="clean", language="en")))
    assert "Expired forecast" in [r[1] for r in book.worksheets[0].values]


@pytest.mark.asyncio
async def test_expired_forecast_insights_rejected_before_job_creation(monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    from app.api.v1.exports import create_forecast_export_package
    from app.schemas.exports import ForecastExportCreate
    from app.services.forecast_export_service import ForecastExportContext, ForecastExportService

    day = datetime.now(timezone.utc).date() - timedelta(days=1)
    fc = _fake_forecast([{"date": day.isoformat(), "value": 50}], 1)
    context = ForecastExportContext(fc, "Demo", "en", "clean", [])
    monkeypatch.setattr(ForecastExportService, "_get_forecast_context", AsyncMock(return_value=context))
    request = ForecastExportCreate(forecast_id=str(uuid4()), include_insights=True)
    with pytest.raises(HTTPException) as error:
        await create_forecast_export_package(request, SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4()), None)
    assert error.value.status_code == 422
    assert "expired" in error.value.detail
