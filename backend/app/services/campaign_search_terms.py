"""On-demand Amazon Ads search terms. Independent of scheduled campaign totals."""
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic

import httpx
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.core.amazon.credentials import resolve_advertising_credentials
from app.core.amazon.reporting_v1 import PRODUCTS, ReportingV1, _check, _predicate
from app.core.exceptions import AmazonAPIError
from app.models.advertising import AdvertisingCampaign
from app.models.amazon_account import AmazonAccount
from app.schemas.analytics import CampaignSearchReport, CampaignSearchTerm


class TermReport(ReportingV1):
    # Only this adapter can request these reports. They are neither scheduled
    # nor merged into keywords, products, campaign totals or coverage receipts.
    reports = frozenset({"sp_search_terms", "sb_search_terms"})

    def __init__(self, client, account_type, campaign_id):
        super().__init__(client, account_type)
        self.campaign_id = campaign_id

    def query(self, kind):
        _check(kind in self.reports)
        return {
            "fields": [
                "date.value", "advertiserAccount.id", "campaign.country", "adProduct.value",
                "campaign.id", "budgetCurrency.value", "searchTerm.value", "metric.clicks",
                "metric.totalCost", "metric.sales", "metric.purchases",
            ],
            "filter": {"and": {"filters": [
                _predicate("adProduct.value", PRODUCTS[kind[:2]]),
                _predicate("campaign.country", self.country),
                _predicate("campaign.id", self.campaign_id),
            ]}},
        }

    def normalize(self, profile, kind, row):
        self._validate_scope(profile, kind, row)
        _check(str(row["campaign.id"]) == self.campaign_id)
        term = row.get("searchTerm.value")
        # Amazon suppresses some queries. Never label unreported traffic as a term.
        if term is None or not str(term).strip():
            return None
        _check(isinstance(term, str))
        result = {"date": row["date.value"], "term": term.strip()}
        for field, key in (("clicks", "clicks"), ("totalCost", "spend"),
                           ("sales", "sales"), ("purchases", "orders")):
            try:
                value = Decimal(str(row.get("metric." + field)))
            except InvalidOperation as exc:
                raise AmazonAPIError("Invalid search metrics", error_code="INCOMPLETE_ADS_REPORT") from exc
            _check(value.is_finite())
            if key in {"clicks", "orders"}:
                _check(value == value.to_integral_value() and value >= 0)
                value = int(value)
            result[key] = value
        return result


def _summarize(rows, currency):
    terms = {}
    for row in rows:
        item = terms.setdefault(row["term"], CampaignSearchTerm(
            term=row["term"], clicks=0, spend=Decimal(0), sales=Decimal(0), orders=0,
        ))
        item.clicks += row["clicks"]
        item.spend += row["spend"]
        item.sales += row["sales"]
        item.orders += row["orders"]
    ranked = sorted(terms.values(), key=lambda item: (-item.clicks, -item.spend, item.term))
    return CampaignSearchReport(status="ready", items=ranked[:100], total=len(ranked), currency=currency)


# Short-lived receipt IDs only. Never persist raw rows, signed URLs or credentials.
# A restart expires a pending request. Polling must never create a replacement.
_pending = {}
_running = set()
_lock = Lock()


def _request(account, organization, campaign_id, kind, start, end, submit):
    scope = (organization.id, account.id, account.advertising_profile_id, campaign_id, kind, start, end)
    with _lock:
        now = monotonic()
        for key, (_, expires) in list(_pending.items()):
            if expires <= now:
                del _pending[key]
        if scope in _running:
            return CampaignSearchReport(status="pending")
        receipt = _pending.get(scope)
        if not receipt and not submit:
            return CampaignSearchReport(status="expired")
        if not receipt and len(_pending) + len(_running) >= 128:
            return CampaignSearchReport(status="busy")
        _running.add(scope)
    try:
        credentials = resolve_advertising_credentials(account, organization)
        profile = credentials.pop("profile_id")
        client = AdvertisingAPIClient(**credentials, marketplace_country=account.marketplace_country, timeout=10)
        try:
            api = TermReport(client, account.account_type, campaign_id)
            if not receipt:
                identifier = api.submit(profile, kind, start, end)
                with _lock:
                    _pending[scope] = (identifier, monotonic() + 1800)
                return CampaignSearchReport(status="pending")
            rows = api.download_if_ready(profile, receipt[0])
            if rows is None:
                return CampaignSearchReport(status="pending")
            with _lock:
                _pending.pop(scope, None)
            return _summarize(rows, api.currency)
        finally:
            client.close()
    except (AmazonAPIError, httpx.HTTPError) as exc:
        code = getattr(exc, "error_code", "")
        if code in {"REPORT_EXPIRED", "REPORT_FAILED", "ADS_PROFILE_CHANGED", "INCOMPLETE_ADS_REPORT"}:
            with _lock:
                _pending.pop(scope, None)
        return CampaignSearchReport(status="busy" if code == "THROTTLED" else "unavailable")
    finally:
        with _lock:
            _running.discard(scope)


async def campaign_search_terms(db, organization, account_id, campaign_id, start, end, submit):
    # Recheck ownership and campaign format on every poll before any Amazon call.
    row = (await db.execute(select(AmazonAccount, AdvertisingCampaign.campaign_type)
        .join(AdvertisingCampaign, AdvertisingCampaign.account_id == AmazonAccount.id)
        .where(AmazonAccount.id == account_id, AmazonAccount.organization_id == organization.id,
               AmazonAccount.is_active.is_(True), AdvertisingCampaign.campaign_id == campaign_id)
    )).one_or_none()
    if row is None:
        return None
    account, campaign_type = row
    key = "".join(c for c in (campaign_type or "").lower() if c.isalnum())
    product = {"sponsoredproducts": "sp", "sp": "sp", "sponsoredbrands": "sb", "sb": "sb"}.get(key)
    if not product or not account.advertising_profile_id or not account.advertising_refresh_token_encrypted:
        return CampaignSearchReport(status="unavailable")
    return await run_in_threadpool(
        _request, account, organization, campaign_id, product + "_search_terms", start, end, submit,
    )
