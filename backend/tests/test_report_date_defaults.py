"""Check each request against the current calendar, including after a year boundary."""
from datetime import date, timedelta
from inspect import signature
from types import SimpleNamespace

import pytest

from app.api.v1 import analytics, exports, reports


@pytest.mark.parametrize("module,endpoint", [
    (analytics, analytics.get_dashboard_kpis),
    (analytics, analytics.get_ads_vs_organic),
    (reports, reports.get_sales_data),
    (exports, exports.export_to_powerpoint),
])
def test_dynamic_inclusive_month(monkeypatch, module, endpoint):
    parameters = signature(endpoint).parameters
    start, end = ("date_from", "date_to") if "date_from" in parameters else ("start_date", "end_date")
    for day in [date(2026, 12, 31), date(2027, 1, 1)]:
        monkeypatch.setattr(module, "date", SimpleNamespace(today=lambda: day))
        assert parameters[end].default.default_factory() == day
        assert parameters[start].default.default_factory() == day - timedelta(days=29)
        if module is analytics:
            assert analytics._resolve_optional_date_range(None, None) == (day - timedelta(days=29), day)
            assert analytics._resolve_optional_date_range(day, None) == (day, None)
