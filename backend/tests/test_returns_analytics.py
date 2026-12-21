from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api.v1 import analytics
from app.services import return_metrics


class FakeResult:
    def __init__(self, *, rows=None, scalar_value=None, scalar_rows=None):
        self._rows = rows or []
        self._scalar_value = scalar_value
        self._scalar_rows = scalar_rows or []

    def all(self):
        return self._rows

    def scalar(self):
        return self._scalar_value

    def scalars(self):
        return SimpleNamespace(all=lambda: self._scalar_rows)


class FakeDb:
    def __init__(self, responses):
        self._responses = list(responses)
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        return self._responses.pop(0)


def metrics_stub(monkeypatch, **values):
    defaults = dict(coverage="full", missing_marketplaces=[], sources=["seller_fba"], seller_report_days=None,
                    denominator_sources=[], daily_units={}, asin_units={}, rate_asins=set(), rate_days=set(),
                    total_units=None, return_rate=None, superseded_events=set())
    metric = SimpleNamespace(**(defaults | values))
    monkeypatch.setattr(return_metrics, "return_period_metrics", AsyncMock(return_value=metric))


@pytest.mark.asyncio
async def test_returns_endpoint_aggregates_counts_and_rates(monkeypatch):
    first, second = date(2026, 4, 1), date(2026, 4, 2)
    metrics_stub(monkeypatch, total_returns=6, total_units=120, return_rate=5.0,
                 daily_returns={first: 4, second: 2}, daily_units={first: 100, second: 20},
                 rate_days={first, second}, asin_units={"B001TEST": 50, "B002TEST": 70},
                 rate_asins={"B001TEST", "B002TEST"})
    account_id = uuid4()
    db = FakeDb([
        FakeResult(scalar_rows=[account_id]),
        FakeResult(rows=[
            SimpleNamespace(reason="Damaged", quantity=4),
            SimpleNamespace(reason="No Longer Needed", quantity=2),
        ]),
        FakeResult(rows=[
            SimpleNamespace(asin="B001TEST", sku="SKU-1", title=None, marketplace_countries=["IT", "ES"], quantity_returned=4),
            SimpleNamespace(asin="B002TEST", sku="SKU-2", title=None, marketplace_countries=["DE"], quantity_returned=2),
        ]),
        FakeResult(rows=[
            SimpleNamespace(asin="B001TEST", reason="Damaged", disposition="SELLABLE", quantity=4),
            SimpleNamespace(asin="B002TEST", reason="No Longer Needed", disposition="DEFECTIVE", quantity=2),
        ]),
    ])

    response = await analytics.get_returns_analysis(
        current_user=None,
        organization=SimpleNamespace(id=uuid4()),
        db=db,
        account_id=account_id,
        account_ids=None,
        date_from=date(2026, 4, 1),
        date_to=date(2026, 4, 2),
        asin=None,
        limit=10,
    )

    assert response.summary.total_returns == 6
    assert response.summary.total_ordered_units == 120
    assert response.summary.return_rate_available is True
    assert response.summary.return_rate == 5.0
    assert response.summary.top_reason == "Damaged"
    assert response.summary.unique_asins == 2
    assert response.return_rate_over_time[0].return_rate == 4.0
    assert response.return_rate_over_time[1].return_rate == 10.0
    assert response.reason_breakdown[0].share_percent == pytest.approx(66.6667, rel=1e-4)
    assert response.top_asins_by_returns[0].asin == "B001TEST"
    assert response.top_asins_by_returns[0].marketplace_countries == ["ES", "IT"]
    assert response.top_asins_by_returns[0].primary_reason == "Damaged"
    assert response.top_asins_by_returns[0].return_rate == 8.0
    assert response.top_asins_by_return_rate[0].asin == "B001TEST"


@pytest.mark.asyncio
async def test_returns_endpoint_gracefully_falls_back_without_order_data(monkeypatch):
    metrics_stub(monkeypatch, total_returns=3, daily_returns={date(2026, 4, 3): 3})
    account_id = uuid4()
    db = FakeDb([
        FakeResult(scalar_rows=[account_id]),
        FakeResult(rows=[
            SimpleNamespace(reason="Unknown", quantity=3),
        ]),
        FakeResult(rows=[
            SimpleNamespace(asin="B009TEST", sku="SKU-9", title=None, marketplace_countries=["IT"], quantity_returned=3),
        ]),
        FakeResult(rows=[
            SimpleNamespace(asin="B009TEST", reason="Unknown", disposition="SELLABLE", quantity=3),
        ]),
    ])

    response = await analytics.get_returns_analysis(
        current_user=None,
        organization=SimpleNamespace(id=uuid4()),
        db=db,
        account_id=None,
        account_ids=[account_id],
        date_from=date(2026, 4, 3),
        date_to=date(2026, 4, 3),
        asin=None,
        limit=10,
    )

    assert response.summary.total_returns == 3
    assert response.summary.total_ordered_units is None
    assert response.summary.return_rate_available is False
    assert response.summary.return_rate is None
    assert response.return_rate_over_time[0].return_rate is None
    assert response.top_asins_by_returns[0].return_rate is None
    assert response.top_asins_by_return_rate == []
