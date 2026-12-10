import hashlib
import base64
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.api import deps
from app.api.v1.brand_analysis import router
from app.config import settings
from app.core import helium10
from app.models.user import UserRole
from app.services.brand_analysis_sources import Helium10MarketDataSource


def test_admin_consent_is_bound_to_user_and_org_and_recovers_its_own_market_list(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'oauth.sqlite').as_posix()}"
    engine = create_engine(database_url)
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        import_module("app.db.migrations.versions.038_helium10_refresh_grants").upgrade()
    engine.dispose()
    monkeypatch.setattr(settings, "DATABASE_URL", database_url)
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "HELIUM10_CLIENT_ID", None)
    monkeypatch.setattr(settings, "HELIUM10_API_KEY", None)
    user, org = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    owner, workspace = user.id, org.id
    app = FastAPI()
    app.include_router(router, prefix="/brand-analysis")
    member = SimpleNamespace(role=UserRole.MEMBER)
    membership = SimpleNamespace(first=lambda: (org, member.role))
    app.dependency_overrides[deps.get_db] = lambda: SimpleNamespace(execute=AsyncMock(return_value=membership))
    app.dependency_overrides[deps.get_user_organization] = lambda: org
    app.dependency_overrides[deps.get_current_user] = lambda: user
    calls = []

    def provider(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/register"):
            result = {"client_id": "workspace-client"}
        elif url.endswith("/token"):
            result = {"access_token": "access", "refresh_token": "renewable-grant"}
        else:
            rpc = kwargs["json"]
            result = {"id": rpc.get("id"), "result": {"structuredContent": {"data": [{"id": 49, "name": "Prospects"}]}}}
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))

    monkeypatch.setattr(helium10.httpx, "post", provider)
    with TestClient(app) as api:
        assert api.post("/brand-analysis/helium10/connect").status_code == 403
        member.role = UserRole.ADMIN
        started = api.post("/brand-analysis/helium10/connect")
        assert started.status_code == 200
        params = parse_qs(urlparse(started.json()["url"]).query)
        assert params["code_challenge_method"] == ["S256"]
        callback = {"state": params["state"][0], "code": "owner-approved-code"}
        other_workspace = uuid4()
        org.id = other_workspace
        assert api.post("/brand-analysis/helium10/connect/complete", json=callback).status_code == 400
        org.id, user.id = workspace, uuid4()
        assert api.post("/brand-analysis/helium10/connect/complete", json=callback).status_code == 400
        assert len(calls) == 1
        user.id = owner
        assert api.post("/brand-analysis/helium10/connect/complete", json=callback).status_code == 200
        exchange = calls[-1][1]["data"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(exchange["code_verifier"].encode()).digest()).decode().rstrip("=")
        assert challenge == params["code_challenge"][0]
        assert exchange["redirect_uri"] == params["redirect_uri"][0]
        assert api.get("/brand-analysis/helium10/markets").json()["markets"][0]["id"] == 49
        source = Helium10MarketDataSource(market_id=49, organization_id=workspace)
        assert source._load_market()["name"] == "Prospects"
        org.id = other_workspace
        assert api.get("/brand-analysis/helium10/markets").json() == {"connected": False, "markets": [], "error": None}
