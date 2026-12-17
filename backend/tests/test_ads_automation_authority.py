"""Offline execution gates. All keys, IDs, receipts and observations are synthetic."""
import json
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.models.amazon_account import AccountType
from app.services.ads_automation import live_authority as auth
from app.services.ads_automation.review import RequestChange

NOW = datetime(2026, 12, 16, 11, tzinfo=timezone.utc)
USER = uuid4()
CAMPAIGN = "31000"


@pytest.fixture
def account():
    return SimpleNamespace(
        id=uuid4(), organization_id=uuid4(), is_active=True,
        account_type=AccountType.SELLER, marketplace_id="APJ6JRA9NG5V4",
        advertising_profile_id="8100", advertising_refresh_token_encrypted="synthetic",
    )


@pytest.fixture
def key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def grant(account, key, monkeypatch):
    permission = auth.Grant(
        organization_id=account.organization_id, account_id=account.id, user_id=USER,
        campaign_id=CAMPAIGN, profile_id=account.advertising_profile_id,
        marketplace_id=account.marketplace_id, timezone="Europe/Rome", client_id="synthetic-client",
        authorization=auth.scope_for(account, False), oauth_scope="advertising::campaign_management",
        permission="advertiser_campaign_edit", actions=["bid", "daypart_bid", "pause", "resume"],
        max_bid="1.50", max_daily_spend="30", expires=NOW + timedelta(days=8),
        collector_public_key=b64encode(key.public_key().public_bytes_raw()).decode(),
    )
    # Replace only this pure module's settings object. Never enable the application.
    monkeypatch.setattr(auth, "settings", SimpleNamespace(
        ADS_EXECUTION_ENABLED=True, is_production=True, ADS_AUTOMATION_REVIEW=False, APP_DEBUG=False,
        DEV_FIXTURE_AMAZON_DIR=None, AMAZON_ADS_API_BASE_URL=None,
        ADS_EXECUTION_GRANTS=json.dumps([permission.model_dump(mode="json")]),
    ))
    return permission


def change(action="bid", **limits):
    policy = dict(metric="roas", goal=4, max_bid="1.50", max_daily_spend="30") | limits
    fields = dict(revision=1, policy=policy)
    if action == "bid":
        return RequestChange(**fields, kind="bid", keyword_id="711")
    if action == "disable":
        return RequestChange(**fields, kind="disable")
    rule = dict(weekdays=[4], start_hour=0, end_hour=2, action=action)
    if action == "daypart_bid":
        rule.update(action="bid", keyword_id="711", percent=-10)
    return RequestChange(**fields, kind="rule", rule=rule)


@pytest.mark.parametrize(("flag", "value"), [
    ("ADS_EXECUTION_ENABLED", False), ("is_production", False), ("ADS_AUTOMATION_REVIEW", True),
    ("APP_DEBUG", True), ("DEV_FIXTURE_AMAZON_DIR", "test"), ("AMAZON_ADS_API_BASE_URL", "custom"),
])
def test_review_fixtures_debug_and_nonstandard_endpoints_cannot_authorize(grant, account, flag, value):
    setattr(auth.settings, flag, value)
    assert not auth.enabled()
    with pytest.raises(auth.Stop):
        auth.permission(account, CAMPAIGN, USER, NOW)
    with pytest.raises(auth.Stop):
        grant.check(change(), NOW)


@pytest.mark.parametrize("edits", [
    {"id": uuid4()}, {"organization_id": uuid4()}, {"marketplace_id": "different"},
    {"account_type": AccountType.VENDOR}, {"advertising_profile_id": "999"},
    {"advertising_refresh_token_encrypted": None}, {"advertising_refresh_token_encrypted": "rotated"},
    {"is_active": False},
])
def test_grant_invalid_after_account_change_or_reconnect(grant, account, edits):
    for field, value in edits.items():
        setattr(account, field, value)
    with pytest.raises(auth.Stop):
        auth.permission(account, CAMPAIGN, USER, NOW)


def test_exactly_one_valid_current_grant_for_same_user_and_campaign(grant, account):
    assert auth.permission(account, CAMPAIGN, USER, NOW).digest == grant.digest
    for campaign, user, now in ((CAMPAIGN, uuid4(), NOW), ("123", USER, NOW), (CAMPAIGN, USER, grant.expires)):
        with pytest.raises(auth.Stop):
            auth.permission(account, campaign, user, now)
    raw = grant.model_dump(mode="json")
    for entry in (
        "malformed", "[]", json.dumps([raw, raw]),
        json.dumps([{**raw, "authorization": auth.scope_for(account, True)}]),
        json.dumps([{**raw, "oauth_scope": "wrong"}]), json.dumps([{**raw, "permission": "read"}]),
    ):
        auth.settings.ADS_EXECUTION_GRANTS = entry
        with pytest.raises(auth.Stop):
            auth.permission(account, CAMPAIGN, USER, NOW)


