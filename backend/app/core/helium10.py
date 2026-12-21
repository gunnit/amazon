"""Helium 10 client for third-party product metrics.

Helium 10's documented programmatic surface is its MCP server
(https://mcp.helium10.com/mcp, JSON-RPC over HTTP). This module speaks that
protocol directly and exposes a small fill-only API: it populates snapshot
fields the connected account's SP-API structurally cannot return for
non-owned ASINs (rating, review count, sales estimates, fallback price).

It also reads Market Tracker 360 (MT360) markets for the prospect deck
(``list_markets`` / ``market_products``).

Auth (verified live 2026-11-17): the server is OAuth 2.1 only. A one-time
browser approval (``scripts/connect_helium10.py``) registers a public client
and yields a refresh token; access tokens live ~18 minutes. Configure
``HELIUM10_CLIENT_ID`` + ``HELIUM10_REFRESH_TOKEN`` and this client renews the
access token itself. ``HELIUM10_API_KEY`` (a pasted access token) still works
but expires within the hour. On a failed renewal or a repeated 401/403 the
client trips a circuit breaker and the platform falls back to Amazon-only data.

Amazon data always wins: fills only touch fields that are still ``None``, and
every filled field is recorded in the snapshot's ``helium10_fields``
provenance list because Helium 10 values are modeled estimates refreshed
~daily, not live marketplace data. Automatic Market Research gap filling requires
``HELIUM10_MARKET_RESEARCH_FILL``. Users may also request a single lookup for
their selected ASIN, including a product in their own catalog.
"""

import json
import logging
import math
import re
import threading
import time
from functools import lru_cache
from uuid import UUID
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

DEFAULT_MCP_URL = "https://mcp.helium10.com/mcp"
DEFAULT_TOKEN_URL = "https://members.helium10.com/authhub/api/scenarios/mcp/oauth2/token"
CACHE_TTL_SECONDS = 24 * 3600  # matches Helium 10's ~daily refresh
AUTH_FAILURE_BACKOFF_SECONDS = 3600
TOKEN_REFRESH_MARGIN_SECONDS = 60
# The connected account's quota is 1,000 tool calls a month (get_mcp_usage_info,
# 2026-11); cap uncached lookups per market search so one request can't burn it.
MARKET_SEARCH_CALL_CAP = 10
# Never turn a truncated sample into a whole-market revenue denominator.
MT360_PAGE_SIZE = 100
MT360_MAX_PAGES = 25

# Snapshot fields this integration is allowed to fill, with the payload key
# variants Helium 10 may use for each. Keys are matched *normalized* (lowercase,
# non-alphanumerics stripped), so one entry covers snake_case, camelCase, and
# "Title Case" spellings of the same field.
#
# get_listing_details returned data.seed_data with reviews_rating, review_count,
# price, monthly_revenue and monthly_sales on Amazon.it in December 2026.
# Legacy spellings are still accepted for earlier cached results.
_FIELD_KEYS = {
    "rating": ("reviewsrating", "rating", "averagerating", "reviewrating", "stars"),
    "review_count": (
        "reviewcount", "reviewscount", "ratingstotal", "numberofreviews", "reviews",
    ),
    "price": ("price", "currentprice", "buyboxprice"),
    "estimated_monthly_sales": (
        "estimatedmonthlysales", "monthlysales", "salesestimate",
        "estimatedsales", "monthlyunits", "asinsales",
    ),
    "estimated_revenue": (
        "estimatedrevenue", "monthlyrevenue", "revenueestimate",
        "asinrevenue", "revenue",
    ),
    "bsr": ("bsr", "bestsellerrank", "bestsellersrank", "salesrank"),
}

_INT_FIELDS = {"review_count", "estimated_monthly_sales", "bsr"}


class Helium10Error(Exception):
    pass


class IncompleteMarketError(Helium10Error):
    """The provider did not return every row in the selected market."""


class _MarketPageMismatch(IncompleteMarketError):
    """Keep observations for validating one independent, differently sorted read."""

    def __init__(self, rows: list[dict], expected: int, pages: int):
        super().__init__(f"Helium 10 returned {len(rows)} of {expected} market products")
        self.rows = rows
        self.expected = expected
        self.pages = pages


class PartialMarketRows(_MarketPageMismatch):
    """All declared pages arrived, but the provider omitted some products."""


