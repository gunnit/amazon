"""Validated admin exports. Evidence never changes the shared analytics tables."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .daypart import Hour, hourly
from .optimizer import Policy, Snapshot, blocker
from .reports import Bundle, snapshots


class StreamExport(BaseModel):
    """Deduplicated campaign-level deltas aggregated upstream into closed UTC hours."""
    model_config = ConfigDict(extra="forbid")
    source: Literal["amazon-marketing-stream"]
    account_id: str
    profile_id: str
    marketplace_id: str
    campaign_id: str
    currency: Literal["EUR"]
    timezone: str
    rows: list[Hour] = Field(min_length=168, max_length=168)


class Export(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bundle: Bundle
    stream: StreamExport | None = None


class Evidence(BaseModel):
    targets: list[Snapshot] = Field(min_length=1, max_length=500)
    hours: list[Hour]
    report_ids: list[str]

    def inventory(self):
        return {
            t.keyword_id: t.model_dump(exclude={"history", "daily_spend", "report_at", "state_at"})
            for t in self.targets
        }


def validate_export(data: Export, now: datetime) -> Evidence:
    b = data.bundle
    targets = snapshots(b)
    if not targets or len({t.keyword_id for t in targets}) != len(targets):
        raise ValueError("ID delle parole chiave mancanti o duplicati.")
    # Validate scope and data quality independently of the operator's current ceilings.
    bounds = Policy(metric="roas", goal=1, max_bid=100, max_daily_spend=100000)
    for target in targets:
        problem = blocker(target, bounds, now, allow_paused=True)
        if problem:
            raise ValueError(problem)
    rows = []
    if data.stream:
        for field in ("account_id", "profile_id", "marketplace_id", "campaign_id", "currency", "timezone"):
            if getattr(b, field) != getattr(data.stream, field):
                raise ValueError("Dati orari di un altro account, profilo o campagna.")
        rows = data.stream.rows
        hourly(rows, b.timezone, now, "ads")
    return Evidence(targets=targets, hours=rows, report_ids=[b.targeting.report_id, b.products.report_id])


EXAMPLES = {"900001": "Borracce termiche · Italia", "900002": "Accessori viaggio · In pausa"}


def example(account_id: str, campaign_id: str, now: datetime) -> Evidence:
    """Deterministic rolling example routed through the same validated SP adapter."""
    zone = ZoneInfo("Europe/Rome")
    end = now.astimezone(zone).date() - timedelta(days=8)
    header = dict(account_id=account_id, profile_id="999001", created_at=now,
                  start_date=end - timedelta(days=13), end_date=end)
    groups, targeting, products = [], [], []
    for i, (term, match, bid, clicks, cost, sales) in enumerate((
        ("borraccia termica", "EXACT", "0.80", 8, "4.20", "25.20"),
        ("borraccia acciaio", "PHRASE", "0.70", 5, "2.50", "5.00"),
        ("borraccia sport", "BROAD", "0.55", 1, "0.40", "1.20"),
    ), start=1):
        group, keyword, asin = str(5000 + i), str(8000 + i), f"B0EXAMPLE{i}"
        groups.append(dict(ad_group_id=group, advertised_asins=[asin], state="ENABLED", keywords=[
            dict(keyword_id=keyword, keyword=term, match_type=match, bid=bid, state="ENABLED")
        ]))
        for d in range(14):
            row = dict(date=end - timedelta(days=d), campaignId=campaign_id, adGroupId=group,
                       clicks=clicks, cost=cost, sales7d=sales, sales14d=sales)
            targeting.append(dict(**row, keywordId=keyword, keyword=term, matchType=match))
            products.append(dict(**row, advertisedAsin=asin))
    bundle = Bundle(
        account_id=account_id, profile_id="999001", campaign_id=campaign_id,
        marketplace_id="APJ6JRA9NG5V4", timezone="Europe/Rome", account_type="seller",
        currency="EUR", campaign_state="ENABLED" if campaign_id == "900001" else "PAUSED",
        daily_spend="12.40", state_at=now, groups=groups,
        targeting=dict(**header, report_id="example-keywords", report_type="spTargeting", rows=targeting),
        products=dict(**header, report_id="example-products", report_type="spAdvertisedProduct", rows=products),
    )
    evidence = validate_export(Export(bundle=bundle), now)
    boundary = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for n in range(1, 169):
        start = boundary - timedelta(hours=n)
        hour = start.astimezone(zone).hour
        clicks = 1 if hour < 7 else (6 if 18 <= hour < 22 else 3) + n % 5
        evidence.hours.append(Hour(
            start=start, source="fixture", complete=True, clicks=clicks,
            spend=Decimal("0.42") * clicks,
            sales=Decimal("0") if hour < 7 else Decimal("19.90") * (clicks // 5),
        ))
    return evidence