def test_action_ceiling_expiry_and_inverse_authorization(grant):
    for action in ("bid", "daypart_bid", "pause", "resume"):
        grant.check(change(action), NOW)
        restricted = grant.model_copy(update={"actions": [a for a in grant.actions if a != action]})
        assert restricted.digest != grant.digest
        with pytest.raises(auth.Stop):
            restricted.check(change(action), NOW)
        if action in ("pause", "resume"):
            inverse = "resume" if action == "pause" else "pause"
            with pytest.raises(auth.Stop):
                restricted.check(change(inverse), NOW)
    for request in (change(max_bid="1.51"), change(max_daily_spend="30.01"), change("disable")):
        with pytest.raises(auth.Stop):
            grant.check(request, NOW)
    with pytest.raises(auth.Stop):
        grant.check(change(), grant.expires)


@pytest.fixture
def payload(grant):
    end = NOW.date() - timedelta(days=8)
    identity = dict(account_id=str(grant.account_id), profile_id=grant.profile_id)
    header = dict(**identity, created_at=NOW.isoformat(), start_date=(end - timedelta(days=13)).isoformat(),
                  end_date=end.isoformat())
    metrics = [
        dict(date=(end - timedelta(days=n)).isoformat(), campaignId=CAMPAIGN, adGroupId="610",
             clicks=10, cost="1.25", sales7d="8.70")
        for n in range(14)
    ]
    bundle = dict(
        **identity, marketplace_id=grant.marketplace_id, campaign_id=CAMPAIGN,
        timezone=grant.timezone, account_type="seller", currency="EUR", campaign_state="ENABLED",
        daily_spend="5.05", state_at=NOW.isoformat(),
        groups=[dict(
            ad_group_id="610", state="ENABLED", advertised_asins=["B00000TEST"],
            keywords=[dict(keyword_id="711", keyword="borsa", match_type="EXACT", state="ENABLED", bid="0.80")],
        )],
        targeting=dict(**header, report_id="terms", report_type="spTargeting", rows=[
            dict(**row, keywordId="711", keyword="borsa", matchType="EXACT") for row in metrics
        ]),
        products=dict(**header, report_id="products", report_type="spAdvertisedProduct", rows=[
            dict(**row, advertisedAsin="B00000TEST") for row in metrics
        ]),
    )
    return dict(
        source="amazon-ads-production-v1", organization_id=str(grant.organization_id),
        authorization=grant.authorization, client_id=grant.client_id, inventory_complete=True,
        spend_complete=True, sku_asins={"SKU-1": "B00000TEST"}, export={"bundle": bundle},
    )


def signed(key, payload):
    raw = json.dumps(payload).encode()
    return raw, b64encode(key.sign(raw)).decode()


def test_fresh_authenticated_signed_snapshot_only(key, payload, grant, account):
    raw, signature = signed(key, payload)
    verified, evidence = auth.verify(raw, signature, grant, account, NOW + timedelta(minutes=5))
    assert verified.organization_id == account.organization_id
    assert evidence.report_ids == ["terms", "products"]
    assert evidence.targets[0].keyword_id == "711"
    for clock in (NOW - timedelta(seconds=1), NOW + timedelta(minutes=5, seconds=1)):
        with pytest.raises(auth.Stop):
            auth.verify(raw, signature, grant, account, clock)


def test_reject_empty_untrusted_or_changed_signature_and_invalid_json(key, payload, grant, account):
    raw, signature = signed(key, payload)
    _, untrusted = signed(Ed25519PrivateKey.generate(), payload)
    invalid = b"malformed-private-content"
    for body, sign in (
        (raw, ""), (raw, "invalid!"), (raw, untrusted), (raw + b" ", signature),
        (invalid, b64encode(key.sign(invalid)).decode()),
    ):
        with pytest.raises(auth.Stop) as exc:
            auth.verify(body, sign, grant, account, NOW)
        assert "private-content" not in str(exc.value)
    with pytest.raises(auth.Stop):
        auth.verify(raw, signature, grant.model_copy(update={"collector_public_key": "!" * 44}), account, NOW)


@pytest.mark.parametrize(("field", "value"), [
    ("source", "fixture"), ("organization_id", str(uuid4())), ("authorization", "0" * 64),
    ("client_id", "untrusted"), ("inventory_complete", False), ("spend_complete", False),
    ("inventory_complete", 1), ("spend_complete", "true"), ("sku_asins", {}), ("extra", True),
])
def test_signature_never_overrides_provenance_or_coverage(key, payload, grant, account, field, value):
    payload[field] = value
    with pytest.raises(auth.Stop):
        auth.verify(*signed(key, payload), grant, account, NOW)


@pytest.mark.parametrize(("field", "value"), [
    ("account_id", str(uuid4())), ("profile_id", "1234"), ("campaign_id", "998"),
    ("account_type", "vendor"), ("marketplace_id", "other"), ("timezone", "UTC"),
])
def test_signature_bound_to_profile_marketplace_and_campaign(key, payload, grant, account, field, value):
    payload["export"]["bundle"][field] = value
    with pytest.raises(auth.Stop):
        auth.verify(*signed(key, payload), grant, account, NOW)


@pytest.mark.parametrize("report", ["targeting", "products"])
def test_example_receipt_is_never_an_execution_source(key, payload, grant, account, report):
    payload["export"]["bundle"][report]["report_id"] = "example-test"
    with pytest.raises(auth.Stop):
        auth.verify(*signed(key, payload), grant, account, NOW)