class _OverlappingMarketPages(_MarketPageMismatch):
    """Overlapping pages are never usable as a partial product report."""


def _consistent_product(row: dict, original: Optional[dict]) -> bool:
    if original is not None and row.get("brand") != original.get("brand"):
        return False
    try:
        for key in ("totalSales", "totalRevenue"):
            value = float(row[key])
            if isinstance(row[key], bool) or not math.isfinite(value) or value < 0:
                return False
            if original is not None and (
                isinstance(original[key], bool) or float(original[key]) < 0
                or not math.isclose(value, float(original[key]), rel_tol=1e-12, abs_tol=1e-8)
            ):
                return False
    except (KeyError, ValueError, TypeError, OverflowError):
        return False
    return True


def _same_market_rows(short: _MarketPageMismatch, alternate: list[dict]) -> bool:
    """Only trust a complete second result that confirms every known product."""
    known = {row["asin"].strip().upper(): row for row in short.rows}
    if len(alternate) != short.expected:
        return False
    for row in alternate:
        if not _consistent_product(row, known.pop(row["asin"].strip().upper(), None)):
            return False
    return not known


class Helium10QuotaError(Helium10Error):
    """A temporary rate or subscription limit. Reconnecting cannot resolve it."""


def _positive_id(raw):
    value = str(raw).strip()
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,15}", value) else None


def _has_more(data, page) -> bool:
    last = _positive_id(data.get("last_page"))
    return str(data.get("has_more")).lower() in {"1", "true"} or (last is not None and page < last)


