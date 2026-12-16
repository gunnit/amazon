"""One run of the independent collector. Accepts no reports from the operator."""
import asyncio
from base64 import b64encode
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import httpx
from pydantic import SecretStr

from app.services.ads_automation.intake import validate_export
from app.services.ads_automation.live_authority import Input, MAX_AGE, require
from . import sources
from .config import Config, check_environment, locked_state, protected, read_private, unique


class Session(Input):
    access_token: SecretStr
    refresh_token: SecretStr
    token_type: str = "bearer"


def _app(config):
    return httpx.AsyncClient(base_url=config.api_origin, trust_env=False, follow_redirects=False, timeout=15)


def _body(response):
    require(response.status_code == 200 and not response.is_redirect)
    return json.loads(response.content, object_pairs_hook=unique)


def _persist(path, session):
    data = dict(access_token=session.access_token.get_secret_value(),
                refresh_token=session.refresh_token.get_secret_value(), token_type="bearer")
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as fresh:
        json.dump(data, fresh)
        fresh.flush()
        os.fsync(fresh.fileno())
    os.replace(fresh.name, path)


async def _authenticate(api, config):
    # The administrator provisions an application session separately. Renew
    # only a rejected read and never retry an evidence submission automatically.
    path = config.state_dir / "session.json"
    session = Session.model_validate(read_private(path))
    for attempt in range(2):
        token = session.access_token.get_secret_value()
        require(session.token_type.lower() == "bearer" and token)
        api.headers["Authorization"] = f"Bearer {token}"
        response = await api.get("/api/v1/auth/me")
        if response.status_code != 401 or attempt:
            require(_body(response)["id"] == str(config.grant.user_id))
            return
        del api.headers["Authorization"]
        refresh = session.refresh_token.get_secret_value()
        require(refresh)
        renewed = await api.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
        session = Session.model_validate(_body(renewed))
        require(session.access_token.get_secret_value() and session.refresh_token.get_secret_value())
        _persist(path, session)


def _scope(data, grant):
    require(data["account_id"] == str(grant.account_id) and data["campaign_id"] == grant.campaign_id
            and data["profile_id"] == grant.profile_id and data["timezone"] == grant.timezone)
    return datetime.fromisoformat(data["evidence_at"]) if data["evidence_at"] else None


async def run(path: Path):
    check_environment()
    config = Config.model_validate(read_private(path))
    g = config.grant
    require(g.expires > sources.clock())
    key = load_pem_private_key(protected(config.signing_key_file).read_bytes(), password=None)
    require(isinstance(key, Ed25519PrivateKey)
            and b64encode(key.public_key().public_bytes_raw()).decode() == g.collector_public_key)
    endpoint = f"/api/v1/ads-execution/{g.account_id}/{g.campaign_id}"
    with locked_state(config.state_dir):
        async with _app(config) as api:
            await _authenticate(api, config)
            previous = _scope(_body(await api.get(endpoint)), g)
            data = await asyncio.to_thread(sources.collect, config)
            check_environment()
            now = sources.clock()
            stamp = data.export.bundle.state_at
            require(previous is None or stamp > previous)
            require(now < g.expires and timedelta(0) <= now - stamp <= MAX_AGE)
            validate_export(data.export, now)
            raw = data.model_dump_json(exclude_none=True).encode()
            require(len(raw) <= 5 * 1024 * 1024)
            signature = b64encode(key.sign(raw)).decode()
            sent = await api.post(endpoint + "/evidence", content=raw, headers={
                "Content-Type": "application/json", "X-Ads-Signature": signature,
            })
            require(_scope(_body(sent), g) == stamp)
