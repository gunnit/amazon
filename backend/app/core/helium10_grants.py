"""Coordinate refresh-token rotation for the shared service OAuth grant."""
from collections.abc import Callable
from functools import lru_cache
import hashlib
import secrets
from uuid import UUID

from sqlalchemy import create_engine, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.config import settings
from app.core.security import get_fernet
from app.models.helium10 import Helium10RefreshGrant


@lru_cache(maxsize=1)
def _engine(database_url: str):
    url = make_url(database_url)
    if url.get_backend_name() in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg2")
    return create_engine(url, poolclass=NullPool, hide_parameters=True)


def save_connection(organization_id: UUID, client_id: str, refresh_token: str) -> None:
    table = Helium10RefreshGrant.__table__
    values = {
        "grant_id": secrets.token_hex(32),
        "client_id": client_id,
        "token_encrypted": get_fernet().encrypt(refresh_token.encode()).decode(),
    }
    replace = insert(table).values(organization_id=organization_id, **values).on_conflict_do_update(
        index_elements=[table.c.organization_id], set_=values,
    )
    with _engine(settings.DATABASE_URL).begin() as connection:
        connection.execute(replace)


def connection_for(organization_id: UUID):
    table = Helium10RefreshGrant.__table__
    query = select(table.c.client_id, table.c.grant_id).where(table.c.organization_id == organization_id)
    with _engine(settings.DATABASE_URL).connect() as connection:
        return connection.execute(query).one_or_none()


def renew_grant(client_id: str, seed: str | None, exchange: Callable[[str], dict], grant_id: str | None) -> dict:
    # A new owner approval replaces the configured seed. It must take precedence
    # over any previously rotated credential, even if the client ID is reused.
    cipher = get_fernet()
    table = Helium10RefreshGrant.__table__
    with _engine(settings.DATABASE_URL).begin() as connection:
        if grant_id is None:
            grant_id = hashlib.sha256(f"{client_id}\0{seed}".encode()).hexdigest()
            connection.execute(insert(table).values(grant_id=grant_id).on_conflict_do_nothing())
        # A rolling deploy can overlap two processes. Serialize each exchange
        # so the second process always renews the token the first one committed.
        match = table.c.grant_id == grant_id
        locked_grant = select(table.c.token_encrypted).where(match).with_for_update()
        encrypted = connection.execute(locked_grant).scalar_one()
        token = cipher.decrypt(encrypted.encode()).decode() if encrypted else seed
        payload = exchange(token)
        rotated = payload.get("refresh_token")
        if rotated and rotated != token:
            ciphertext = cipher.encrypt(rotated.encode()).decode()
            connection.execute(update(table).where(match).values(token_encrypted=ciphertext))
    return payload
