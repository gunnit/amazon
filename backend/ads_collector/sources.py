"""Fetch one complete, scoped observation using authenticated first-party reads."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_CEILING
from zoneinfo import ZoneInfo

from app.core.amazon.advertising_client import ADS_API_ENDPOINTS, AdvertisingAPIClient
from app.services.ads_automation.intake import Export, validate_export
from app.services.ads_automation.live_authority import Attestation, MAX_AGE, require
from app.services.ads_automation.provider import MEDIA, Provider
from app.services.ads_automation.reports import Bundle
from . import hourly, mapping, reports
from .config import Config, check_environment


def clock():
    return datetime.now(UTC)


class ReadClient(AdvertisingAPIClient):
    """Allow report creation and reads only. Keep the shared OAuth implementation."""

    def __init__(self, config: Config):
        self.grant = config.grant
        super().__init__(config.grant.client_id, config.ads_client_secret.get_secret_value(),
                         config.ads_refresh_token.get_secret_value(), config.country,
                         base_url=ADS_API_ENDPOINTS["EU"], timeout=15)

    def list_profiles(self):
        """Resolve v1 currency without widening the collector's profile grant."""
        return [self._request("GET", f"/v2/profiles/{self.grant.profile_id}").json()]

    def _request(self, method, path, **kwargs):
        g = self.grant
        profile = f"/v2/profiles/{g.profile_id}"
        allowed = (
            method == "GET" and path in {
                profile, f"/sp/campaigns/{g.campaign_id}/budgetRules", "/streams/subscriptions",
            }
            or method == "POST" and path in {
                "/adsApi/v1/query/advertiserAccounts", "/adsApi/v1/create/reports", "/adsApi/v1/retrieve/reports",
                "/sp/rules/optimization/search", "/sp/campaigns/budget/usage",
                *(f"/sp/{entity}/list" for entity in MEDIA),
            }
        )
        require(allowed and not kwargs.get("absolute_url") and kwargs.get("authenticated", True)
                and kwargs.get("profile_id") == (None if path == profile else g.profile_id)
                and self.base_url == ADS_API_ENDPOINTS["EU"] and not self._client.follow_redirects)
        if path == "/adsApi/v1/create/reports":
            # Reporting v1 places the advertiser scope in the request body.
            reporter, body = self.reporting_v1, kwargs.get("json_body")
            require(reporter and reporter.profile == g.profile_id and reporter.advertiser
                    and isinstance(body, dict)
                    and body.get("accessRequestedAccounts") == [{"advertiserAccountId": reporter.advertiser}])
        return super()._request(method, path, **kwargs)


class Inventory(Provider):
    def __init__(self, client, config: Config):
        self.config = config
        g = config.grant
        super().__init__(client, g.profile_id, g.marketplace_id, config.country,
                         config.account_type, g.timezone)

    def _request(self, method, path, **kwargs):
        payload = super()._request(method, path, **kwargs)
        if path.startswith("/v2/profiles/"):
            require(payload["accountInfo"]["id"] == self.config.advertiser_id)
        return payload

    def subscriptions(self, now):
        cfg = self.config.hourly
        result = self._request("GET", "/streams/subscriptions",
                               media="application/vnd.amazonmarketingstreamsubscriptions.v1+json")
        require(isinstance(result.get("subscriptions"), list) and not result.get("nextToken"))
        ids = set()
        for dataset, name in (("sp-traffic", cfg.traffic_stream), ("sp-conversion", cfg.conversion_stream)):
            arn = f"arn:aws:firehose:eu-west-1:{cfg.owner}:deliverystream/{name}"
            matches = [
                s for s in result["subscriptions"] if s["status"] == "ACTIVE"
                and s.get("destination", {}).get("firehoseDestination", {}).get("deliveryStreamArn") == arn
            ]
            require(len(matches) == 1 and matches[0]["dataSetId"] == dataset)
            item = matches[0]
            created = datetime.fromisoformat(item["createdDate"])
            updated = datetime.fromisoformat(item["updatedDate"])
            require(created <= updated <= now - timedelta(hours=168)
                    and item["subscriptionId"] and item["subscriptionId"] not in ids)
            ids.add(item["subscriptionId"])
        return max(datetime.fromisoformat(m["updatedDate"]) for m in result["subscriptions"]
                   if m["subscriptionId"] in ids)

    def inventory(self):
        campaign = self.config.grant.campaign_id
        if self.config.seller:
            ads = self._list("productAds", campaign)
            skus = {ad["sku"] for ad in ads}
            self._asins = mapping.lookup(self.config.seller, self._scope[1], skus)
            require(self._asins.keys() == skus)
        # Read the full inventory again after resolving the seller. Any added
        # SKU, ambiguous product, missing bid or changed profile fails closed.
        current = self.read(campaign)
        return current, dict(self._asins), self.usage(campaign)


def _daily_reports(client, cfg):
    g = cfg.grant
    args = (client, g.profile_id, str(g.account_id))
    try:
        history = reports.fetch_reports(*args, cfg.account_type, g.timezone, clock(), cfg.state_dir)
    except reports.Pending:
        history = None
    cost, created = reports.fetch_spend(*args, g.campaign_id, g.timezone, clock(), cfg.state_dir,
                                        account_type=cfg.account_type)
    if not history:
        raise reports.Pending()
    return history, cost, created


def collect(config: Config) -> Attestation:
    check_environment()
    g = config.grant
    now = clock()
    require(g.expires > now)
    zone = ZoneInfo(g.timezone)
    client = ReadClient(config)
    try:
        provider = Inventory(client, config)
        provider._verify_profile()
        (targeting, products), cost, created = _daily_reports(client, config)
        stream = None
        if config.hourly:
            since = provider.subscriptions(now)
            stream = hourly.fetch_hours(config.hourly, g.profile_id, str(g.account_id), g.campaign_id,
                                        g.marketplace_id, g.timezone, config.account_type, now)
            require(stream and since <= min(row.start for row in stream.rows))
        started = clock()
        current, asins, usage = provider.inventory()
    finally:
        client.close()
    end = clock()
    stamp = min(started, usage.at)
    require(now <= started <= end < g.expires and usage.at <= end
            and end - stamp <= MAX_AGE and all(t <= end for t in current.updated.values())
            and created <= stamp and created.replace(minute=0, second=0, microsecond=0)
            == end.replace(minute=0, second=0, microsecond=0)
            and stamp.astimezone(zone).date() == end.astimezone(zone).date()
            and usage.daily_budget == current.daily_budget)
    # Amazon defines usage as today's spend divided by the available budget.
    # Require both sources and keep the higher observation. Never backfill zeros.
    observed = (usage.daily_budget * usage.percent / 100).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)

    def scoped(receipt):
        require(not receipt.report_id.startswith("example-"))
        rows = [r for r in receipt.rows if r.campaignId == g.campaign_id]
        require(rows)
        return receipt.model_copy(update={"rows": rows})

    bundle = Bundle(
        account_id=str(g.account_id), profile_id=g.profile_id, campaign_id=g.campaign_id,
        account_type=config.account_type, marketplace_id=g.marketplace_id, timezone=g.timezone,
        currency="EUR", campaign_state=current.state, groups=current.groups,
        daily_spend=max(cost, observed), state_at=stamp, targeting=scoped(targeting), products=scoped(products),
    )
    export = Export(bundle=bundle, stream=stream)
    validate_export(export, end)
    return Attestation(
        source="amazon-ads-production-v1", organization_id=g.organization_id,
        authorization=g.authorization, client_id=g.client_id, inventory_complete=True,
        spend_complete=True, sku_asins=asins, export=export,
    )
