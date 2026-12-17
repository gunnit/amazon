"""Run against a migrated disposable local PostgreSQL DB. No provider or Redis calls."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import deps
from app.api.v1 import ads_automation as api
from app.config import settings
from app.core.security import create_access_token
from app.db.session import get_db
from app.models.ads_automation import AdsReview
from app.models.advertising import AdvertisingCampaign
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.user import User, UserRole, Organization, OrganizationMember
from app.services.ads_automation.scheduler import tick_one

DB = os.getenv("ADS_AUTOMATION_TEST_DATABASE_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DB, reason="set local ADS_AUTOMATION_TEST_DATABASE_URL")]
NOW = datetime(2026, 12, 17, 23, 10, tzinfo=timezone.utc)  # Friday 00:10 in Italy
KEY = "9007199254740993"
WINDOW = dict(action="pause", percent=0, weekdays=[4], start_hour=0, end_hour=2)


def export(account, now=NOW):
    end = NOW.date() - timedelta(days=7)
    scope = dict(account_id=str(account), profile_id="112")
    header = dict(**scope, created_at=NOW.isoformat(), start_date=(end - timedelta(days=13)).isoformat(),
                  end_date=end.isoformat())
    rows = [dict(date=(end - timedelta(days=n)).isoformat(), campaignId=123, adGroupId=33,
                 clicks=6, cost="3", sales7d="18") for n in range(14)]
    return dict(bundle=dict(
        **scope, account_type="seller", marketplace_id="APJ6JRA9NG5V4", campaign_id="123",
        state_at=now.isoformat(), currency="EUR", campaign_state="ENABLED", daily_spend=4,
        timezone="Europe/Rome",
        groups=[dict(ad_group_id="33", state="ENABLED", advertised_asins=["B00000TEST"], keywords=[
            dict(keyword_id=KEY, keyword="zaino", match_type="EXACT", state="ENABLED", bid="0.80")
        ])],
        targeting=dict(**header, report_type="spTargeting", report_id="T1", rows=[
            dict(**r, keywordId=int(KEY), keyword="zaino", matchType="EXACT") for r in rows]),
        products=dict(**header, report_type="spAdvertisedProduct", report_id="P1", rows=[
            dict(**r, advertisedAsin="B00000TEST") for r in rows]),
    ), stream=dict(
        **scope, campaign_id="123", marketplace_id="APJ6JRA9NG5V4", currency="EUR", timezone="Europe/Rome",
        source="amazon-marketing-stream", rows=[
            dict(start=(now.replace(minute=0) - timedelta(hours=i)).isoformat(),
                 clicks=2, spend="1.20", sales="8", complete=True, source="ads")
            for i in range(1, 169)
        ],
    ))


@pytest_asyncio.fixture
async def qa(monkeypatch):
    url = make_url(DB)
    assert url.host in {"localhost", "127.0.0.1"} and not url.query
    engine = create_async_engine(url.set(drivername="postgresql+asyncpg"))
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    org, account, other, foreign = [uuid4() for _ in range(4)]
    people = {role: uuid4() for role in ("admin", "second", "viewer", "outsider")}
    async with sessions.begin() as db:
        db.add_all([Organization(id=o, name="Test", slug=str(o)) for o in (org, other)])
        for name, uid in people.items():
            db.add(User(id=uid, email=f"{uid}@example.invalid", full_name=name, hashed_password="disabled"))
        await db.flush()
        for name, uid in people.items():
            db.add(OrganizationMember(
                user_id=uid, organization_id=other if name == "outsider" else org,
                role=UserRole.VIEWER if name == "viewer" else UserRole.ADMIN,
            ))
        for aid, oid in ((account, org), (foreign, other)):
            db.add(AmazonAccount(
                id=aid, organization_id=oid, account_name="Prova", marketplace_country="IT",
                marketplace_id="APJ6JRA9NG5V4", account_type=AccountType.SELLER, advertising_profile_id="112",
            ))
        await db.flush()
        for c, kind in (("123", "sponsoredProducts"), ("444", "sponsoredBrands")):
            db.add(AdvertisingCampaign(account_id=account, campaign_id=c, campaign_type=kind,
                                       campaign_name="Prova", state="enabled"))

    async def session():
        async with sessions.begin() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = session
    monkeypatch.setattr(deps, "is_token_revoked", lambda jti: False)
    monkeypatch.setattr(settings, "ADS_AUTOMATION_REVIEW", True)
    qa = SimpleNamespace(account=account, foreign=foreign, sessions=sessions, now=NOW, people=people, app=app)
    monkeypatch.setattr(api, "clock", lambda: qa.now)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def call(action="", body=None, *, status=200, actor="admin", campaign="123", aid=account,
                           demo=False, **params):
                headers = {}
                if actor:
                    token = create_access_token(dict(sub=str(people[actor])))
                    headers["Authorization"] = f"Bearer {token}"
                path = f"/{aid}" + (f"/{campaign}" if campaign else "") + (f"/{action}" if action else "")
                res = await client.request("GET" if body is None else "POST", path,
                                           params=dict(demo=demo, **params), headers=headers, json=body)
                assert res.status_code == status, res.text[:600]
                return res.json()
            qa.call = call
            yield qa
    finally:
        async with sessions.begin() as db:
            await db.execute(delete(Organization).where(Organization.id.in_([org, other])))
            await db.execute(delete(User).where(User.id.in_(list(people.values()))))
        await engine.dispose()


def proposal(detail, **changes):
    return dict(revision=detail["revision"], policy=detail["policy"], **changes)


async def test_off_switch_permissions_and_unmatched_daily_data(qa, monkeypatch):
    call = qa.call
    monkeypatch.setattr(settings, "ADS_AUTOMATION_REVIEW", False)
    await call(status=404)
    monkeypatch.setattr(settings, "ADS_AUTOMATION_REVIEW", True)
    await call(actor=None, status=403)
    await call(actor="outsider", status=404, demo=True, campaign="900001")
    await call(aid=qa.foreign, status=404)
    await call(campaign="444", status=404)
    assert len((await call(campaign=None))["campaigns"]) == 1
    d = await call(actor="viewer")
    assert not d["targets"] and d["blockers"] and not d["can_approve"]
    await call("policy", proposal(d), status=403, actor="viewer")
    await call("schema", actor="viewer", status=403)
    await call("evidence", export(qa.account), status=403, actor="viewer", revision=0)
    await call("preview", proposal(d, kind="bid", keyword_id=KEY), status=409)
    await call("preview", proposal(d, kind="bid", keyword_id=KEY, live=True), status=422)


async def test_import_scoping_and_no_invented_hours(qa):
    call = qa.call
    assert "bundle" in (await call("schema"))["properties"]
    payload = export(qa.account)
    for category, field in (("bundle", "profile_id"), ("bundle", "account_id"),
                            ("bundle", "marketplace_id"), ("bundle", "campaign_id"), ("stream", "profile_id")):
        bad = deepcopy(payload)
        bad[category][field] = "456"
        await call("evidence", bad, revision=0, status=409 if category == "bundle" else 422)
    payload["stream"]["rows"][0]["source"] = "fixture"
    await call("evidence", payload, revision=0, status=422)
    del payload["stream"]
    d = await call("evidence", payload, revision=0)
    assert not d["hours"] and d["hour_error"]
    await call("preview", proposal(d, kind="rule", rule=WINDOW), status=409)
    assert (await call("evidence", payload, revision=0))["revision"] == d["revision"]
    assert (await call("preview", proposal(d, kind="bid", keyword_id=KEY)))["token"]


async def test_import_approve_concurrently_undo_replay_and_account_rotation(qa):
    call = qa.call
    d = await call("evidence", export(qa.account), revision=0)
    t, = d["targets"]
    assert d["period"] == {"start": "2026-11-27", "end": "2026-12-10", "attribution_days": 7}
    assert t["keyword_id"] == KEY and t["ad_group_id"] == "33" and t["asin"] == "B00000TEST"
    assert (t["clicks"], t["spend"], t["sales"], t["bid"], t["proposed_bid"]) == (84, 42, 252, 0.8, 0.88)
    assert len(d["hours"]) == 24 and d["hours"][0]["spend"] == 8.4
    req = proposal(d, kind="bid", keyword_id=KEY)
    a, b = [dict(token=(await call("preview", req))["token"]) for _ in range(2)]
    await call("approve", a, actor="second", status=404)
    await call("approve", a, actor="viewer", status=403)
    await call("approve", a, campaign="900001", demo=True, status=404)
    approved, replay = await asyncio.gather(call("approve", a), call("approve", a))
    assert approved == replay and approved["targets"][0]["bid"] == .88
    await call("approve", b, status=409)
    assert len(approved["history"]) == 2
    event, = [h for h in approved["history"] if h["can_undo"]]
    undo = dict(id=event["id"])
    reverted = await call("undo", undo)
    assert reverted["targets"][0]["bid"] == .8
    assert await call("undo", undo) == await call("approve", a) == reverted
    async with qa.sessions.begin() as db:
        row = await db.scalar(select(AdsReview).where(AdsReview.account_id == qa.account))
        assert row.evidence["targets"][0]["keyword_id"] == KEY
        assert row.evidence["targets"][0]["bid"] == "0.80"
        assert await db.scalar(select(AdvertisingCampaign.state).where(
            AdvertisingCampaign.account_id == qa.account, AdvertisingCampaign.campaign_id == "123"
        )) == "enabled"
        await db.execute(update(AmazonAccount).where(AmazonAccount.id == qa.account)
                         .values(advertising_profile_id="333"))
    assert not (await call())["targets"]
    await call("approve", a, status=404)


async def test_expired_preview_policy_change_and_stale_state(qa):
    call = qa.call
    d = await call("evidence", export(qa.account), revision=0)
    req = proposal(d, kind="bid", keyword_id=KEY)
    p = await call("preview", req)
    qa.now += timedelta(minutes=5)
    await call("approve", dict(token=p["token"]), status=409)
    p = await call("preview", req)
    updated = await call("policy", dict(revision=d["revision"], policy=dict(d["policy"], metric="acos", goal=25)))
    assert "ACoS" in updated["targets"][0]["reason"]
    await call("approve", dict(token=p["token"]), status=409)
    qa.now = NOW + timedelta(minutes=14)
    p = await call("preview", proposal(updated, kind="bid", keyword_id=KEY))
    qa.now += timedelta(minutes=2)
    await call("approve", dict(token=p["token"]), status=409)
    assert (await call())["blockers"]
    await call("evidence", export(qa.account), revision=updated["revision"], status=422)


async def test_scheduled_refresh_late_restore_replay_and_revocation(qa):
    qa.app.state.scheduler = SimpleNamespace(running=True, get_job=lambda key: key == "ads-review")
    call = qa.call
    d = await call("evidence", export(qa.account), revision=0)
    p = await call("preview", proposal(d, kind="rule", rule=WINDOW))
    d = await call("approve", dict(token=p["token"]))
    assert d["campaign_state"] == "PAUSED"
    async with qa.sessions.begin() as db:
        rid = await db.scalar(select(AdsReview.id).where(AdsReview.account_id == qa.account))

    async def tick():
        async with qa.sessions.begin() as db:
            await tick_one(db, rid, qa.now)

    await tick()
    assert await call() == d
    qa.now += timedelta(hours=2)
    await tick()
    stale = await call()
    assert stale["campaign_state"] == "PAUSED" and stale["blockers"]
    refresh = export(qa.account, qa.now)
    changed = deepcopy(refresh)
    changed["bundle"]["groups"][0]["keywords"][0]["bid"] = "0.99"
    await call("evidence", changed, revision=stale["revision"], status=409)
    await call("evidence", refresh, revision=stale["revision"])
    await tick()
    restored = await call()
    assert restored["campaign_state"] == "ENABLED" and not restored["blockers"]
    await tick()
    assert await call() == restored
    async with qa.sessions.begin() as db:
        await db.execute(update(OrganizationMember).where(
            OrganizationMember.user_id == qa.people["admin"]).values(role=UserRole.VIEWER))
    await tick()
    assert not (await call())["rule"]


async def test_demo_projection_separate_and_disable_idempotent(qa):
    call = qa.call
    demo = dict(campaign="900001", demo=True)
    d = await call(**demo)
    assert d["targets"] and not (await call())["targets"]
    p = await call("preview", proposal(d, kind="rule", rule=WINDOW), **demo)
    assert "Nessun ripristino automatico" in p["description"]
    d = await call("approve", dict(token=p["token"]), **demo)
    assert d["campaign_state"] == "PAUSED"
    async with qa.sessions.begin() as db:
        assert await db.scalar(select(AdsReview.scheduled).where(AdsReview.account_id == qa.account)) is False
    p = await call("preview", proposal(d, kind="disable"), **demo)
    d = await call("approve", dict(token=p["token"]), **demo)
    assert d["campaign_state"] == "ENABLED" and not d["rule"]
    assert await call("approve", dict(token=p["token"]), **demo) == d
    assert not (await call())["history"]
