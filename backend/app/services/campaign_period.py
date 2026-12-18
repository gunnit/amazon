"""Read the Italian Amazon Ads Campaign export without inventing daily metrics."""
import csv
import hashlib
import io
import re
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select, text

from app.config import settings
from app.models.advertising import AdvertisingCampaign as Campaign, AdvertisingMetrics as Daily
from app.models.campaign_period import CampaignPeriod
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE

SOURCE = "campaign_period"
HEADERS = [
    "Intervallo di date", "ID account inserzionista", "Nome account inserzionista", "Account di gestione",
    "Prodotto pubblicitario", "ID della campagna", "Nome della campagna", "ID campagna globale",
    "Valuta budget", "Impressioni", "Impressioni visualizzabili", "Clic", "CTR", "CTR visualizzabili (vCTR)",
    "Costo totale", "Acquisti", "Acquisti (nuovi clienti)", "Costo per acquisto",
    "Costo per acquisto (nuovi clienti)", "Vendite", "Vendite nel lungo periodo", "ROAS", "ROAS nel lungo periodo",
]
MONTHS = "gen feb mar apr mag giu lug ago set ott nov dic".split()
FORMATS = {"Sponsored Products": "sp", "Sponsored Brands": "sb", "Sponsored Display": "sd"}


def _identifier(value, pattern):
    # Excel-safe identifiers in the original CSV are literal ="..." fields.
    wrapped = re.fullmatch(r'="([^"]+)"', value)
    value = wrapped[1] if wrapped else value
    if not re.fullmatch(pattern, value):
        raise ValueError("Invalid campaign or advertiser identifier")
    return value


def _date(value):
    day, month, year = value.lower().split()
    if not re.fullmatch(r"[0-9]{1,2}", day) or not re.fullmatch(r"[0-9]{4}", year):
        raise ValueError("Invalid date")
    return date(int(year), MONTHS.index(month) + 1, int(day))


def _amount(value):
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,5})?", value):
        raise ValueError("Invalid amount")
    return format(Decimal(value), ".5f")


def _count(value):
    if not re.fullmatch(r"[0-9]{1,12}", value):
        raise ValueError("Invalid count")
    return int(value)


def parse_period(raw, today):
    if len(raw) > 16_000_000:
        raise ValueError("Maximum CSV size is 16 MB")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if sorted(reader.fieldnames or []) != sorted(HEADERS):
        raise ValueError("Use the original Italian Amazon Ads Campaign CSV with date ranges")
    rows, advertisers, currencies = {}, set(), set()
    for index, row in enumerate(reader, 2):
        if index > 10001 or None in row or None in row.values():
            raise ValueError(f"Line {index}: malformed or too many rows")
        try:
            lower, upper = row["Intervallo di date"].split(" - ")
            start, end = _date(lower), _date(upper)
            if not date(2000, 1, 1) <= start <= end < today:
                raise ValueError
            advertisers.add(_identifier(row["ID account inserzionista"], r"[a-zA-Z0-9._-]{1,128}"))
            currencies.add(row["Valuta budget"])
            cid = _identifier(row["ID della campagna"], r"[0-9]{1,50}")
            if cid in rows:
                raise ValueError
            rows[cid] = dict(campaign_id=cid, kind=FORMATS[row["Prodotto pubblicitario"]],
                             start=start.isoformat(), end=end.isoformat(),
                             spend=_amount(row["Costo totale"]), sales=_amount(row["Vendite"]),
                             clicks=_count(row["Clic"]), impressions=_count(row["Impressioni"]),
                             purchases=_count(row["Acquisti"]))
        except (ValueError, KeyError) as exc:
            raise ValueError(f"Line {index}: invalid or duplicate campaign, dates or metrics") from exc
    if len(advertisers) != 1 or len(currencies) != 1:
        raise ValueError("Expected a single advertiser and currency")
    return dict(source_sha256=hashlib.sha256(raw).hexdigest(),
                advertiser_hash=hashlib.sha256(advertisers.pop().encode()).hexdigest(),
                currency=currencies.pop(), campaigns=[rows[k] for k in sorted(rows)])


