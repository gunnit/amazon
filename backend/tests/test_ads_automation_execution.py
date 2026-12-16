"""Real ASGI, JWT, PostgreSQL, Ed25519 and client code. All provider HTTP is in memory."""
import asyncio
from base64 import b64encode
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.v1 import ads_execution
from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.amazon_account import AmazonAccount
from app.models.user import OrganizationMember, UserRole
from app.services.ads_automation import execution, live_authority as auth, live_store as store
from test_ads_automation_api import DB, KEY, NOW, WINDOW, export, qa

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DB, reason="local ADS_AUTOMATION_TEST_DATABASE_URL required")]
POLICY = dict(metric="roas", goal=4, max_bid="1.50", max_daily_spend=50)


class Remote:
    def __init__(self):
        self.calls, self.writes = [], []
        self.now = NOW + timedelta(seconds=10)
        self.bid, self.state, self.budget, self.percent = .8, "ENABLED", 20, 20
        self.changed = {"keywords": NOW - timedelta(days=1), "campaigns": NOW - timedelta(days=1)}
        self.error = None

    def request(self, req):
        self.calls.append(req.url.path)
        path = req.url.path
        if path == "/auth/o2/token":
            return httpx.Response(200, json=dict(access_token="fake-token", expires_in=3600))
        assert req.headers["authorization"] == "Bearer fake-token"
        if path == "/v2/profiles/112":
            return httpx.Response(200, json=dict(
                profileId=112, countryCode="IT", currencyCode="EUR", timezone="Europe/Rome",
                accountInfo=dict(marketplaceStringId="APJ6JRA9NG5V4", type="seller"),
            ))
        assert req.headers["amazon-advertising-api-scope"] == "112"
        if path == "/sp/campaigns/budget/usage":
            return httpx.Response(207, json=dict(success=[dict(
                campaignId="123", index=0, budget=self.budget, budgetUsagePercent=self.percent,
                usageUpdatedTimestamp=self.now.isoformat(),
            )]))
        if path == "/sp/campaigns/123/budgetRules":
            return httpx.Response(200, json=dict(associatedRules=[]))
        if path == "/sp/rules/optimization/search":
            return httpx.Response(200, json=dict(optimizationRules=[]))

        entity = path.split("/")[2]
        if req.method == "PUT":
            self.writes.append(json.loads(req.content))
            if self.error == "timeout":
                raise httpx.ReadTimeout("do not persist provider text")
            if self.error == "partial":
                return httpx.Response(207, json={entity: {"error": [{"index": 0}]}})
            item, = self.writes[-1][entity]
            if self.error != "readback":
                if entity == "keywords":
                    self.bid = item["bid"]
                else:
                    self.state = item["state"]
                self.changed[entity] = self.now
            key = "keywordId" if entity == "keywords" else "campaignId"
            return httpx.Response(207, json={entity: {"success": [{"index": 0, key: item[key]}]}})
        if entity == "targets":
            return httpx.Response(200, json=dict(targetingClauses=[], totalResults=0))
        item = {
            "campaigns": dict(targetingType="MANUAL", dynamicBidding=dict(strategy="MANUAL"),
                              budget=dict(budget=self.budget, budgetType="DAILY")),
            "adGroups": dict(adGroupId="33"),
            "keywords": dict(adGroupId="33", keywordId=KEY, keywordText="zaino", matchType="EXACT", bid=self.bid),
            "productAds": dict(adGroupId="33", adId="131", sku="SKU-1"),
        }[entity]
        item.update(campaignId="123", state=self.state if entity == "campaigns" else "ENABLED",
                    extendedData=dict(lastUpdateDateTime=self.changed.get(entity, NOW).isoformat()))
        return httpx.Response(200, json={entity: [item], "totalResults": 1})


