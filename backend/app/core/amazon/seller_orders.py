"""Map Orders v2026-01-01 search results to the existing Seller import."""
from app.core.exceptions import AmazonAPIError


ORDERS_PATH = "/orders/2026-01-01/orders"
_STATUSES = {
    "PENDING_AVAILABILITY": "PendingAvailability",
    "PENDING": "Pending",
    "UNSHIPPED": "Unshipped",
    "PARTIALLY_SHIPPED": "PartiallyShipped",
    "SHIPPED": "Shipped",
    "CANCELLED": "Canceled",
    "UNFULFILLABLE": "Unfulfillable",
    "INVOICE_UNCONFIRMED": "InvoiceUnconfirmed",
}
_CHANNELS = {"AMAZON": "AFN", "MERCHANT": "MFN"}


def _order_item(item: dict) -> dict:
    product = item.get("product")
    if not isinstance(product, dict) or item.get("quantityOrdered") is None:
        raise AmazonAPIError("Incomplete Seller order item", error_code="INVALID_ORDER")

    # ITEM subtotal is the whole line. The displayed unit price, item
    # proceeds total and shipping taxes have different financial meanings.
    item_price = item_tax = None
    for part in (item.get("proceeds") or {}).get("breakdowns") or []:
        if part["type"] == "ITEM":
            item_price = part.get("subtotal")
        elif part["type"] == "TAX":
            for tax in part.get("detailedBreakdowns") or []:
                if tax.get("subtype") == "ITEM":
                    item_tax = tax.get("value")

    return {
        "ASIN": product.get("asin"),
        "SellerSKU": product.get("sellerSku"),
        "Title": product.get("title"),
        "QuantityOrdered": item["quantityOrdered"],
        "ItemPrice": item_price,
        "ItemTax": item_tax,
    }


def normalize_order(order: dict, marketplace: str, *, status_only: bool) -> dict:
    if (order.get("salesChannel") or {}).get("marketplaceId") != marketplace:
        raise AmazonAPIError("Unexpected Seller order marketplace", error_code="ORDER_SCOPE_MISMATCH")
    fulfillment = order.get("fulfillment") or {}
    status = fulfillment.get("fulfillmentStatus")
    if not order.get("orderId") or not status:
        raise AmazonAPIError("Missing Seller order identity or status", error_code="INVALID_ORDER")
    mapped = {
        "AmazonOrderId": order["orderId"],
        "MarketplaceId": marketplace,
        "OrderStatus": _STATUSES.get(status, status),
    }
    if status_only:
        return mapped
    if not order.get("createdTime") or not isinstance(order.get("orderItems"), list):
        raise AmazonAPIError("Incomplete Seller order", error_code="INVALID_ORDER")
    mapped.update({
        "PurchaseDate": order["createdTime"],
        "FulfillmentChannel": _CHANNELS.get(fulfillment.get("fulfilledBy")),
        "OrderTotal": (order.get("proceeds") or {}).get("grandTotal"),
        "OrderItems": [_order_item(item) for item in order["orderItems"]],
    })
    return mapped
