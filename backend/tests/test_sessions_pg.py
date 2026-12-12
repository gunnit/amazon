"""Session rotation and logout on a migrated PostgreSQL instance without a cache."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import deps
from app.api.v1.auth import RefreshRequest, logout, refresh_token
from app.core.security import create_access_token, create_refresh_token, decode_token
from app.models.user import RevokedToken, User

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"),
]


@pytest_asyncio.fixture
async def session_pair(monkeypatch):
    monkeypatch.setattr(deps, "_get_redis", lambda: None)
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    subject = uuid4()
    data = {"sub": str(subject)}
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(data))
    body = RefreshRequest(refresh_token=create_refresh_token(data))
    async with factory() as db:
        db.add(User(id=subject, email=f"{subject}@example.test", hashed_password="unused"))
        await db.commit()
        try:
            yield factory, credentials, body
        finally:
            ids = [decode_token(t)["jti"] for t in (credentials.credentials, body.refresh_token)]
            await db.execute(delete(RevokedToken).where(RevokedToken.jti.in_(ids)))
            await db.execute(delete(User).where(User.id == subject))
            await db.commit()
    await engine.dispose()


async def test_logout_revokes_both_tokens_across_connections(session_pair):
    factory, credentials, body = session_pair
    expired = str(uuid4())
    async with factory() as db:
        user = await deps.get_current_user(credentials, db)
        db.add(RevokedToken(jti=expired, expires_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
        await db.flush()
        await logout(user, db, credentials, body)
    async with factory() as db:
        assert await db.scalar(select(RevokedToken).where(RevokedToken.jti == expired)) is None
        with pytest.raises(HTTPException) as exc:
            await deps.get_current_user(credentials, db)
        assert exc.value.status_code == 401
        with pytest.raises(HTTPException) as exc:
            await refresh_token(db, body)
        assert exc.value.status_code == 401


async def test_logout_ignores_another_owners_refresh_token(session_pair):
    factory, credentials, body = session_pair
    other = create_refresh_token({"sub": str(uuid4())})
    async with factory() as db:
        user = await deps.get_current_user(credentials, db)
        await logout(user, db, credentials, RefreshRequest(refresh_token=other))
        assert await db.get(RevokedToken, decode_token(other)["jti"]) is None
        assert (await refresh_token(db, body)).access_token


async def test_only_one_concurrent_refresh_can_redeem_a_token(session_pair):
    factory, credentials, body = session_pair

    async def redeem():
        async with factory() as db:
            try:
                pair = await refresh_token(db, body)
            except HTTPException as exc:
                return exc.status_code
            assert pair.refresh_token != body.refresh_token
            replacement = HTTPAuthorizationCredentials(scheme="Bearer", credentials=pair.access_token)
            assert (await deps.get_current_user(replacement, db)).id == (
                await deps.get_current_user(credentials, db)
            ).id
            return 200

    assert sorted(await asyncio.gather(redeem(), redeem())) == [200, 401]