@pytest_asyncio.fixture
async def live(qa, monkeypatch):
    remote = Remote()
    signing = Ed25519PrivateKey.generate()
    actor = qa.people["admin"]
    async with qa.sessions.begin() as db:
        account = await db.get(AmazonAccount, qa.account)
        account.advertising_refresh_token_encrypted = "synthetic-only"
        grant = auth.Grant(
            user_id=actor, account_id=account.id, organization_id=account.organization_id, campaign_id="123",
            profile_id="112", marketplace_id=account.marketplace_id, client_id="fake", timezone="Europe/Rome",
            authorization=auth.scope_for(account, False), oauth_scope="advertising::campaign_management",
            permission="advertiser_campaign_edit", actions=["bid", "daypart_bid", "pause", "resume"],
            max_bid=2, max_daily_spend=50, expires=NOW + timedelta(days=9),
            collector_public_key=b64encode(signing.public_key().public_bytes_raw()).decode(),
        )

    flags = SimpleNamespace(ADS_EXECUTION_ENABLED=True, is_production=True, ADS_AUTOMATION_REVIEW=False,
                            APP_DEBUG=False, DEV_FIXTURE_AMAZON_DIR=None, AMAZON_ADS_API_BASE_URL=None,
                            ADS_EXECUTION_GRANTS=json.dumps([grant.model_dump(mode="json")]))
    monkeypatch.setattr(auth, "settings", flags)
    monkeypatch.setattr(store, "clock", lambda: remote.now)
    monkeypatch.setattr(execution, "_build_engine", lambda **kw: create_async_engine(
        make_url(DB).set(drivername="postgresql+asyncpg")))
    monkeypatch.setattr(store, "resolve_advertising_credentials", lambda *args: dict(
        profile_id="112", client_id="fake", client_secret="fake", refresh_token="fake",
        base_url="https://advertising-api-eu.amazon.com",
    ))

    def client(*args, **kwargs):
        transport = httpx.Client(transport=httpx.MockTransport(remote.request))
        with patch("app.core.amazon.advertising_client.httpx.Client", return_value=transport):
            return AdvertisingAPIClient(*args, **kwargs)

    monkeypatch.setattr(store, "AdvertisingAPIClient", client)
    app = FastAPI()
    app.include_router(ads_execution.router)
    app.state.scheduler = SimpleNamespace(running=True, get_job=lambda k: k == "ads-execution")

    async def session():
        async with qa.sessions() as db:
            yield db
            await db.commit()

    app.dependency_overrides[get_db] = session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        async def call(action="", body=None, *, status=200, who="admin", headers=None, campaign="123"):
            token = create_access_token(dict(sub=str(qa.people[who])))
            path = f"/{qa.account}/{campaign}" + ("/" + action if action else "")
            payload = {"content": body} if isinstance(body, bytes) else {"json": body}
            response = await api.request(
                "POST" if body is not None else "GET", path,
                headers={"Authorization": f"Bearer {token}", **(headers or {})}, **payload,
            )
            assert response.status_code == status, response.text[:800]
            return response.json()

        async def feed(*, hourly=True, trusted=True, at=NOW, status=200):
            # Closed stream buckets remain aligned to UTC hours, even when
            # the signed inventory and spend snapshot arrives mid-minute.
            report = export(qa.account, at.replace(second=0, microsecond=0))
            report["bundle"]["state_at"] = at.isoformat()
            report["bundle"]["campaign_state"] = remote.state
            report["bundle"]["groups"][0]["keywords"][0]["bid"] = str(remote.bid)
            if not hourly:
                del report["stream"]
            raw = json.dumps(dict(
                source="amazon-ads-production-v1", inventory_complete=True, spend_complete=True,
                authorization=grant.authorization, organization_id=str(grant.organization_id),
                client_id="fake", sku_asins={"SKU-1": "B00000TEST"}, export=report,
            )).encode()
            signature = b64encode(signing.sign(raw if trusted else b"wrong")).decode()
            return await call("evidence", raw, status=status,
                              headers={"X-Ads-Signature": signature, "Content-Type": "application/json"})

        async def plan(*, rule=None, status=200, policy=POLICY):
            revision = (await call())["revision"]
            change = dict(kind="rule", rule=rule) if rule else dict(kind="bid", keyword_id=KEY)
            return await call("preview", dict(revision=revision, policy=policy, **change), status=status)

        yield SimpleNamespace(remote=remote, call=call, feed=feed, plan=plan, flags=flags, app=app, qa=qa)


def confirmation(response, undo=False):
    op = response["operation"]
    return dict(operation=op["id"], digest=op["digest"],
                acknowledgement="ANNULLA SU AMAZON" if undo else "APPLICA SU AMAZON")


async def test_denied_permission_default_review_and_signed_feed(live):
    live.flags.ADS_EXECUTION_ENABLED = False
    await live.call(status=404)
    await execution.scan()
    live.flags.ADS_EXECUTION_ENABLED = True
    live.flags.ADS_AUTOMATION_REVIEW = True
    await live.call(status=404)
    live.flags.ADS_AUTOMATION_REVIEW = False
    for actor in ("viewer", "outsider", "second"):
        await live.call(who=actor, status=403)
    await live.call(campaign="444", status=403)
    await live.feed(trusted=False, status=409)
    await live.plan(status=409)
    await live.feed(hourly=False)
    await live.plan(rule=WINDOW, status=409)
    await live.plan(policy=dict(POLICY, max_bid=3), status=409)
    assert not live.remote.calls