class Helium10Client:
    """Minimal MCP (streamable HTTP) client for the Helium 10 server."""

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        timeout: float = 30.0,
        *,
        client_id: Optional[str] = None,
        refresh_token: Optional[str] = None,
        token_url: str = DEFAULT_TOKEN_URL,
        persist_refresh_token: bool = False,
        grant_id: Optional[str] = None,
    ):
        self.base_url = base_url
        self.api_key = api_key
        self.timeout = timeout
        self.client_id = client_id
        self.refresh_token = refresh_token
        self._configured_refresh_token = refresh_token
        self._persist_refresh_token = persist_refresh_token
        self._grant_id = grant_id
        self.token_url = token_url
        self._access_token: Optional[str] = None
        self._access_expires_at = 0.0
        self._session_id: Optional[str] = None
        self._request_id = 0
        self._lock = threading.Lock()
        self._market_lock = threading.Lock()
        self._market_cache = {}
        self._cache: Dict[tuple, tuple] = {}  # ponytail: in-process cache; move to a DB table if quota gets tight
        self._disabled_until = 0.0

    @property
    def available(self) -> bool:
        return time.time() >= self._disabled_until

    # -- auth ----------------------------------------------------------

    @property
    def _can_refresh(self) -> bool:
        return bool(self.client_id and (self.refresh_token or self._grant_id))

    def _exchange_refresh_token(self, refresh_token: str) -> dict:
        """Swap the refresh token for a fresh access token (public client, no secret)."""
        response = httpx.post(
            self.token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "resource": DEFAULT_MCP_URL,
            },
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            if response.status_code not in (400, 401, 403):
                response.raise_for_status()
            self._disabled_until = time.time() + AUTH_FAILURE_BACKOFF_SECONDS
            raise Helium10Error(
                f"Helium 10 token renewal failed ({response.status_code}); reconnect with "
                f"scripts/connect_helium10.py. Disabled for {AUTH_FAILURE_BACKOFF_SECONDS // 60} minutes"
            )
        return response.json()

    def _refresh_access_token(self) -> None:
        if self._persist_refresh_token:
            from app.core.helium10_grants import renew_grant

            payload = renew_grant(self.client_id, self._configured_refresh_token, self._exchange_refresh_token, self._grant_id)
        else:
            payload = self._exchange_refresh_token(self.refresh_token)
        self._access_token = payload["access_token"]
        self._access_expires_at = time.time() + float(payload.get("expires_in") or 600)
        rotated = payload.get("refresh_token")
        if rotated:
            self.refresh_token = rotated

    def _bearer(self) -> str:
        if self._can_refresh:
            if not self._access_token or time.time() >= self._access_expires_at - TOKEN_REFRESH_MARGIN_SECONDS:
                self._refresh_access_token()
            return self._access_token or ""
        return self.api_key or ""

    # -- transport -----------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._bearer()}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(self, payload: dict) -> httpx.Response:
        response = httpx.post(
            self.base_url,
            json=payload,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status_code == 401 and self._can_refresh:
            # Access token revoked or expired early: renew once and retry.
            self._access_token = None
            response = httpx.post(
                self.base_url,
                json=payload,
                headers=self._headers(),
                timeout=self.timeout,
            )
        if response.status_code in (401, 403):
            self._disabled_until = time.time() + AUTH_FAILURE_BACKOFF_SECONDS
            raise Helium10Error(
                f"Helium 10 auth failed ({response.status_code}); "
                f"disabled for {AUTH_FAILURE_BACKOFF_SECONDS // 60} minutes"
            )
        if response.status_code == 429:
            raise Helium10QuotaError("Helium 10 request limit reached")
        return response

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    @staticmethod
    def _parse_rpc_response(response: httpx.Response, request_id: int) -> dict:
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            message = None
            for line in response.text.splitlines():
                if not line.startswith("data:"):
                    continue
                try:
                    candidate = json.loads(line[5:].strip())
                except (ValueError, TypeError):
                    continue
                if isinstance(candidate, dict) and candidate.get("id") == request_id:
                    message = candidate
            if message is None:
                raise Helium10Error("No JSON-RPC response in event stream")
            return message
        return response.json()

    def _rpc(self, method: str, params: dict) -> dict:
        request_id = self._next_id()
        response = self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )
        response.raise_for_status()
        message = self._parse_rpc_response(response, request_id)
        if message.get("error"):
            if re.search(r"quota|rate.?limit|limit exceeded", str(message["error"]), flags=re.I):
                raise Helium10QuotaError("Helium 10 request limit reached")
            raise Helium10Error(f"{method} failed")
        return message.get("result") or {}

    def _ensure_session(self) -> None:
        if self._session_id is not None:
            return
        request_id = self._next_id()
        response = self._post(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "inthezon", "version": "1.0"},
                },
            }
        )
        response.raise_for_status()
        self._session_id = response.headers.get("mcp-session-id") or response.headers.get("Mcp-Session-Id")
        message = self._parse_rpc_response(response, request_id)
        if message.get("error"):
            self._session_id = None
            raise Helium10Error("Helium 10 initialization failed")
        # Fire-and-forget per MCP spec; some servers require it before tools/call.
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            pass

    # -- tools ---------------------------------------------------------

    def call_tool(self, name: str, arguments: dict) -> Any:
        """Call an MCP tool and return its decoded result payload."""
        if not self.available:
            raise Helium10Error("Helium 10 temporarily disabled after auth failure")
        with self._lock:
            if not self.available:
                raise Helium10Error("Helium 10 temporarily disabled after auth failure")
            self._ensure_session()
            params = {"name": name, "arguments": arguments}
            try:
                result = self._rpc("tools/call", params)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404 or self._session_id is None:
                    raise
                # A server-side session can expire while our OAuth grant is valid.
                self._session_id = None
                self._ensure_session()
                result = self._rpc("tools/call", params)
        if result.get("isError"):
            if re.search(r"quota|rate.?limit|limit exceeded", str(result), flags=re.I):
                raise Helium10QuotaError("Helium 10 request limit reached")
            raise Helium10Error(f"Helium 10 rejected the {name} request")
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text") or ""
                try:
                    return json.loads(text)
                except (ValueError, TypeError):
                    return text
        return result

    def get_listing_details(self, asin: str, marketplace: str, *, strict: bool = False) -> Optional[Any]:
        """One cached listing. Explicit requests can opt into provider errors."""
        key = ("get_listing_details", asin.upper(), marketplace.upper())
        cached = self._cache.get(key)
        now = time.time()
        if cached and cached[0] > now:
            return cached[1]
        try:
            payload = self.call_tool(
                "get_listing_details",
                {"asin": asin.upper(), "marketplace": marketplace.upper()},
            )
            if isinstance(payload, dict) and payload.get("error"):
                self._data(payload, "get_listing_details")
            if strict and not isinstance(payload, dict):
                raise Helium10Error("Invalid Helium 10 listing")
        except Exception as exc:
            if strict:
                raise
            logger.warning("Helium 10 listing lookup failed (%s)", type(exc).__name__)
            return None
        self._cache[key] = (now + CACHE_TTL_SECONDS, payload)
        return payload

    def has_cached(self, asin: str, marketplace: str) -> bool:
        key = ("get_listing_details", asin.upper(), marketplace.upper())
        cached = self._cache.get(key)
        return bool(cached and cached[0] > time.time())

    # -- Market Tracker 360 --------------------------------------------

    @staticmethod
    def _data(payload: Any, tool: str) -> Any:
        if not isinstance(payload, dict):
            raise Helium10Error(f"{tool} returned an unexpected payload")
        if payload.get("error"):
            message = str(payload["error"])
            if re.search(r"quota|rate.?limit|limit exceeded", message, flags=re.I):
                raise Helium10QuotaError("Helium 10 request limit reached")
            reason = "Wrong Params" if "Wrong Params" in message else "provider unavailable"
            raise Helium10Error(f"{tool} failed: {reason}")
        return payload.get("data")

    def list_markets(self) -> List[dict]:
        """The account's MT360 markets (id, name, marketplace, type, products)."""
        markets = {}
        for page in range(1, 11):
            params = {"per_page": 100}
            if page > 1:
                params["page"] = page
            data = self._data(self.call_tool("list_user_markets", params), "list_user_markets")
            rows = data.get("data") if isinstance(data, dict) else data
            if rows is None and data is None and page == 1:  # no MT360 markets
                return []
            if not isinstance(rows, list):
                raise Helium10Error("Invalid Helium 10 market list")
            before = len(markets)
            for row in rows:
                mid = _positive_id(row.get("id")) if isinstance(row, dict) else None
                if mid:
                    markets[mid] = {**row, "id": mid}
            if (rows or page > 1) and len(markets) == before:
                raise Helium10Error("Invalid or repeated Helium 10 market list")
            if not isinstance(data, dict) or not _has_more(data, page):
                return list(markets.values())
        raise IncompleteMarketError("Helium 10 market list exceeds the pagination limit")

    def market_products(
        self,
        market_id: int,
        date_from: str,
        date_to: str,
        *,
        parent_data_mode: bool = False,
        max_pages: int = MT360_MAX_PAGES,
    ) -> List[dict]:
        """Every product row of an MT360 market for one date range.

        Rows carry ``totalRevenue`` and ``totalSales`` (units) for the range,
        already scaled to currency for non-Japan markets. Pages are sorted by
        revenue; ``has_more`` and ``last_page`` disagree on some ranges, so both
        are honoured and an empty page always stops.
        """
        key = (int(market_id), date_from, date_to, parent_data_mode)
        with self._market_lock:
            cached = self._market_cache.get(key)
            if cached and time.monotonic() < cached[0]:
                return cached[1]
            limit = min(max_pages, MT360_MAX_PAGES)
            try:
                rows = self._market_pages(*key, limit)
            except _MarketPageMismatch as short:
                # Sorting by revenue can hide zero-sales ASINs or move
                # products with tied values across page boundaries.
                # Keep the original overall call cap across both attempts.
                remaining = limit - short.pages
                if remaining < math.ceil(short.expected / MT360_PAGE_SIZE):
                    raise
                try:
                    alternate = self._market_pages(*key, remaining, sort="-createdAt", expected=short.expected)
                except _MarketPageMismatch:
                    raise short from None
                if not _same_market_rows(short, alternate):
                    raise
                rows = sorted(alternate, key=lambda row: -float(row["totalRevenue"]))
            if rows:
                # Cache complete ranges only, per authorized client, for repeated
                # views or analysis of multiple brands in the same market.
                if len(self._market_cache) >= 4:
                    self._market_cache.pop(next(iter(self._market_cache)))
                self._market_cache[key] = (time.monotonic() + 1800, rows)
            return rows

    def _market_pages(self, market_id, date_from, date_to, parent_data_mode, max_pages, *, sort=None, expected=0):
        rows = {}
        for page in range(1, max_pages + 1):
            data = self._data(
                self.call_tool(
                    "get_market_products",
                    {
                        "market_id": int(market_id),
                        "date_from": date_from,
                        "date_to": date_to,
                        "page": page,
                        "per_page": MT360_PAGE_SIZE,
                        "parent_data_mode": 1 if parent_data_mode else 0,
                        **({"sort": sort} if sort else {}),
                    },
                ),
                "get_market_products",
            )
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise IncompleteMarketError("Invalid Helium 10 product page")
            batch = data["data"]
            total = _positive_id(data.get("total"))
            if expected and total != expected:
                raise IncompleteMarketError("Helium 10 market product count changed during pagination")
            expected = total or 0
            seen_on_page = set()
            overlap = False
            for item in batch:
                asin = str(item.get("asin") or "").strip().upper() if isinstance(item, dict) else ""
                if not re.fullmatch(r"[A-Z0-9]{10}", asin) or asin in seen_on_page:
                    raise IncompleteMarketError("Missing or repeated ASIN in Helium 10 pages")
                seen_on_page.add(asin)
                if asin in rows:
                    if not expected or not _consistent_product(item, rows[asin]):
                        raise IncompleteMarketError("Inconsistent Helium 10 product across pages")
                    overlap = True
                    continue
                rows[asin] = item
            if expected and len(rows) > expected:
                raise IncompleteMarketError("Helium 10 market product count changed during pagination")
            if overlap:
                # Never merge two incomplete reads. Verify the entire batch,
                # including products following the first repeated ASIN.
                raise _OverlappingMarketPages(list(rows.values()), expected, page)
            # Only explicit end-of-pagination with a short count is usable
            # for a limited, product-only export. Never cache it as a market.
            if (batch and 0 < len(rows) < expected
                    and page == _positive_id(data.get("last_page"))
                    and str(data.get("has_more")).lower() in {"false", "0"}):
                raise PartialMarketRows(list(rows.values()), expected, page)
            more = _has_more(data, page) or len(rows) < expected
            if not more:
                return list(rows.values())
            if not batch:
                raise IncompleteMarketError("Helium 10 returned an incomplete market")
        raise IncompleteMarketError("Helium 10 market exceeds the pagination limit")


