"""No network or seller credentials: emulate the SP-API HTTPS boundary."""
import json
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

from ads_collector import mapping

IT = "APJ6JRA9NG5V4"
DE = "A1PA6795UKMFR9"
AUTH = {"access_token": "fixture-token", "token_type": "bearer", "expires_in": 3600}
SETTINGS = dict(seller_id="AFIXTURE12345", marketplace_id=IT, lwa_app_id="app-id",
                lwa_client_secret="fixture-secret", refresh_token="fixture-refresh")
CONFIG = mapping.SellerSettings(**SETTINGS)


@pytest.fixture
def wire(monkeypatch):
    calls, responses = [], []
    monkeypatch.setattr(mapping.time, "sleep", Mock())

    class Connection:
        def __init__(self, host, timeout):
            assert timeout == 10
            self.host = host

        def request(self, method, path, body, headers):
            calls.append((self.host, method, path, body, headers))

        def getresponse(self):
            value = responses.pop(0)
            if isinstance(value, Exception):
                raise value
            if isinstance(value, int):
                return Mock(status=value)
            raw = value if isinstance(value, bytes) else json.dumps(value).encode()
            return Mock(status=200, read=Mock(return_value=raw))

        def close(self):
            pass

    monkeypatch.setattr(mapping, "HTTPSConnection", Connection)
    return calls, responses


def item(sku, asin="B012345678", market=IT):
    return {"sku": sku, "summaries": [{"marketplaceId": market, "asin": asin}]}


def page(*items):
    return {"numberOfResults": len(items), "items": list(items)}


def test_only_requested_skus_and_pinned_seller_scope(wire, monkeypatch, caplog):
    calls, responses = wire
    monkeypatch.setenv("SP_API_DEFAULT_MARKETPLACE", "US")
    monkeypatch.setenv("SP_API_REFRESH_TOKEN", "ambient")
    skus = ["A&B #1/?+", "case", "Case", "Occhiali è"]
    responses.extend([AUTH, page(item("case"), item("Case", "B098765432"), item(skus[0]), item(skus[3]))])
    assert mapping.lookup(CONFIG, IT, set(skus)) == {
        skus[0]: "B012345678", "case": "B012345678", "Case": "B098765432", skus[3]: "B012345678",
    }
    auth, read = calls
    assert auth[:3] == ("api.amazon.com", "POST", "/auth/o2/token")
    assert parse_qs(auth[3]) == {"grant_type": ["refresh_token"], "client_id": ["app-id"],
                                 "client_secret": ["fixture-secret"], "refresh_token": ["fixture-refresh"]}
    assert read[:2] == ("sellingpartnerapi-eu.amazon.com", "GET")
    url = urlsplit(read[2])
    assert url.path == "/listings/2021-08-01/items/AFIXTURE12345"
    assert parse_qs(url.query) == {"marketplaceIds": [IT], "identifiersType": ["SKU"],
                                  "identifiers": [",".join(sorted(skus))], "pageSize": ["20"],
                                  "includedData": ["summaries"]}
    assert read[3] is None
    assert read[4]["x-amz-access-token"] == "fixture-token"
    assert "fixture-" not in caplog.text + repr(CONFIG)


def test_batches_twenty_skus_without_silent_truncation(wire):
    calls, responses = wire
    skus = [f"SKU-{i:02}" for i in range(21)]
    responses.extend([AUTH, page(*(item(s) for s in skus[:20])), page(item(skus[-1]))])
    assert set(mapping.lookup(CONFIG, IT, set(skus))) == set(skus)
    assert len(calls) == 3
    assert parse_qs(urlsplit(calls[-1][2]).query)["identifiers"] == ["SKU-20"]


@pytest.mark.parametrize("market,skus", [
    (DE, {"X"}), (IT, {""}), (IT, set()), (IT, {"A,B"}), (IT, {"bad\nsku"}),
    (IT, {None}), (IT, {str(i) for i in range(501)}),
])
def test_bad_request_stops_before_token(wire, market, skus):
    with pytest.raises(ValueError):
        mapping.lookup(CONFIG, market, skus)
    assert not wire[0]


@pytest.mark.parametrize("field,value", [
    ("seller_id", "../unsafe"), ("refresh_token", ""), ("lwa_client_secret", "secret\n"),
    ("lwa_app_id", "  "), ("endpoint", "https://example.test"),
])
def test_invalid_credentials_or_endpoint_rejected(field, value):
    with pytest.raises(ValidationError) as error:
        mapping.SellerSettings(**{**SETTINGS, field: value})
    assert "fixture-secret" not in str(error.value)


@pytest.mark.parametrize("reply", [
    page(), page(item("x")), page(item("Y")), page(item("X", market=DE)),
    page(item("X", asin="bad")), page(item("X", asin=None)), page({"sku": "X"}),
    page({"sku": "X", "summaries": []}), page({"sku": "X", "summaries": item("X")["summaries"] * 2}),
    {**page(item("X")), "pagination": {"nextToken": "more"}},
    {**page(item("X")), "numberOfResults": True},
    {**page(item("X")), "errors": [{"message": "fixture-secret"}]},
    b'{"numberOfResults":1,"items":[],"items":[]}', b'not-json', 302, 401, 403, 429, 500,
    TimeoutError("fixture-token"),
])
def test_incomplete_ambiguous_or_failed_response_is_sanitized(wire, reply, caplog):
    wire[1].extend([AUTH, reply])
    with pytest.raises(ValueError, match="Impossibile verificare") as error:
        mapping.lookup(CONFIG, IT, {"X"})
    assert "fixture-" not in str(error.value) + caplog.text
    assert len(wire[0]) == 2


def test_duplicate_sku_cannot_stand_in_for_missing_sku(wire):
    wire[1].extend([AUTH, page(item("X"), item("X", "B098765432"))])
    with pytest.raises(ValueError):
        mapping.lookup(CONFIG, IT, {"X", "Y"})


@pytest.mark.parametrize("reply", [401, {"access_token": ""}, {**AUTH, "token_type": "unknown"}])
def test_unauthorized_token_blocks_listings_request(wire, reply):
    wire[1].append(reply)
    with pytest.raises(ValueError):
        mapping.lookup(CONFIG, IT, {"X"})
    assert len(wire[0]) == 1
