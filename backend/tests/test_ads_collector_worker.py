"""Standalone collector with mocked Amazon HTTP and a real local JWT/Postgres handoff."""
from base64 import b64encode
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import update

from ads_collector import __main__, config, reports, sources, worker
from app.api.v1 import ads_execution, auth
from app.core.security import create_access_token
from app.models.user import User
from app.services.ads_automation.intake import StreamExport
from app.services.ads_automation.live_authority import Stop
from app.services.ads_automation.provider import ProviderError
from test_ads_automation_api import DB, NOW, WINDOW, export, qa
from test_ads_automation_execution import live
from test_ads_collector_mapping import AUTH, SETTINGS, item, page, wire
from test_ads_collector_reports import api, v1_row

integration = pytest.mark.skipif(not DB, reason="local ADS_AUTOMATION_TEST_DATABASE_URL required")


def save(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


@pytest.fixture
def isolated(monkeypatch):
    cfg = SimpleNamespace(ADS_EXECUTION_ENABLED=False, is_production=True, ADS_AUTOMATION_REVIEW=False,
                          DEV_FIXTURE_AMAZON_DIR=None, APP_DEBUG=False, AMAZON_ADS_API_BASE_URL=None)
    monkeypatch.setattr(config, "settings", cfg)
    monkeypatch.setenv("INTHEZON_ADS_COLLECTOR_ENABLED", "true")
    monkeypatch.delenv("VITE_ADS_AUTOMATION_REVIEW", raising=False)
    return cfg


def test_entrypoint_inert_without_opt_in(monkeypatch):
    monkeypatch.delenv("INTHEZON_ADS_COLLECTOR_ENABLED", raising=False)
    monkeypatch.setattr(worker, "run", lambda *args: pytest.fail("worker invoked"))
    assert __main__.main() == 0


@pytest.mark.parametrize("flag,value", [
    ("ADS_AUTOMATION_REVIEW", True), ("ADS_EXECUTION_ENABLED", True), ("APP_DEBUG", True),
    ("is_production", False), ("DEV_FIXTURE_AMAZON_DIR", "demo"), ("AMAZON_ADS_API_BASE_URL", "other"),
])
def test_review_demo_and_application_cannot_collect(isolated, flag, value):
    setattr(isolated, flag, value)
    with pytest.raises(Stop):
        config.check_environment()


def test_never_echo_secrets_or_sign_an_upload(tmp_path, isolated, monkeypatch, capsys):
    path = save(tmp_path / "cfg", {"evidence": "secret", "export": {}, "payload": "private-key"})
    monkeypatch.setenv("INTHEZON_ADS_COLLECTOR_CONFIG", str(path))
    assert __main__.main() == 1
    assert "secret" not in capsys.readouterr().err


@pytest.mark.parametrize("method,path,profile", [
    ("PUT", "/sp/keywords", "112"), ("PUT", "/sp/campaigns", "112"),
    ("POST", "/sp/campaigns", "112"), ("GET", "/v2/profiles/999", None),
    ("GET", "/v2/profiles", None),
    ("POST", "/reporting/reports", "999"), ("GET", "/reporting/reports/../other", "112"),
    ("POST", "/reporting/reports", "112"), ("GET", "/reporting/reports/receipt", "112"),
    ("POST", "/adsApi/v1/delete/reports", "112"), ("POST", "/adsApi/v1/create/campaigns", "112"),
    ("POST", "/adsApi/v1/query/advertiserAccounts", "999"), ("POST", "/adsApi/v1/create/reports", "999"),
    ("POST", "/adsApi/v1/retrieve/reports", None),
    ("POST", "/streams/subscriptions", "112"),
])
def test_read_client_denies_mutations_and_cross_profile_requests(method, path, profile):
    client = object.__new__(sources.ReadClient)
    client.grant = SimpleNamespace(profile_id="112", campaign_id="123")
    client.base_url = sources.ADS_API_ENDPOINTS["EU"]
    client._client = SimpleNamespace(follow_redirects=False)
    with pytest.raises(Stop):
        client._request(method, path, profile_id=profile)


def test_read_client_allows_scoped_v1_reports_without_live_provider_or_database(api):
    from test_ads_collector_reports import NOW as report_time
    config = SimpleNamespace(
        grant=SimpleNamespace(profile_id="111", campaign_id="123", client_id="fixture"),
        country="IT", ads_client_secret=SimpleNamespace(get_secret_value=lambda: "secret"),
        ads_refresh_token=SimpleNamespace(get_secret_value=lambda: "private-refresh"),
    )
    with patch("app.core.amazon.advertising_client.httpx.Client", return_value=api.client._client):
        client = sources.ReadClient(config)
    args = (client, "111", "acct", "seller", "Europe/Rome", report_time, api.path)
    with pytest.raises(reports.Pending):
        reports.fetch_reports(*args)
    targeting, products = reports.fetch_reports(*args)
    assert targeting.rows[0].adGroupId == products.rows[0].adGroupId == "32"
    assert len(api.created) == len(api.polls) == len(api.fetched) == 2
    with pytest.raises(Stop):
        client._request("POST", "/adsApi/v1/create/reports", profile_id="111",
                        json_body={"accessRequestedAccounts": [{"advertiserAccountId": "another-advertiser"}]})


@pytest.mark.asyncio
async def test_auth_rotates_expired_session_only_on_me_read(tmp_path):
    path = save(tmp_path / "session.json", dict(access_token="expired", refresh_token="refresh"))
    paths = []

    def serve(req):
        paths.append(req.url.path)
        if req.url.path.endswith("/refresh"):
            assert "authorization" not in req.headers and json.loads(req.content) == {"refresh_token": "refresh"}
            return httpx.Response(200, json=dict(access_token="fresh", refresh_token="rotated"))
        if req.headers["authorization"] == "Bearer expired":
            return httpx.Response(401)
        assert req.headers["authorization"] == "Bearer fresh"
        return httpx.Response(200, json={"id": "admin"})

    cfg = SimpleNamespace(state_dir=tmp_path, grant=SimpleNamespace(user_id="admin"))
    async with httpx.AsyncClient(base_url="https://test.invalid", transport=httpx.MockTransport(serve)) as client:
        await worker._authenticate(client, cfg)
    assert json.loads(path.read_text())["refresh_token"] == "rotated"
    assert paths == ["/api/v1/auth/me", "/api/v1/auth/refresh", "/api/v1/auth/me"]


@pytest_asyncio.fixture
async def setup(isolated, live, api, wire, monkeypatch, tmp_path):
    tmp_path.chmod(0o700)
    grant, = json.loads(live.flags.ADS_EXECUTION_GRANTS)
    ephemeral = Ed25519PrivateKey.generate()
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(ephemeral.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()))
    key_path.chmod(0o600)
    grant.update(actions=["bid"], collector_public_key=b64encode(ephemeral.public_key().public_bytes_raw()).decode())
    live.flags.ADS_EXECUTION_GRANTS = json.dumps([grant])
    cfg = dict(grant=grant, seller=SETTINGS, country="IT", account_type="seller",
               advertiser_id=SETTINGS["seller_id"], state_dir=str(tmp_path), signing_key_file=str(key_path),
               api_origin="https://test.invalid", ads_refresh_token="secret", ads_client_secret="secret")
    path = save(tmp_path / "config", cfg)
    token = create_access_token({"sub": grant["user_id"]})
    save(tmp_path / "session.json", dict(access_token=token, refresh_token="unused"))
    async with live.qa.sessions.begin() as db:
        await db.execute(update(User).where(User.id == live.qa.people["admin"]).values(
            email=f"{grant['user_id']}@example.org"))
    live.app.include_router(ads_execution.router, prefix="/api/v1/ads-execution")
    live.app.include_router(auth.router, prefix="/api/v1/auth")
    root = SimpleNamespace(cfg=cfg, path=path, live=live, docs=api.documents, receipts=api.status,
                           submissions=[], calls=[], seller_id=SETTINGS["seller_id"], subscriptions=[],
                           sku_asin="B00000TEST", alter_signature=False, skew=timedelta())

    async def inspect(req):
        root.calls.append(req.url.path)
        if req.method == "POST":
            assert req.url.path.endswith("/evidence")
            root.submissions.append(json.loads(req.content))
            if root.alter_signature:
                req.headers["x-ads-signature"] = "invalid"

    monkeypatch.setattr(worker, "_app", lambda c: httpx.AsyncClient(
        base_url=c.api_origin, transport=httpx.ASGITransport(app=live.app), event_hooks={"request": [inspect]},
    ))
    monkeypatch.setattr(sources, "clock", lambda: live.remote.now)
    monkeypatch.setattr(sources.hourly, "_client", lambda *a: pytest.fail("live AWS access prohibited"))
    server = live.remote.request

    def request(req):
        assert req.method in {"GET", "POST"}
        if req.url.path.startswith("/adsApi/v1/"):
            assert "amazon-advertising-api-scope" not in req.headers
            assert req.headers["authorization"] == "Bearer fake-token"
            req.headers["authorization"] = "Bearer fixture-oauth"
            return api.client._client.send(req)
        if req.url.path == "/streams/subscriptions":
            assert req.headers["amazon-advertising-api-scope"] == "112"
            return httpx.Response(200, json=dict(subscriptions=root.subscriptions))
        result = server(req)
        if req.url.path.startswith("/v2/profiles"):
            body = result.json()
            body["accountInfo"]["id"] = root.seller_id
            return httpx.Response(200, json=body)
        if req.url.path.endswith("/budget/usage"):
            body = result.json()
            body["success"][0]["usageUpdatedTimestamp"] = (live.remote.now - root.skew).isoformat()
            return httpx.Response(207, json=body)
        return result

    real_init = sources.ReadClient.__init__

    def initialize(self, config):
        client = httpx.Client(transport=httpx.MockTransport(request))
        with patch("app.core.amazon.advertising_client.httpx.Client", return_value=client):
            real_init(self, config)

    monkeypatch.setattr(sources.ReadClient, "__init__", initialize)
    # First run requests all three Amazon report IDs, with no evidence to sign yet.
    with pytest.raises(reports.Pending):
        await worker.run(path)
    assert not root.submissions and len(api.created) == 3
    for doc in api.status.values():
        doc.update(creationDateTime=NOW.isoformat(), completedDateTime=NOW.isoformat(),
                   lastUpdatedDateTime=NOW.isoformat())
        part = doc["completedReportParts"][0]
        part.update(urlExpirationDateTime=(NOW + timedelta(hours=1)).isoformat(),
                    url=part["url"].replace("20261216", "20261217"))
    original = export(live.qa.account)
    for name in ("targeting", "products"):
        report = original["bundle"][name]
        rows = report["rows"]
        api.documents[report["report_type"]] = [v1_row(row, "112") for row in rows + [dict(rows[0], campaignId=999)]]
    api.documents["spCampaigns"] = [v1_row(dict(campaignId="123", date="2026-12-18", cost=3.25), "112")]
    root.wire = wire[1]
    root.wire.extend([AUTH, page(item("SKU-1", "B00000TEST"))])
    return root


