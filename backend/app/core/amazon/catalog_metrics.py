"""Marketplace-scoped fields from Catalog Items v2022-04-01."""
from decimal import Decimal, InvalidOperation


def marketplace_block(item, field, marketplace_id):
    entries = item.get(field) or []
    return next((entry for entry in entries if isinstance(entry, dict)
                 and entry.get("marketplaceId") == marketplace_id), {})


def catalog_fields(item, marketplace_id):
    summary = marketplace_block(item, "summaries", marketplace_id)
    ranks = marketplace_block(item, "salesRanks", marketplace_id)
    group = summary.get("websiteDisplayGroup")
    # A classification rank is local to one browse node. The catalogue's BSR
    # is the broader display-group rank; substituting the smaller number would
    # make that ASIN look better ranked than products measured at department level.
    groups = [row for row in ranks.get("displayGroupRanks", []) if isinstance(row, dict)]
    # An item can be merchandised outside the department Amazon ranks it in.
    # Only use the summary group to disambiguate multiple published ranks.
    if len(groups) > 1:
        groups = [row for row in groups if group and row.get("websiteDisplayGroup") == group]
    rank = groups[0] if len(groups) == 1 else {}
    value = rank.get("rank")
    if type(value) is not int or value < 1:
        value = None
    rank_category = (rank.get("title") or rank.get("websiteDisplayGroup")) if value else None
    hierarchy = marketplace_block(item, "classifications", marketplace_id).get("classifications") or []
    classification = (summary.get("browseClassification") or {}).get("displayName")
    if not classification and hierarchy and isinstance(hierarchy[0], dict):
        classification = hierarchy[0].get("displayName")
    return {"title": summary.get("itemName"), "brand": summary.get("brand"),
            "category": classification, "bsr": value, "bsr_category": rank_category}


def catalog_reference_price(item, marketplace_id):
    """Return a single explicit list price from the requested marketplace."""
    entries = (item.get("attributes") or {}).get("list_price") or []
    prices = set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("marketplace_id") != marketplace_id:
            continue
        raw = entry.get("value_with_tax")
        if raw is None:
            raw = entry.get("value")
        try:
            price = Decimal(str(raw).replace(",", "."))
        except InvalidOperation:
            continue
        if price.is_finite() and price > 0:
            prices.add(price)
    return prices.pop() if len(prices) == 1 else None
