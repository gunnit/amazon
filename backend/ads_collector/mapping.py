"""Read exact, case-sensitive SKU identities for an authorized EU seller.

https://developer-docs.amazon/sp-api/reference/searchlistingsitems
https://developer-docs.amazon/sp-api/docs/connecting-to-the-selling-partner-api
"""
from datetime import UTC, datetime
from http.client import HTTPException, HTTPSConnection
import json
import re
import time
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

# Same six EUR marketplaces as the Ads provider. The collector has no app environment.
_MARKETS = {"APJ6JRA9NG5V4", "A1PA6795UKMFR9", "A13V1IB3VIYZZH",
            "A1RKKUPIHCS9HS", "A1805IZSGTT6HS", "AMEN7PMS3EDWL"}
_FAILURE = "Impossibile verificare gli SKU del venditore su Amazon."


class SellerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    seller_id: str = Field(pattern=r"^[A-Z0-9]{1,50}$")
    marketplace_id: str
    lwa_app_id: SecretStr
    lwa_client_secret: SecretStr
    refresh_token: SecretStr

    @field_validator("lwa_app_id", "lwa_client_secret", "refresh_token")
    @classmethod
    def valid_secret(cls, value: SecretStr) -> SecretStr:
        if not re.fullmatch(r"[!-~]+", value.get_secret_value()):
            raise ValueError("Credenziale SP-API non valida.")
        return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(_FAILURE)
    return result


def _request(host, path, headers, body=None):
    # The app SDK can override a marketplace via environment, follow redirects and
    # reuse cached credentials. Keep this isolated worker stateless and URL-log free.
    conn = HTTPSConnection(host, timeout=10)
    try:
        conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(_FAILURE)
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError(_FAILURE)
        data = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(data, dict) or "errors" in data or "error" in data:
            raise ValueError(_FAILURE)
        return data
    finally:
        conn.close()


def _token(config: SellerSettings) -> str:
    auth = _request(
        "api.amazon.com", "/auth/o2/token",
        {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        urlencode({
            "grant_type": "refresh_token",
            "refresh_token": config.refresh_token.get_secret_value(),
            "client_id": config.lwa_app_id.get_secret_value(),
            "client_secret": config.lwa_client_secret.get_secret_value(),
        }),
    )
    token = auth.get("access_token")
    if (auth.get("token_type") != "bearer" or not isinstance(token, str)
            or not re.fullmatch(r"[!-~]{1,2048}", token)):
        raise ValueError(_FAILURE)
    return token


def _resolve(config, batch, token):
    # One page per batch. Leave commas as CSV delimiters, never part of a SKU.
    query = urlencode({
        "marketplaceIds": config.marketplace_id, "includedData": "summaries",
        "identifiersType": "SKU", "identifiers": ",".join(batch), "pageSize": 20,
    }, safe=",", quote_via=quote)
    data = _request(
        "sellingpartnerapi-eu.amazon.com",
        f"/listings/2021-08-01/items/{config.seller_id}?{query}",
        {"x-amz-access-token": token, "x-amz-date": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
         "User-Agent": "InthezonAdsCollector/1.0 (Language=Python)"},
    )
    items = data.get("items")
    if (type(data.get("numberOfResults")) is not int or data["numberOfResults"] != len(batch)
            or not isinstance(items, list) or len(items) != len(batch)
            or data.get("pagination", {}) != {}):
        raise ValueError(_FAILURE)
    result = {}
    for item in items:
        sku = item["sku"]
        summaries = item["summaries"]
        if (sku not in batch or sku in result or not isinstance(summaries, list)
                or len(summaries) != 1 or summaries[0]["marketplaceId"] != config.marketplace_id):
            raise ValueError(_FAILURE)
        asin = summaries[0]["asin"]
        if not isinstance(asin, str) or not re.fullmatch(r"[A-Z0-9]{10}", asin):
            raise ValueError(_FAILURE)
        result[sku] = asin
    return result


def lookup(config: SellerSettings, marketplace_id: str, skus: set[str]) -> dict[str, str]:
    """The caller binds seller_id to the Ads profile before requesting enabled SKUs."""
    if (not isinstance(config, SellerSettings) or config.marketplace_id != marketplace_id
            or marketplace_id not in _MARKETS or not isinstance(skus, set) or not 1 <= len(skus) <= 500
            or any(not isinstance(s, str) or not s.strip() or not s.isprintable()
                   or len(s) > 100 or "," in s for s in skus)):
        raise ValueError(_FAILURE)
    ordered = sorted(skus)
    try:
        token = _token(config)
        result = {}
        for start in range(0, len(ordered), 20):
            if start:
                time.sleep(0.2)  # searchListingsItems defaults to 5 requests/second.
            result.update(_resolve(config, ordered[start:start + 20], token))
        return result
    except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
        # Never pass URLs, raw provider errors or token responses to caller logs.
        raise ValueError(_FAILURE) from None
