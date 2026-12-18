"""Vendor Orders v1 contracts against synthetic SP-API pages."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.amazon import sp_api_client as sp
from app.services.order_hours import vendor_hours


class Clock(datetime):
    @classmethod
    def now(cls, tz):
        return cls(2026, 8, 31, 11, 22, 33, tzinfo=tz)


@pytest.fixture
def vendor(monkeypatch):
    monkeypatch.setattr(sp, "datetime", Clock)
    api = SimpleNamespace(get_purchase_orders=Mock())
    monkeypatch.setattr(sp.SPAPIClient, "_vendor_orders_api", lambda self: api)
    client = sp.SPAPIClient({"refresh_token": "fake"}, sp.resolve_marketplace("IT"), "vendor")
    return client, api.get_purchase_orders


def po(number, party="TEST1", stamp="2026-08-19T22:15:00Z"):
    return {"purchaseOrderNumber": number, "orderDetails": {
        "purchaseOrderDate": stamp, "sellingParty": {"partyId": party},
    }}


def page(*orders, token=None):
    payload = {"orders": list(orders)}
    if token:
        payload["pagination"] = {"nextToken": token}
    return SimpleNamespace(payload=payload)


def test_weekly_utc_windows_restart_pagination_and_deduplicate_per_party(vendor):
    client, fetch = vendor
    fetch.side_effect = [
        page(po("1"), token="a"), page(po("1"), po("2")),
        page(po("3"), token="a"), page(po("3", "TEST2")),
        page(po("4")),
    ]
    rows = client.get_vendor_purchase_orders(date(2026, 8, 17), date(2026, 8, 31))
    assert [row["purchaseOrderNumber"] for row in rows] == ["1", "2", "3", "3", "4"]
    params = [call.kwargs for call in fetch.call_args_list]
    assert [q.get("nextToken") for q in params] == [None, "a", None, "a", None]
    for q in params:
        lower, upper = (datetime.fromisoformat(q[k]) for k in ("createdAfter", "createdBefore"))
        assert lower.utcoffset() == upper.utcoffset() == timedelta(0)
        assert timedelta(0) <= upper - lower <= timedelta(days=7)
    assert [q["createdAfter"][:10] for q in params[::2]] == ["2026-08-17", "2026-08-24", "2026-08-31"]
    assert [q["createdBefore"][:10] for q in params[::2]] == ["2026-08-23", "2026-08-30", "2026-08-31"]
    assert params[-1]["createdBefore"] == Clock.now(timezone.utc).isoformat()


def test_po_range_respects_calendar_months_and_does_not_return_partial_history(vendor):
    client, fetch = vendor
    with pytest.raises(sp.AmazonAPIError, match="range"):
        client.get_vendor_purchase_orders(date(2026, 2, 27), date(2026, 3, 2))
    fetch.assert_not_called()
    fetch.return_value = page()
    assert client.get_vendor_purchase_orders(date(2026, 2, 28), date(2026, 3, 2)) == []


def test_ambiguous_vendor_code_does_not_select_first_po(vendor):
    client, fetch = vendor
    fetch.side_effect = [page(), page(po("1")), page(), page(po("2"), po("3", "TEST2"))]
    assert client.resolve_vendor_code() == "TEST1"
    assert [q.kwargs["createdAfter"][:10] for q in fetch.call_args_list] == ["2026-08-25", "2026-08-18"]
    assert client.resolve_vendor_code() is None


def test_repeated_page_token_does_not_loop_or_return_partial_rows(vendor):
    client, fetch = vendor
    fetch.return_value = page(po("1"), token="loop")
    with pytest.raises(sp.AmazonAPIError, match="pagination"):
        client.get_vendor_purchase_orders(date(2026, 8, 19), date(2026, 8, 19))
    assert fetch.call_count == 2


def test_throttle_retries_only_the_affected_page(vendor, monkeypatch):
    client, fetch = vendor
    monkeypatch.setattr(sp, "time", SimpleNamespace(sleep=Mock()))
    throttle = sp.SellingApiRequestThrottledException([{"code": "QuotaExceeded", "message": "throttled"}])
    fetch.side_effect = [page(po("1"), token="next"), throttle, page(po("2"))]
    assert len(client.get_vendor_purchase_orders(date(2026, 8, 19), date(2026, 8, 19))) == 2
    assert [q.kwargs.get("nextToken") for q in fetch.call_args_list] == [None, "next", "next"]


def test_expired_budget_stops_the_worker_before_the_next_page(vendor, monkeypatch):
    client, fetch = vendor
    monkeypatch.setattr(sp, "time", SimpleNamespace(monotonic=Mock(side_effect=[1, 13])))
    fetch.return_value = page(po("1"), token="next")
    with pytest.raises(TimeoutError):
        client.get_vendor_purchase_orders(date(2026, 8, 19), date(2026, 8, 19), deadline=12)
    assert fetch.call_count == 1


@pytest.mark.asyncio
async def test_local_week_uses_eight_utc_dates_and_overlapping_grants_count_once(vendor, monkeypatch):
    from app.config import settings
    from app.core.amazon import credentials

    client, fetch = vendor
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", "")
    monkeypatch.setattr(credentials, "resolve_credentials", lambda *_: client.credentials)
    account = SimpleNamespace(id="one", sp_api_refresh_token_encrypted="fake", marketplace_country="IT",
                              marketplace_id=client.marketplace.marketplace_id)
    other = SimpleNamespace(**{**vars(account), "id": "two"})
    fetch.side_effect = [page(po("1")), page(), page(po("1")), page()]
    counts = await vendor_hours([account, other], object(), date(2026, 8, 20), date(2026, 8, 26))
    assert counts == [1] + [0] * 23
    assert fetch.call_count == 4
    assert await vendor_hours([account], object(), date(2025, 8, 20), date(2026, 8, 26)) is None
    fetch.side_effect = [SimpleNamespace(payload={})]
    assert await vendor_hours([account], object(), date(2026, 8, 20), date(2026, 8, 26)) is None
