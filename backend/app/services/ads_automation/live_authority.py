"""Execution requires both a deployment grant and independently signed Ads evidence."""
from base64 import b64decode
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import AwareDatetime, Field, StrictBool, TypeAdapter, ValidationError

from app.config import settings
from app.models.amazon_account import AmazonAccount

from .intake import Export, validate_export
from .reports import AdsId
from .review import Input, RequestChange
from .store import scope_for

MAX_AGE = timedelta(minutes=5)


class Stop(Exception):
    """Only these controlled, credential-free messages may reach the caller or journal."""


def require(condition, reason="Operazione Ads non autorizzata."):
    if not condition:
        raise Stop(reason)


def enabled():
    return (
        settings.ADS_EXECUTION_ENABLED and settings.is_production
        and not settings.ADS_AUTOMATION_REVIEW and not settings.APP_DEBUG
        and not settings.DEV_FIXTURE_AMAZON_DIR and not settings.AMAZON_ADS_API_BASE_URL
    )


class Grant(Input):
    organization_id: UUID
    account_id: UUID
    user_id: UUID
    campaign_id: AdsId
    profile_id: AdsId
    marketplace_id: str
    timezone: str
    client_id: str = Field(min_length=1)
    authorization: str = Field(pattern=r"^[a-f0-9]{64}$")
    oauth_scope: Literal["advertising::campaign_management"]
    permission: Literal["advertiser_campaign_edit"]
    actions: list[Literal["bid", "daypart_bid", "pause", "resume"]] = Field(min_length=1)
    max_bid: Decimal = Field(ge="0.02", le=100, decimal_places=2)
    max_daily_spend: Decimal = Field(ge="0.02", le=100000, decimal_places=2)
    expires: AwareDatetime
    collector_public_key: str = Field(min_length=44, max_length=44)

    def check(self, change: RequestChange, now: datetime):
        policy = change.policy
        require(now < self.expires and enabled())
        require(change.kind in {"bid", "rule"})
        action = change.kind
        if change.kind == "rule":
            require(change.rule is not None)
            action = "daypart_bid" if change.rule.action == "bid" else change.rule.action
        require(action in self.actions)
        if action in {"pause", "resume"}:
            require({"pause", "resume"}.issubset(self.actions))
        require(policy.max_bid <= self.max_bid and policy.max_daily_spend <= self.max_daily_spend,
                "Limiti superiori a quelli autorizzati.")

    @property
    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


def permission(account: AmazonAccount, campaign: str, user: UUID, now: datetime) -> Grant:
    require(enabled() and account.is_active and account.advertising_refresh_token_encrypted)
    try:
        grants = TypeAdapter(list[Grant]).validate_json(settings.ADS_EXECUTION_GRANTS)
    except ValidationError:
        raise Stop("Autorizzazioni Ads non valide.") from None
    matches = [
        grant for grant in grants if grant.user_id == user and grant.account_id == account.id
        and grant.campaign_id == campaign and grant.organization_id == account.organization_id
    ]
    require(len(matches) == 1)
    grant = matches[0]
    require(sum(g.profile_id == grant.profile_id and g.campaign_id == campaign
                and g.expires > now for g in grants) == 1)
    require(
        grant.profile_id == account.advertising_profile_id and grant.marketplace_id == account.marketplace_id
        and grant.authorization == scope_for(account, False) and grant.expires > now
    )
    return grant


class Attestation(Input):
    source: Literal["amazon-ads-production-v1"]
    organization_id: UUID
    authorization: str
    client_id: str
    inventory_complete: StrictBool
    spend_complete: StrictBool
    sku_asins: dict[str, str]
    export: Export


def verify(raw: bytes, signature: str, grant: Grant, account: AmazonAccount, now: datetime):
    try:
        public = Ed25519PublicKey.from_public_bytes(b64decode(grant.collector_public_key, validate=True))
        public.verify(b64decode(signature, validate=True), raw)
        data = Attestation.model_validate(json.loads(raw.decode("utf-8"), parse_float=Decimal))
        b = data.export.bundle
        require(
            data.inventory_complete and data.spend_complete
            and data.organization_id == grant.organization_id and data.authorization == grant.authorization
            and data.client_id == grant.client_id and b.account_id == str(account.id)
            and b.profile_id == grant.profile_id and b.campaign_id == grant.campaign_id
            and b.account_type == account.account_type.value and b.marketplace_id == grant.marketplace_id
            and b.timezone == grant.timezone and timedelta(0) <= now - b.state_at <= MAX_AGE
            and (b.account_type != "seller" or bool(data.sku_asins)),
            "Origine, profilo, inventario o data non verificabili.",
        )
        evidence = validate_export(data.export, now)
        require(not any(r.startswith("example-") for r in evidence.report_ids))
        return data, evidence
    except (InvalidSignature, ValueError, UnicodeError, OverflowError, RecursionError):
        raise Stop("Firma o dati del flusso Ads non validi.") from None