async def test_bid_approve_concurrently_and_undo_once(live):
    await live.feed()
    proposal = await live.plan()
    assert proposal["operation"]["after"] == "0.88" and not live.remote.writes
    approve = confirmation(proposal)
    await live.call("confirm", dict(approve, acknowledgement=""), status=422)
    await live.call("confirm", dict(approve, digest="a" * 64), status=409)
    await live.call("confirm", approve, who="second", status=403)
    responses = await asyncio.gather(*[live.call("confirm", approve) for _ in range(2)])
    assert any(r["operation"]["status"] == "applied" for r in responses)
    assert live.remote.writes == [{"keywords": [{"keywordId": KEY, "bid": 0.88}]}]
    live.remote.now += timedelta(seconds=1)
    undo = confirmation(proposal, True)
    restored = await live.call("undo", undo)
    assert restored["operation"]["status"] == "restored"
    assert (await live.call("undo", undo)) == restored
    assert (await live.call("confirm", approve)) == restored
    assert len(live.remote.writes) == 2 and live.remote.bid == 0.8
    await live.plan(status=409)
    assert {"proposal", "confirm", "send", "applied", "restored"} <= {e["kind"] for e in restored["history"]}
    assert "fake-token" not in json.dumps(restored)


@pytest.mark.parametrize("failure", ["timeout", "partial", "readback"])
async def test_ambiguous_results_freeze_dispatch_and_undo(live, failure):
    await live.feed()
    approve = confirmation(await live.plan())
    live.remote.error = failure
    result = await live.call("confirm", approve)
    assert result["operation"]["status"] == "uncertain" and "provider text" not in json.dumps(result)
    await live.call("confirm", approve)
    await live.call("undo", confirmation(result, True), status=409)
    await live.plan(status=409)
    assert len(live.remote.writes) == 1


@pytest.mark.parametrize("drift", ["bid", "campaign", "version", "usage", "budget", "expired", "grant"])
async def test_confirmation_fails_closed_before_send(live, drift):
    await live.feed()
    approval = confirmation(await live.plan())
    if drift == "expired":
        live.remote.now += timedelta(minutes=5)
        await live.call("confirm", approval, status=409)
    elif drift == "grant":
        live.flags.ADS_EXECUTION_GRANTS = "[]"
        await live.call("confirm", approval, status=403)
    else:
        if drift == "bid":
            live.remote.bid = .79
        if drift == "campaign":
            live.remote.state = "PAUSED"
        if drift == "version":
            live.remote.changed["keywords"] += timedelta(seconds=1)
        if drift == "usage":
            live.remote.percent = 99
        if drift == "budget":
            live.remote.budget = 40
        result = await live.call("confirm", approval)
        assert result["operation"]["status"] == "rejected"
    assert not live.remote.writes


async def test_undo_never_overwrites_a_manual_change(live):
    await live.feed()
    response = await live.call("confirm", confirmation(await live.plan()))
    live.remote.bid = .77
    result = await live.call("undo", confirmation(response, True))
    assert result["operation"]["warning"] and len(live.remote.writes) == 1
    assert live.remote.bid == .77


@pytest.mark.parametrize("action", ["pause", "resume", "bid"])
async def test_scheduler_activates_and_restores_one_verified_window(live, action):
    remote = live.remote
    if action == "resume":
        remote.state = "PAUSED"
    start = (remote.state, remote.bid)
    rule = dict(WINDOW, action=action, start_hour=1, end_hour=2)
    if action == "bid":
        rule.update(keyword_id=KEY, percent=-10)
    await live.feed()
    plan = await live.plan(rule=rule)
    result = await live.call("confirm", confirmation(plan))
    assert result["operation"]["status"] == "armed" and not remote.writes
    await execution.scan()
    assert not remote.writes
    remote.now += timedelta(hours=1)
    await execution.scan()  # stale collector
    assert not remote.writes
    await live.feed(at=remote.now - timedelta(seconds=10))
    await execution.scan()
    await execution.scan()
    assert (await live.call())["operation"]["status"] == "applied"
    assert len(remote.writes) == 1 and (remote.state, remote.bid) != start
    remote.now += timedelta(hours=1)
    await live.feed(at=remote.now - timedelta(seconds=10))
    await execution.scan()
    await execution.scan()
    assert (await live.call())["operation"]["status"] == "restored"
    assert len(remote.writes) == 2 and (remote.state, remote.bid) == start