@integration
@pytest.mark.asyncio
async def test_first_party_reads_to_signed_api_handoff_and_bid_preview(setup):
    r = setup
    await worker.run(r.path)
    envelope, = r.submissions
    assert envelope["sku_asins"] == {"SKU-1": "B00000TEST"}
    bundle = envelope["export"]["bundle"]
    assert float(bundle["daily_spend"]) == 4  # usage higher than the daily cost receipt
    assert len(bundle["targeting"]["rows"]) == len(bundle["products"]["rows"]) == 14
    assert "secret" not in json.dumps(envelope)
    op = (await r.live.plan())["operation"]
    assert op["status"] == "preview" and op["after"] == "0.88"
    assert not r.live.remote.writes
    await r.live.plan(rule=WINDOW, status=409)
    r.wire.extend([AUTH, page(item("SKU-1", "B00000TEST"))])
    with pytest.raises(Stop):
        await worker.run(r.path)
    assert len(r.submissions) == 1


@integration
@pytest.mark.asyncio
@pytest.mark.parametrize("defect", [
    "profile", "sku", "missing", "stale", "spend", "report", "key", "scope", "signature", "missing_hourly",
])
async def test_untrusted_or_incomplete_sources_do_not_reach_a_proposal(setup, defect):
    r = setup
    if defect == "profile":
        r.seller_id = "OTHER"
    elif defect == "sku":
        r.wire[-1] = page(item("SKU-1", "B00000FAIL"))
    elif defect == "missing":
        r.docs["spTargeting"].pop(0)
    elif defect == "stale":
        r.skew = timedelta(minutes=6)
    elif defect == "spend":
        r.docs["spCampaigns"][0]["campaign.id"] = "777"
    elif defect == "report":
        r.receipts["spTargeting"]["completedReportParts"][0]["url"] = "https://untrusted.invalid/malicious"
    elif defect == "key":
        r.cfg["grant"]["collector_public_key"] = "X" * 44
    elif defect == "scope":
        r.cfg["grant"]["profile_id"] = "555"
    elif defect == "signature":
        r.alter_signature = True
    else:
        r.cfg["grant"]["actions"].append("daypart_bid")
    save(r.path, r.cfg)
    with pytest.raises((Stop, ValueError, ProviderError)):
        await worker.run(r.path)
    assert len(r.submissions) == (1 if defect == "signature" else 0)
    assert (await r.live.call())["evidence_at"] is None
    assert not r.live.remote.writes


