"""Synthetic Amazon envelopes, including the SDK's sibling pagination field."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.core.amazon import sp_api_client as sp
from app.core.exceptions import AmazonAPIError


@pytest.fixture
def client():
    return sp.SPAPIClient({"refresh_token": "fixture"}, SimpleNamespace(name="IT", marketplace_id="IT-ID"))


@pytest.mark.parametrize("kind,report_type", [
    ("seller", "GET_SALES_AND_TRAFFIC_REPORT"),
    ("vendor", "GET_VENDOR_SALES_REPORT"),
])
def test_connection_check_reads_one_relevant_report_without_orders_permissions(client, kind, report_type):
    client.account_type = kind
    reports = Mock()
    reports.get_reports.return_value = SimpleNamespace(payload={"reports": []})
    client._reports_api = lambda: reports
    client._orders_api = client._vendor_orders_api = Mock(side_effect=AssertionError)
    assert client.smoke_test()["status"] == "ok"
    reports.get_reports.assert_called_once_with(reportTypes=[report_type], marketplaceIds=["IT-ID"], pageSize=1)
    reports.get_reports.return_value = SimpleNamespace(payload={})
    with pytest.raises(AmazonAPIError):
        client.smoke_test()


def _order():
    def eur(amount):
        return {"amount": amount, "currencyCode": "EUR"}

    return {
        "orderId": "123-456", "createdTime": "2026-09-30T23:30:00Z",
        "salesChannel": {"marketplaceId": "IT-ID", "channelName": "AMAZON"},
        "fulfillment": {"fulfillmentStatus": "PARTIALLY_SHIPPED", "fulfilledBy": "AMAZON"},
        "proceeds": {"grandTotal": eur("32.00")},
        "orderItems": [{
            "orderItemId": "item", "quantityOrdered": 2,
            "product": {"asin": "B0TEST0001", "sellerSku": "SKU-1", "title": "Widget", "unitPrice": eur("11.00")},
            "proceeds": {"breakdowns": [
                {"type": "ITEM", "subtotal": eur("22.00")},
                {"type": "SHIPPING", "subtotal": eur("5.00")},
                {"type": "TAX", "subtotal": eur("5.00"), "detailedBreakdowns": [
                    {"value": eur("0.00")},
                    {"subtype": "SHIPPING", "value": eur("1.00")}, {"subtype": "ITEM", "value": eur("4.00")},
                ]},
            ]},
        }],
    }


def test_search_orders_gets_inline_proceeds_retries_only_current_page(client, monkeypatch):
    api = Mock()
    client._orders_api = lambda: api
    delay = Mock()
    monkeypatch.setattr(sp, "time", SimpleNamespace(sleep=delay))
    throttled = sp.SellingApiRequestThrottledException([{"code": "QuotaExceeded", "message": "quota"}])
    api._request.side_effect = [
        SimpleNamespace(payload={"orders": [_order()]}, pagination={"nextToken": "p2"}),
        throttled,
        SimpleNamespace(payload={"orders": []}, pagination=None),
    ]
    start = datetime(2026, 10, 1, tzinfo=timezone(timedelta(hours=2)))
    result, = client.fetch_orders(start, start + timedelta(days=1))
    params = {"createdAfter": "2026-09-30T22:00:00Z", "createdBefore": "2026-10-01T22:00:00Z",
              "marketplaceIds": "IT-ID", "includedData": "FULFILLMENT,PROCEEDS"}
    first = call("/orders/2026-01-01/orders", params=params, add_marketplace=False)
    second = call("/orders/2026-01-01/orders", params=dict(params, paginationToken="p2"), add_marketplace=False)
    assert api._request.call_args_list == [first, second, second]
    delay.assert_called_once_with(180)
    assert result["OrderStatus"] == "PartiallyShipped"
    assert result["FulfillmentChannel"] == "AFN"
    assert result["OrderTotal"]["amount"] == "32.00"
    item, = result["OrderItems"]
    assert (item["SellerSKU"], item["ASIN"], item["QuantityOrdered"]) == ("SKU-1", "B0TEST0001", 2)
    assert item["ItemPrice"]["amount"] == "22.00" and item["ItemTax"]["amount"] == "4.00"


@pytest.mark.parametrize("has_zero_tax", [False, True])
def test_orders_keep_subsecond_precision_and_distinguish_omitted_tax_from_zero(has_zero_tax):
    from app.core.amazon.seller_orders import normalize_order

    order = _order()
    order["createdTime"] = "2026-12-08T23:59:59.978Z"
    parts = order["orderItems"][0]["proceeds"]["breakdowns"]
    if has_zero_tax:
        parts[-1]["detailedBreakdowns"][-1]["value"]["amount"] = "0.00"
    else:
        parts.pop()
    result = normalize_order(order, "IT-ID", status_only=False)
    assert result["PurchaseDate"] == order["createdTime"]
    assert result["OrderItems"][0]["ItemTax"] == (
        {"amount": "0.00", "currencyCode": "EUR"} if has_zero_tax else None
    )


def test_canceled_order_accepts_zero_quantity_and_no_proceeds():
    from app.core.amazon.seller_orders import normalize_order

    order = _order()
    order["fulfillment"]["fulfillmentStatus"] = "CANCELLED"
    order.pop("proceeds")
    item, = order["orderItems"]
    item["quantityOrdered"] = 0
    item.pop("proceeds")
    result = normalize_order(order, "IT-ID", status_only=False)
    assert result["OrderStatus"] == "Canceled" and result["OrderTotal"] is None
    line, = result["OrderItems"]
    assert line["QuantityOrdered"] == 0 and line["ItemPrice"] is line["ItemTax"] is None


@pytest.mark.parametrize("bad_page", [
    {}, {"orders": [dict(_order(), orderItems=None)]},
    {"orders": [dict(_order(), salesChannel={"marketplaceId": "OTHER"})]},
])
def test_order_import_does_not_certify_incomplete_or_wrong_market_pages(client, bad_page):
    api = Mock()
    api._request.return_value = SimpleNamespace(payload=bad_page)
    client._orders_api = lambda: api
    with pytest.raises(AmazonAPIError):
        client.fetch_orders(datetime(2026, 1, 1), datetime(2026, 1, 2))


def test_kiosk_reuses_original_query_with_each_token_and_reads_all_documents(client, monkeypatch):
    monkeypatch.setattr(sp, "time", SimpleNamespace(sleep=Mock()))
    api = Mock()
    client._data_kiosk_api = lambda: api
    api.create_query.side_effect = [SimpleNamespace(payload={"queryId": key}) for key in ("a", "b")]
    api.get_query.side_effect = [
        SimpleNamespace(payload={"processingStatus": "DONE", "dataDocumentId": "d1"}, pagination={"nextToken": "p2"}),
        SimpleNamespace(payload={"processingStatus": "DONE", "dataDocumentId": "d2"}, pagination=None),
    ]
    api.get_document.side_effect = [
        SimpleNamespace(payload={"document": b'{"childAsin":"ONE"}\n'}),
        SimpleNamespace(payload={"document": b'{"childAsin":"TWO"}\n'}),
    ]
    rows = client.run_data_kiosk_query("example")
    assert [r["childAsin"] for r in rows] == ["ONE", "TWO"]
    assert api.create_query.call_args_list == [
        call(query="example", pagination_token=None), call(query="example", pagination_token="p2")
    ]


def test_kiosk_does_not_publish_partial_or_repeated_rows(client):
    client._data_kiosk_page = Mock(return_value={"dataDocumentId": "d", "pagination": {"nextToken": "same"}})
    client._data_kiosk_document_text = Mock(return_value='{"ok":1}\n')
    with pytest.raises(AmazonAPIError, match="pagination"):
        client.run_data_kiosk_query("example")
    client._data_kiosk_document_text.return_value = '{"ok":1}\ninvalid'
    with pytest.raises(AmazonAPIError, match="JSONL"):
        client.run_data_kiosk_query("example")


@pytest.mark.parametrize("content", [b"", b" \n ", b"\xff", b"[]"])
def test_kiosk_empty_results_are_distinct_from_failed_downloads(client, monkeypatch, content):
    monkeypatch.setattr(sp, "time", SimpleNamespace(sleep=Mock()))
    api = Mock()
    client._data_kiosk_api = lambda: api
    api.create_query.return_value = SimpleNamespace(payload={"queryId": "q"})
    api.get_query.return_value = SimpleNamespace(payload={"processingStatus": "DONE"})
    assert client.run_data_kiosk_query("example") == []
    api.get_query.return_value.payload["dataDocumentId"] = "d"
    api.get_document.return_value = SimpleNamespace(payload={"document": content})
    with pytest.raises(AmazonAPIError, match="Data Kiosk"):
        client.run_data_kiosk_query("example")
    api.get_query.return_value.payload["errorDocumentId"] = "e"
    with pytest.raises(AmazonAPIError, match="query errors"):
        client.run_data_kiosk_query("example")


def test_baskets_group_by_asin_and_period_and_preserve_zero():
    def row(start, end, asin, rank, share):
        return dict(asin="own", startDate=start, endDate=end, purchasedWithAsin=asin,
                    purchasedWithRank=rank, combinationPct=share)

    response = sp.SPAPIClient._parse_brand_analytics_market_basket({"dataByAsin": [
        row("2026-02-01", "2026-02-07", "b", 2, 0),
        row("2026-02-08", "2026-02-14", "c", 1, .1),
        row("2026-02-01", "2026-02-07", "a", 1, .15),
    ]})
    assert response["basket_count"] == 2
    first, second = response["baskets"]
    assert first["end_date"] == "2026-02-07" and second["start_date"] == "2026-02-08"
    assert first["purchased_with"] == [
        {"rank": 1, "asin": "A", "combination_percent": .15},
        {"rank": 2, "asin": "B", "combination_percent": 0},
    ]