def _format(value):
    key = re.sub(r"[_ -]", "", value or "").lower()
    return next((code for label, code in FORMATS.items() if key in (code, label.replace(" ", "").lower())), None)


def _total(rows, key="spend"):
    return sum(Decimal(row[key]) for row in rows)


def _query(account):
    return select(CampaignPeriod).where(CampaignPeriod.account_id == account.id,
                                         CampaignPeriod.profile_id == account.advertising_profile_id)


async def import_period(db, account, raw, confirm=None):
    if settings.DEV_FIXTURE_AMAZON_DIR or not account.advertising_profile_id:
        raise ValueError("A connected Ads profile is required")
    data = parse_period(raw, datetime.now(timezone.utc).date())
    if data["currency"] != _CURRENCY_BY_MARKETPLACE.get(account.marketplace_country):
        raise ValueError("Currency mismatch")
    if confirm is not None and confirm != data["source_sha256"]:
        raise ValueError("The reviewed file has changed")
    rows = data["campaigns"]
    start = date.fromisoformat(min(row["start"] for row in rows))
    end = date.fromisoformat(max(row["end"] for row in rows))
    scope = f"ads-apply:{account.id}:{account.advertising_profile_id}"
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"), {"scope": scope})
    known = dict((await db.execute(select(Campaign.campaign_id, Campaign.campaign_type).where(
        Campaign.account_id == account.id,
        Campaign.campaign_id.in_([r["campaign_id"] for r in rows])))).all())
    if any(_format(known.get(r["campaign_id"])) != r["kind"] for r in rows):
        raise ValueError("Every campaign ID and ad format must match the selected account")
    review = dict(sha256=data["source_sha256"], source=SOURCE, rows=len(rows), days=0, empty_days=0,
                  start=start, end=end, spend=_total(rows), currency=data["currency"], applied=False, duplicate=False)
    for previous in (await db.scalars(_query(account))).all():
        if data["advertiser_hash"] != previous.advertiser_hash:
            raise ValueError("Advertiser differs from prior exports")
        if rows == previous.campaigns:
            return dict(review, duplicate=True)
        if start <= previous.period_end and end >= previous.period_start:
            raise ValueError("Dates overlap another campaign export")
    if await db.scalar(select(Daily.date).join(Campaign, Campaign.id == Daily.campaign_id).where(
            Campaign.account_id == account.id, Daily.date.between(start, end)).limit(1)):
        raise ValueError("Daily campaign rows already exist for this period")
    if confirm is not None:
        db.add(CampaignPeriod(account_id=account.id, profile_id=account.advertising_profile_id,
                              period_start=start, period_end=end, **data))
        await db.flush()
        review["applied"] = True
    return review


async def list_periods(db, account, first, last):
    """Show the whole batch even for partial selections. Never prorate a campaign."""
    if not account.advertising_profile_id:
        return []
    batches = (await db.scalars(_query(account).where(CampaignPeriod.period_start <= last,
        CampaignPeriod.period_end >= first).order_by(CampaignPeriod.period_start))).all()
    if not batches:
        return []
    days = (await db.scalars(select(Daily.date).join(Campaign, Campaign.id == Daily.campaign_id).where(
        Campaign.account_id == account.id, Daily.date.between(batches[0].period_start, batches[-1].period_end)
    ).distinct())).all()
    results = []
    for batch in batches:
        start, end = batch.period_start, batch.period_end
        overlap = any(start <= day <= end for day in days)
        results.append(dict(start=start, end=end, currency=batch.currency, spend=_total(batch.campaigns),
                            daily_overlap=overlap, in_range=first <= start and end <= last,
                            campaigns=batch.campaigns))
    return results