@integration
@pytest.mark.asyncio
async def test_subscription_binding_and_hourly_preview(setup, monkeypatch):
    r = setup
    grant = r.cfg["grant"]
    grant.update(actions=["bid", "pause", "resume"])
    r.live.flags.ADS_EXECUTION_GRANTS = json.dumps([grant])
    owner = "123456789012"
    r.cfg["hourly"] = dict(owner=owner, profile_id="112", advertiser_id=r.seller_id, bucket="example-bucket",
                           traffic_stream="traffic", conversion_stream="conversion",
                           traffic_role_arn=f"arn:aws:iam::{owner}:role/t",
                           conversion_role_arn=f"arn:aws:iam::{owner}:role/c")
    save(r.path, r.cfg)
    monkeypatch.setattr(sources.hourly, "fetch_hours", lambda *args:
                        StreamExport.model_validate(export(r.live.qa.account)["stream"]))
    for name in ("traffic", "conversion"):
        arn = f"arn:aws:firehose:eu-west-1:{owner}:deliverystream/{name}"
        r.subscriptions.append(dict(
            subscriptionId=name, status="ACTIVE", dataSetId=f"sp-{name}",
            createdDate=(NOW - timedelta(days=10)).isoformat(), updatedDate=(NOW - timedelta(days=9)).isoformat(),
            destination=dict(firehoseDestination=dict(deliveryStreamArn=arn)),
        ))
    r.subscriptions[0]["status"] = "SUSPENDED"
    with pytest.raises(Stop):
        await worker.run(r.path)
    assert not r.submissions
    r.subscriptions[0]["status"] = "ACTIVE"
    r.docs["spCampaigns"][0]["metric.totalCost"] = 6.50
    await worker.run(r.path)
    assert float(r.submissions[0]["export"]["bundle"]["daily_spend"]) == 6.5
    assert (await r.live.plan(rule=WINDOW))["operation"]["status"] == "preview"
    assert not r.live.remote.writes
