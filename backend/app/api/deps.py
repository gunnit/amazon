"""API dependencies."""
import logging
import time
from datetime import datetime, timezone
from typing import Optional, Annotated
from uuid import UUID
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, func
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db.session import get_db
from app.core.security import decode_token
from app.models.user import RevokedToken, User, Organization, OrganizationMember, UserRole

logger = logging.getLogger(__name__)

security = HTTPBearer()

# Lazily-initialized sync Redis client shared by the rate limiter and the
# token blacklist. None means "unavailable"; callers must degrade gracefully.
_redis_client = None
_redis_init_done = False


def _get_redis():
    """Return a shared Redis client, or None if it cannot be reached.

    Connection errors are swallowed and cached so we don't retry on every
    request when Redis is down — the dependent features degrade open.
    """
    global _redis_client, _redis_init_done
    if _redis_init_done:
        return _redis_client
    _redis_init_done = True
    if not settings.REDIS_URL:
        return None
    try:
        import redis

        client = redis.from_url(
            settings.REDIS_URL,
            socket_timeout=1.0,
            socket_connect_timeout=1.0,
        )
        client.ping()
        _redis_client = client
    except Exception:
        logger.warning("Redis unavailable; using local limits and database revocations")
        _redis_client = None
    return _redis_client


def is_token_revoked(jti: str) -> bool:
    """Honor revocations issued by previous releases during the transition."""
    if not jti:
        return False
    client = _get_redis()
    if client is None:
        return False
    try:
        return bool(client.exists(f"jwt:revoked:{jti}"))
    except Exception:
        logger.warning("Legacy Redis check failed; using database revocations", exc_info=True)
        return False


async def revoke_token(db: AsyncSession, jti: str, exp: int) -> bool:
    """Atomically consume an identifier. A concurrent redemption cannot also win."""
    if not jti or not exp:
        return False
    await db.execute(delete(RevokedToken).where(RevokedToken.expires_at <= func.now()))
    claimed = await db.scalar(
        insert(RevokedToken)
        .values(jti=jti, expires_at=datetime.fromtimestamp(exp, tz=timezone.utc))
        .on_conflict_do_nothing(index_elements=["jti"])
        .returning(RevokedToken.jti)
    )
    return claimed is not None


# Number of proxies we control between the internet and this process. Render
# puts exactly one in front of the web service. Each proxy APPENDS the address
# it received the connection from, so with N trusted hops the real client is
# the Nth entry from the right — everything to its left is caller-supplied and
# forgeable. Taking the leftmost entry (CWE-348) let anyone reset their own
# rate-limit bucket with a header. Raise this if another proxy is added in
# front (Cloudflare, a WAF).
TRUSTED_PROXY_HOPS = 1


def client_ip(request: Request) -> str:
    """The client address as seen by the closest proxy we trust."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if len(hops) >= TRUSTED_PROXY_HOPS:
            return hops[-TRUSTED_PROXY_HOPS]
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """Fixed-window per-client rate limiter.

    Used as a FastAPI dependency on sensitive endpoints. Counts in Redis when
    available; otherwise falls back to an in-process counter so the limit
    still holds on deployments without Redis. The fallback is per-process,
    which is fine for a single-instance API.
    """

    def __init__(self, max_requests: int, window_seconds: int = 60, scope: str = "default"):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.scope = scope
        self._local: dict[str, tuple[float, int]] = {}

    def _client_key(self, request: Request) -> str:
        return f"ratelimit:{self.scope}:{client_ip(request)}"

    async def hit(self, key: str) -> None:
        """Count one event against an arbitrary key and enforce the limit.

        Lets a caller rate-limit on something other than the client IP — the
        account being logged into, for instance, which an attacker cannot
        rotate the way they can rotate a source address.
        """
        await self._enforce(f"ratelimit:{self.scope}:{key}")

    def _local_incr(self, key: str) -> int:
        now = time.monotonic()
        start, count = self._local.get(key, (now, 0))
        if now - start >= self.window_seconds:
            start, count = now, 0
        count += 1
        self._local[key] = (start, count)
        if len(self._local) > 10_000:
            cutoff = now - self.window_seconds
            self._local = {k: v for k, v in self._local.items() if v[0] > cutoff}
        return count

    async def __call__(self, request: Request) -> None:
        await self._enforce(self._client_key(request))

    async def _enforce(self, key: str) -> None:
        client = _get_redis()
        if client is None:
            count = self._local_incr(key)
        else:
            try:
                count = client.incr(key)
                if count == 1:
                    client.expire(key, self.window_seconds)
            except Exception:
                logger.warning("Redis rate limit check failed; using local counter", exc_info=True)
                count = self._local_incr(key)
        if count > self.max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please try again later.",
            )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Get the current authenticated user."""
    token = credentials.credentials
    payload = decode_token(token)

    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if payload.get("type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if is_token_revoked(payload.get("jti")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    if not user_id or not payload.get("jti") or not payload.get("exp"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
            headers={"WWW-Authenticate": "Bearer"},
        )

    revoked = select(RevokedToken.jti).where(RevokedToken.jti == payload["jti"]).exists()
    result = await db.execute(select(User).where(User.id == UUID(user_id), ~revoked))
    user = result.scalar_one_or_none()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User unavailable or token revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is inactive",
        )

    return user


async def get_current_active_superuser(
    current_user: User = Depends(get_current_user),
) -> User:
    """Get current user if they are a superuser."""
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions",
        )
    return current_user


async def get_user_organization(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Organization:
    """Get the user's organization."""
    result = await db.execute(
        select(Organization)
        .join(OrganizationMember)
        .where(OrganizationMember.user_id == current_user.id)
    )
    organization = result.scalar_one_or_none()

    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not a member of any organization",
        )

    return organization


async def get_admin_organization(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Organization:
    """Get the user's organization, requiring them to be an admin of it."""
    row = (
        await db.execute(
            select(Organization, OrganizationMember.role)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(OrganizationMember.user_id == current_user.id)
        )
    ).first()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not a member of any organization",
        )

    organization, role = row
    if role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required",
        )

    return organization


# Type aliases for cleaner dependency injection
CurrentUser = Annotated[User, Depends(get_current_user)]
CurrentSuperuser = Annotated[User, Depends(get_current_active_superuser)]
CurrentOrganization = Annotated[Organization, Depends(get_user_organization)]
AdminOrganization = Annotated[Organization, Depends(get_admin_organization)]
DbSession = Annotated[AsyncSession, Depends(get_db)]