async def test_role_revocation_stops_armed_rule(live):
    await live.feed()
    rule = dict(WINDOW, start_hour=1)
    await live.call("confirm", confirmation(await live.plan(rule=rule)))
    live.remote.now += timedelta(hours=1)
    await live.feed(at=live.remote.now - timedelta(seconds=10))
    async with live.qa.sessions.begin() as db:
        await db.execute(update(OrganizationMember).where(
            OrganizationMember.user_id == live.qa.people["admin"]).values(role=UserRole.VIEWER))
    await execution.scan()
    assert not live.remote.writes


async def test_committed_crash_claim_never_replayed(live, monkeypatch):
    await live.feed()
    body = confirmation(await live.plan())

    async def crash(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(execution, "_dispatch", crash)
    with pytest.raises(RuntimeError, match="interrupted"):
        await live.call("confirm", body)
    assert (await live.call("confirm", body))["operation"]["status"] == "sending"
    await live.plan(status=409)
    assert not live.remote.writes


async def test_live_and_review_ledgers_never_share_evidence_or_tokens(live):
    review = await live.qa.call("evidence", export(live.qa.account), revision=0)
    trial = await live.qa.call("preview", dict(revision=review["revision"], policy=POLICY,
                                              kind="bid", keyword_id=KEY))
    await live.plan(status=409)
    assert not live.remote.calls
    await live.feed()
    proposal = await live.plan()
    command = confirmation(proposal)
    await live.call("confirm", dict(command, operation=trial["token"]), status=409)
    await live.qa.call("approve", dict(token=command["operation"]), status=404)
    assert not live.remote.writes


async def test_replaced_feed_and_disabled_scheduler_require_new_approval(live):
    await live.feed()
    plan = await live.plan(rule=WINDOW)
    live.app.state.scheduler.running = False
    await live.call("confirm", confirmation(plan), status=409)
    await live.plan(rule=WINDOW, status=409)
    live.app.state.scheduler.running = True
    await live.feed(at=live.remote.now)
    await live.call("confirm", confirmation(plan), status=409)
    assert not live.remote.writes


async def test_cancel_before_window_prevents_delayed_dispatch(live):
    await live.feed()
    plan = await live.plan(rule=dict(WINDOW, start_hour=1))
    await live.call("confirm", confirmation(plan))
    result = await live.call("undo", confirmation(plan, True))
    assert result["operation"]["status"] == "cancelled"
    live.remote.now += timedelta(hours=1)
    await live.feed(at=live.remote.now)
    await execution.scan()
    assert not live.remote.writes


async def test_daypart_spend_exhaustion_restores_only_once(live):
    await live.feed()
    plan = await live.plan(rule=dict(WINDOW, action="bid", percent=10, keyword_id=KEY))
    await live.call("confirm", confirmation(plan))
    assert live.remote.bid == .88
    live.remote.now += timedelta(seconds=1)
    live.remote.percent = 100
    await execution.scan()
    await execution.scan()
    assert live.remote.bid == .8 and len(live.remote.writes) == 2
    assert (await live.call())["operation"]["status"] == "restored"


async def test_late_scheduler_never_resumes_after_restore_grace(live):
    await live.feed()
    plan = await live.plan(rule=WINDOW)
    await live.call("confirm", confirmation(plan))
    live.remote.now += timedelta(hours=3)
    await live.feed(at=live.remote.now - timedelta(seconds=3))
    await execution.scan()
    assert (await live.call())["operation"]["warning"]
    assert live.remote.state == "PAUSED" and len(live.remote.writes) == 1
    result = await live.call("undo", confirmation(plan, True))
    assert result["operation"]["status"] == "restored"
    assert live.remote.state == "ENABLED"


async def test_renewal_disallows_old_confirmation_and_cannot_take_over_active_job(live):
    await live.feed()
    plan = await live.plan(policy=dict(POLICY, metric="acos", goal=25))
    grant, = json.loads(live.flags.ADS_EXECUTION_GRANTS)
    live.flags.ADS_EXECUTION_GRANTS = json.dumps([dict(grant, max_bid="1.80")])
    await live.call("confirm", confirmation(plan), status=409)
    fresh = await live.plan(policy=dict(POLICY, metric="acos", goal=25))
    assert "ACoS" in fresh["operation"]["reason"]
    await live.call("confirm", confirmation(fresh))
    live.flags.ADS_EXECUTION_GRANTS = json.dumps([grant])
    await live.call("undo", confirmation(fresh, True), status=403)
    assert len(live.remote.writes) == 1


async def test_reject_two_writers_for_same_remote_campaign(live):
    grant, = json.loads(live.flags.ADS_EXECUTION_GRANTS)
    other = dict(grant, user_id=str(live.qa.people["second"]), account_id=str(live.qa.foreign))
    live.flags.ADS_EXECUTION_GRANTS = json.dumps([grant, other])
    await live.call(status=403)
    assert not live.remote.calls