_client: Optional[Helium10Client] = None
_client_lock = threading.Lock()


def is_configured() -> bool:
    return bool(
        (settings.HELIUM10_CLIENT_ID and settings.HELIUM10_REFRESH_TOKEN) or settings.HELIUM10_API_KEY
    )


def get_client() -> Optional[Helium10Client]:
    """Singleton client, or None when no Helium 10 credentials are configured."""
    global _client
    if not is_configured():
        return None
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = Helium10Client(
                    base_url=settings.HELIUM10_API_BASE_URL or DEFAULT_MCP_URL,
                    api_key=settings.HELIUM10_API_KEY,
                    client_id=settings.HELIUM10_CLIENT_ID,
                    refresh_token=settings.HELIUM10_REFRESH_TOKEN,
                    token_url=settings.HELIUM10_TOKEN_URL or DEFAULT_TOKEN_URL,
                    persist_refresh_token=True,
                )
    return _client


@lru_cache(maxsize=64)
def _organization_client(client_id: str, grant_id: str) -> Helium10Client:
    return Helium10Client(DEFAULT_MCP_URL, client_id=client_id, grant_id=grant_id, persist_refresh_token=True)


def get_brand_client(organization_id: UUID) -> Optional[Helium10Client]:
    from app.core.helium10_grants import connection_for

    grant = connection_for(organization_id)
    if grant is not None:
        return _organization_client(grant.client_id, grant.grant_id)
    return get_client()


