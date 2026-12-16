"""Read-only SP reporting bridge for trusted, profile-scoped provider data.

The collector must supply complete current inventory (including all advertised
ASINs for each selected group), current state/spend and the two completed report
receipts. Never accept a browser's assertion of ownership or completeness.
Reference: https://advertising.amazon.com/API/docs/en-us/reporting/v3/metrics
"""
from copy import deepcopy
from datetime import UTC, date as Date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter

from app.core.amazon.advertising_client import DEFAULT_REPORT_CONFIGS, AdvertisingAPIClient

from .optimizer import HISTORY_DAYS, Amount, Day, Identifier, Money, Snapshot, attribution_days, history_period


def _id(value):
    # Reporting may use JSON integers. Never route a rounded float as an ID.
    return str(value) if type(value) is int else value


AdsId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,49}$"), BeforeValidator(_id)]
Asin = Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
Match = Literal["BROAD", "PHRASE", "EXACT"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Keyword(_Record):
    keyword_id: AdsId
    keyword: str
    match_type: Match
    bid: Money
    state: Literal["ENABLED"]


class Group(_Record):
    ad_group_id: AdsId
    state: Literal["ENABLED"]
    advertised_asins: list[Asin] = Field(min_length=1, max_length=1)
    keywords: list[Keyword] = Field(min_length=1)


class _Metrics(_Record):
    date: Date
    campaignId: AdsId
    adGroupId: AdsId
    clicks: int = Field(strict=True, ge=0)
    cost: Amount
    sales7d: Amount | None = None
    sales14d: Amount | None = None
    impressions: int | None = None
    purchases7d: int | None = None
    purchases14d: int | None = None
    unitsSoldClicks7d: int | None = None
    unitsSoldClicks14d: int | None = None

    def sales(self, days: int) -> Decimal:
        value = self.sales14d if days == 14 else self.sales7d
        if value is None:
            raise ValueError(f"Vendite Ads a {days} giorni mancanti.")
        return value


class TargetRow(_Metrics):
    keywordId: AdsId
    keyword: str
    matchType: Match


class ProductRow(_Metrics):
    advertisedAsin: Asin


class _Receipt(_Record):
    account_id: Identifier
    profile_id: AdsId
    report_id: Identifier
    created_at: AwareDatetime
    start_date: Date
    end_date: Date


class Targeting(_Receipt):
    report_type: Literal["spTargeting"]
    rows: list[TargetRow] = Field(min_length=1)


class Products(_Receipt):
    report_type: Literal["spAdvertisedProduct"]
    rows: list[ProductRow] = Field(min_length=1)


class Bundle(_Record):
    account_id: Identifier
    profile_id: AdsId
    marketplace_id: Identifier
    campaign_id: AdsId
    timezone: str = Field(min_length=1, max_length=100)
    account_type: Literal["seller", "vendor"]
    currency: Literal["EUR"]
    campaign_state: Literal["ENABLED", "PAUSED"]
    daily_spend: Amount
    state_at: AwareDatetime
    groups: list[Group] = Field(min_length=1)
    targeting: Targeting
    products: Products


def _period(now: datetime, tz: str, account_type: str) -> tuple[Date, Date]:
    if now.utcoffset() is None:
        raise ValueError("Orario di verifica senza fuso.")
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError("Fuso orario della campagna non valido.") from exc
    return history_period(now.astimezone(zone).date(), account_type)


def request_reports(
    client: AdvertisingAPIClient, *, profile_id: str, account_type: str, timezone: str, now: datetime
) -> dict[str, str]:
    """Request daily analytics only. No campaign, keyword or budget mutation."""
    profile = TypeAdapter(AdsId).validate_python(profile_id)
    period = _period(now, timezone, account_type)
    receipts = {}
    for key in ("sp_keyword_targeting", "sp_advertised_product"):
        config = deepcopy(DEFAULT_REPORT_CONFIGS[key])
        if "adGroupId" not in config.columns:
            config.columns.append("adGroupId")
        payload = {
            "reportTypeId": config.report_type_id, "adProduct": config.ad_product,
            "groupBy": config.group_by, "columns": config.columns, "filters": config.filters,
            "timeUnit": config.time_unit, "format": config.format,
        }
        receipts[config.report_type_id] = client.request_report(profile, payload, period)
    return receipts


def snapshots(bundle: Bundle) -> list[Snapshot]:
    """Join by campaign, group, keyword ID and date; reject any ambiguous match."""
    start, end = _period(bundle.state_at, bundle.timezone, bundle.account_type)
    dates = [start + timedelta(days=n) for n in range(HISTORY_DAYS)]
    attribution = attribution_days(bundle.account_type)
    if bundle.targeting.report_id == bundle.products.report_id:
        raise ValueError("Identificativo report duplicato.")
    for report in (bundle.targeting, bundle.products):
        if report.account_id != bundle.account_id or report.profile_id != bundle.profile_id:
            raise ValueError("Report di un altro account o profilo Ads.")
        if (report.start_date, report.end_date) != (start, end):
            raise ValueError("Periodo del report Ads non valido.")
        if report.created_at.astimezone(UTC) > bundle.state_at.astimezone(UTC):
            raise ValueError("Aggiorna lo stato dopo aver acquisito i report.")

    groups = {g.ad_group_id: g for g in bundle.groups}
    targets = {k.keyword_id: (g, k) for g in bundle.groups for k in g.keywords}
    if len(groups) != len(bundle.groups) or len(targets) != sum(len(g.keywords) for g in bundle.groups):
        raise ValueError("Gruppo o parola chiave duplicati.")

    # Reports are profile-wide. Scope before joining, and never distribute a
    # group's performance across ASINs, even if a single ASIN is enabled now.
    products = {}
    for product in bundle.products.rows:
        if product.campaignId != bundle.campaign_id or product.adGroupId not in groups:
            continue
        key = (product.adGroupId, product.date)
        if key in products or product.date not in dates:
            raise ValueError("Giorno prodotto duplicato o fuori periodo.")
        if product.advertisedAsin != groups[product.adGroupId].advertised_asins[0]:
            raise ValueError("ASIN pubblicizzato non univoco nello storico del gruppo.")
        products[key] = product

    rows = {}
    for row in bundle.targeting.rows:
        if row.campaignId != bundle.campaign_id or row.keywordId not in targets:
            continue
        group, keyword = targets[row.keywordId]
        if (row.adGroupId, row.keyword, row.matchType) != (
            group.ad_group_id, keyword.keyword, keyword.match_type
        ):
            raise ValueError("Parola chiave o gruppo non coerenti con il report.")
        key = (row.keywordId, row.date)
        if key in rows or row.date not in dates:
            raise ValueError("Giorno della parola chiave duplicato o fuori periodo.")
        rows[key] = row

    if len(products) != len(groups) * HISTORY_DAYS or len(rows) != len(targets) * HISTORY_DAYS:
        raise ValueError("Storico Ads incompleto per il gruppo o la parola chiave.")
    for (group_id, date), product in products.items():
        # A subset of active keywords may account for less than the entire
        # product, never more. Performance itself always comes from spTargeting.
        subset = [rows[k.keyword_id, date] for k in groups[group_id].keywords]
        if (sum(r.clicks for r in subset) > product.clicks
                or sum(r.cost for r in subset) > product.cost
                or sum(r.sales(attribution) for r in subset) > product.sales(attribution)):
            raise ValueError("Totali delle parole chiave superiori ai dati del prodotto.")

    report_at = min(r.created_at.astimezone(UTC) for r in (bundle.targeting, bundle.products))
    result = []
    for keyword_id, (group, keyword) in targets.items():
        identity = dict(
            campaign_id=bundle.campaign_id, ad_group_id=group.ad_group_id, keyword_id=keyword_id,
            keyword=keyword.keyword, match_type=keyword.match_type, asin=group.advertised_asins[0],
        )
        history = [
            Day(**identity, date=r.date, clicks=r.clicks, spend=r.cost,
                sales=r.sales(attribution), attribution_days=attribution)
            for r in (rows[keyword_id, d] for d in dates)
        ]
        result.append(Snapshot(
            **identity, account_id=bundle.account_id, profile_id=bundle.profile_id,
            account_type=bundle.account_type, timezone=bundle.timezone, currency=bundle.currency,
            bid=keyword.bid, campaign_state=bundle.campaign_state, daily_spend=bundle.daily_spend,
            state_at=bundle.state_at, report_at=report_at, history=history,
        ))
    return result
