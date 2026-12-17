"""Calculate ratios on the intersection, without reallocating monthly sales to individual days."""
from sqlalchemy import func, select

from app.models.sales_data import SalesData


async def attach_comparable(service, response, account_ids, start, end, asin, ads_days):
    # Provisional Seller order-item estimates never certify product sales coverage.
    valid = select(SalesData.date).where(
        SalesData.account_id.in_(account_ids), SalesData.date.between(start, end),
        service._retail_proof(account_ids, start, end, asin is not None, response["currency"]),
    )
    valid = valid.group_by(SalesData.date).having(func.count(func.distinct(SalesData.account_id)) == len(set(account_ids)))
    common = set((await service.db.scalars(valid)).all()) & ads_days
    if not common:
        return
    series = await service._fetch_ads_vs_organic_series(account_ids, start, end, "day", asin, response["currency"])
    aligned = [row for row in series if row["date"] in common and row.get("ad_sales", 0) is not None]
    if not aligned:
        return
    _, totals = service._covered_sales(aligned, "full", "full")
    summary = {k: {"value": value, "previous_value": None, "change_percent": None,
                   "trend": "stable", "is_available": value is not None}
               for k, value in totals.items()}
    first, last = aligned[0]["date"], aligned[-1]["date"]
    summary.update(period_start=first, period_end=last)
    response.update(comparable_summary=summary, comparable_days=len(aligned),
                    comparable_from=first, comparable_to=last)