# -- extraction / fill ----------------------------------------------------


def _normalize_key(key: str) -> str:
    """`Monthly Sales` / `monthly_sales` / `monthlySales` -> `monthlysales`."""
    return "".join(ch for ch in str(key).lower() if ch.isalnum())


def _coerce(field: str, value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().lstrip("$€£").strip()
        # One comma and no dot = European decimal comma; otherwise thousands.
        if field in _INT_FIELDS and re.fullmatch(r"[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            text = text.replace(",", "").replace(".", "")
        elif text.count(",") == 1 and text.count(".") == 0:
            text = text.replace(",", ".")
        else:
            text = text.replace(",", "")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if field in _INT_FIELDS and (not number.is_integer() or number > 2_147_483_647):
        return None
    if field == "rating" and number > 5:
        return None
    return number


def extract_metrics(payload: Any, *, asin: str | None = None, country: str | None = None) -> Dict[str, float]:
    """Pull known metric fields out of an arbitrarily shaped H10 payload.

    Walks nested dicts/lists; the shallowest match per field wins. Returns
    only positive, plausible values — never defaults.
    """
    found: Dict[str, float] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        scalars: Dict[str, Any] = {}
        for key, value in node.items():
            if not isinstance(value, (dict, list)):
                scalars.setdefault(_normalize_key(key), value)
        if asin and "asin" in scalars and str(scalars["asin"]).strip().upper() != asin.strip().upper():
            return
        if country and "marketplace" in scalars and str(scalars["marketplace"]).upper() != country.upper():
            return
        for field, keys in _FIELD_KEYS.items():
            if field in found:
                continue
            for key in keys:
                if key in scalars:
                    value = _coerce(field, scalars[key])
                    if value is not None:
                        found[field] = value
                        break
        for key, value in node.items():
            if _normalize_key(key) in {"related", "competitors", "variations", "children", "reviews"}:
                continue
            if isinstance(value, (dict, list)):
                walk(value)

    if isinstance(payload, dict) and isinstance(payload.get("data"), dict) and "seed_data" in payload["data"]:
        # Variation metrics and sales charts describe other ASINs or periods.
        for node in (payload, payload["data"]):
            if asin and node.get("asin") and str(node["asin"]).strip().upper() != asin.strip().upper():
                return {}
            if country and node.get("marketplace") and str(node["marketplace"]).upper() != country.upper():
                return {}
        walk(payload["data"]["seed_data"])
    else:
        walk(payload)
    return {
        field: int(value) if field in _INT_FIELDS else value
        for field, value in found.items()
    }


def marketplace_code(marketplace: Any) -> str:
    """Country code from an SP-API marketplace object or plain string."""
    if isinstance(marketplace, str):
        return marketplace.upper()
    return str(
        getattr(marketplace, "code", None) or getattr(marketplace, "name", "") or ""
    ).upper()


def fill_snapshot_gaps(snapshot: dict, marketplace: Any, *, organization_id=None, client=None) -> bool:
    """Fill missing snapshot fields from Helium 10. Mutates in place.

    Only fields currently ``None``/absent are touched; filled field names are
    appended to ``snapshot["helium10_fields"]``. Returns True if anything
    was filled. No-op (False) when the integration is not configured.
    """
    if not settings.HELIUM10_MARKET_RESEARCH_FILL:
        return False
    if client is None:
        client = get_brand_client(organization_id) if organization_id else get_client()
    asin = snapshot.get("asin")
    country = marketplace_code(marketplace)
    if client is None or not client.available or not asin or not country:
        return False

    # Helium returns a single numeric BSR without its department or rank scope.
    wanted = [f for f in _FIELD_KEYS if f != "bsr" and snapshot.get(f) is None]
    if not wanted:
        return False

    payload = client.get_listing_details(str(asin), country)
    if payload is None:
        return False
    metrics = extract_metrics(payload, asin=str(asin), country=country)

    filled = []
    for field in wanted:
        if metrics.get(field) is not None:
            snapshot[field] = metrics[field]
            filled.append(field)
    if filled:
        snapshot["helium10_fields"] = sorted(
            set(snapshot.get("helium10_fields") or []) | set(filled)
        )
    return bool(filled)


def fill_market_items(items: List[dict], marketplace: Any, *, organization_id=None) -> int:
    """Fill gaps across market-search result rows. Returns rows changed.

    Caps uncached Helium 10 calls at MARKET_SEARCH_CALL_CAP per invocation
    to protect the monthly quota and keep request latency bounded.
    """
    # ponytail: per-ASIN calls capped; switch to a batch tool (compare_listings)
    # once its live schema is verified for amazon.it.
    if not settings.HELIUM10_MARKET_RESEARCH_FILL:
        return 0
    client = get_brand_client(organization_id) if organization_id else get_client()
    country = marketplace_code(marketplace)
    if client is None or not client.available or not country:
        return 0

    changed = 0
    fresh_calls = 0
    for item in items:
        asin = item.get("asin")
        if not asin:
            continue
        if not client.has_cached(str(asin), country):
            if fresh_calls >= MARKET_SEARCH_CALL_CAP:
                continue
            fresh_calls += 1
        if fill_snapshot_gaps(item, country, client=client):
            changed += 1
    return changed
