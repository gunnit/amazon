"""Organization-admin OAuth approval for Helium 10 Market Tracker 360."""
import base64
import hashlib
import json
import secrets
from urllib.parse import urlencode
from uuid import UUID

from cryptography.fernet import InvalidToken
import httpx

from app.config import settings
from app.core.helium10 import DEFAULT_MCP_URL, DEFAULT_TOKEN_URL
from app.core.helium10_grants import save_connection
from app.core.security import get_fernet


_BASE = DEFAULT_TOKEN_URL.removesuffix("/oauth2/token")
_STATE_TTL = 15 * 60


class InvalidApproval(Exception):
    pass


def begin(user_id: UUID, org_id: UUID) -> str:
    redirect = f"{settings.APP_FRONTEND_URL.rstrip('/')}/brand-analysis"
    response = httpx.post(f"{_BASE}/connect/register", json={
        "client_name": "Inthezon Brand Analysis",
        "grant_types": ["authorization_code", "refresh_token"],
        "redirect_uris": [redirect], "response_types": ["code"],
        "token_endpoint_auth_method": "none", "scope": "mcp:tools",
    }, timeout=20)
    response.raise_for_status()
    client_id = response.json()["client_id"]
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = get_fernet().encrypt(json.dumps({
        "purpose": "helium10-connect", "user": str(user_id), "org": str(org_id),
        "client": client_id, "verifier": verifier, "redirect": redirect,
    }).encode()).decode()
    return f"{_BASE}/oauth2/authorize?" + urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect,
        "scope": "mcp:tools", "resource": DEFAULT_MCP_URL, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })


def complete(user_id: UUID, org_id: UUID, state: str, code: str) -> None:
    try:
        approval = json.loads(get_fernet().decrypt(state.encode(), ttl=_STATE_TTL))
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise InvalidApproval from exc
    if not isinstance(approval, dict) or (
        approval.get("purpose"), approval.get("user"), approval.get("org")
    ) != ("helium10-connect", str(user_id), str(org_id)):
        raise InvalidApproval
    response = httpx.post(DEFAULT_TOKEN_URL, data={
        "grant_type": "authorization_code", "code": code, "client_id": approval["client"],
        "redirect_uri": approval["redirect"], "code_verifier": approval["verifier"],
        "resource": DEFAULT_MCP_URL,
    }, timeout=20)
    response.raise_for_status()
    token = response.json().get("refresh_token")
    if not isinstance(token, str) or not token:
        raise InvalidApproval
    save_connection(org_id, approval["client"], token)
