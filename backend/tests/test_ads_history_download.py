"""Bounded, credential-free downloads from Amazon's pre-signed part URLs."""
import gzip
import json
from contextlib import contextmanager
from decimal import Decimal

import httpx
import pytest

from app.core.amazon import ads_history_download as download
from app.core.exceptions import AmazonAPIError


BASE = "https://reports.s3.eu-west-1.amazonaws.com/"
SECRET = "test-signature-only"


def part(name="part1", **fields):
    return {"url": f"{BASE}{name}?X-Amz-Signature={SECRET}",
            "urlExpirationDateTime": "2026-12-18T12:00:00Z", **fields}


class Chunks(httpx.SyncByteStream):
    def __init__(self, data):
        self.data = data
        self.count = 0
        self.closed = False

    def __iter__(self):
        for block in self.data:
            self.count += 1
            yield block

    def close(self):
        self.closed = True


@pytest.fixture
def network(monkeypatch):
    replies = []
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        assert method == "GET" and kwargs["follow_redirects"] is False
        assert not kwargs.get("auth") and not kwargs.get("cookies")
        assert not {"authorization", "amazon-ads-clientid", "amazon-advertising-api-scope"} & {
            k.lower() for k in kwargs.get("headers", {})
        }
        calls.append(url)
        response = replies.pop(0)
        if isinstance(response, Exception):
            raise response
        try:
            yield response
        finally:
            response.close()

    monkeypatch.setattr(httpx, "stream", stream)

    def enqueue(data, code=200, **headers):
        chunks = Chunks(data if isinstance(data, list) else [data])
        replies.append(httpx.Response(code, stream=chunks, headers=headers))
        return chunks

    return enqueue, calls, replies


def rejected(parts, code="INCOMPLETE_ADS_REPORT"):
    with pytest.raises(AmazonAPIError) as err:
        list(download.iter_rows(parts))
    assert err.value.error_code == code
    assert SECRET not in str(err.value)
    assert BASE not in str(err.value)


def test_streams_multipart_arrays_with_exact_decimal_and_empty_parts(network):
    enqueue, calls, _ = network
    payload = gzip.compress('[{"campaign.id":"11","metric.totalCost":12.34001,"label":"caffè"}]'.encode())
    first = enqueue([payload[i:i+3] for i in range(0, len(payload), 3)], **{"Content-Encoding": "gzip"})
    second = enqueue(gzip.compress(b"[]"))
    third = enqueue(gzip.compress(b'[{"campaign.id":"22","metric.clicks":3}]'))
    parts = [part(sizeInBytes=len(payload)), part("part2"), part("part3")]
    rows = download.iter_rows(parts)
    assert calls == []
    assert next(rows) == {"campaign.id": "11", "metric.totalCost": Decimal("12.34001"), "label": "caffè"}
    assert calls == [parts[0]["url"]]
    assert list(rows) == [{"campaign.id": "22", "metric.clicks": 3}]
    assert first.closed and second.closed and third.closed


def test_empty_report_is_valid(network):
    network[0](gzip.compress(b" [  ] \n"))
    assert list(download.iter_rows([part()])) == []


@pytest.mark.parametrize("parts", [
    None, [], {}, [None], ["bad"], [{}], [{"url": 0}], [part(), part()],
    [part(), part(url=BASE + "part1?otherSignature")], [part(), part(url=BASE + "%70art1")],
    [part(url="http://bucket.amazonaws.com/file")], [part(url="https://example.com/x")],
    [part(url="https://test.amazonaws.com.example.org/file")],
    [part(url="https://user:pass@bucket.amazonaws.com/file")],
    [part(url="https://bucket.amazonaws.com:1234/file")], [part(url="https://bucket.amazonaws.com:x/file")],
    [part(url=BASE)], [part(url=BASE + "bad\npath")], [part(url=BASE + "file#fragment")],
    [part(sizeInBytes=-1)], [part(sizeInBytes=True)], [part(sizeInBytes="75")],
    [part(str(i)) for i in range(101)],
])
def test_invalid_manifest_refused_before_http(network, parts):
    rejected(parts)
    assert network[1] == []


@pytest.mark.parametrize("body", [
    b"", b"[]", b"not gzip", gzip.compress(b""), gzip.compress(b"{}"), gzip.compress(b'{"item": {}}'),
    gzip.compress(b"[0]"), gzip.compress(b"[null]"), gzip.compress(b'[{"a":1,"a":2}]'),
    gzip.compress(b'[{"a":1},]'), gzip.compress(b'[{"a":1}'), gzip.compress(b"[{}] []"),
    gzip.compress(b'[{"x":"\xff"}]'), gzip.compress(b"[]")[:-1], gzip.compress(b"[{}]") + b"junk",
    gzip.compress(b"[{}]")[:-8] + b"\xff" * 8,
])
def test_corrupt_or_incomplete_download_is_not_a_complete_report(network, body):
    stream = network[0](body)
    rejected([part()])
    assert stream.closed


@pytest.mark.parametrize("limit", ["MAX_COMPRESSED_BYTES", "MAX_DECODED_BYTES", "MAX_ROWS"])
def test_budget_is_per_report_not_per_file(network, monkeypatch, limit):
    data = b'[{"x":"y"}]'
    compressed = gzip.compress(data)
    maximum = {"MAX_COMPRESSED_BYTES": len(compressed), "MAX_DECODED_BYTES": len(data), "MAX_ROWS": 1}[limit]
    monkeypatch.setattr(download, limit, maximum)
    network[0](compressed)
    network[0](compressed)
    rows = download.iter_rows([part(), part("p2")])
    assert next(rows) == {"x": "y"}
    with pytest.raises(AmazonAPIError) as err:
        next(rows)
    assert err.value.error_code == "ADS_HISTORY_TOO_LARGE"


def test_size_preflight_checks_sum_before_request(network, monkeypatch):
    monkeypatch.setattr(download, "MAX_COMPRESSED_BYTES", 100)
    rejected([part(sizeInBytes=60), part("p2", sizeInBytes=60)], "ADS_HISTORY_TOO_LARGE")
    assert not network[1]


def test_untrusted_compression_ratio(network, monkeypatch):
    monkeypatch.setattr(download, "MAX_DECODED_BYTES", 128 * 1024)
    network[0](gzip.compress(b"[" + b" " * 2_000_000 + b"]"))
    rejected([part()], "ADS_HISTORY_TOO_LARGE")


def test_content_length_can_reject_before_reading(network, monkeypatch):
    monkeypatch.setattr(download, "MAX_COMPRESSED_BYTES", 100)
    stream = network[0](gzip.compress(b"[]"), **{"Content-Length": "101"})
    rejected([part()], "ADS_HISTORY_TOO_LARGE")
    assert stream.count == 0 and stream.closed


def test_incorrect_file_size_rejected_even_when_json_is_complete(network):
    body = gzip.compress(b"[]")
    network[0](body)
    rejected([part(sizeInBytes=len(body) + 1)])
    network[0](body, **{"Content-Length": str(len(body))})
    rejected([part(sizeInBytes=len(body) - 1)])


def test_excessively_wide_record(network):
    body = json.dumps([{str(index): 1 for index in range(500)}]).encode()
    network[0](gzip.compress(body))
    rejected([part()], "ADS_HISTORY_TOO_LARGE")


def test_early_close_releases_http_stream(network, monkeypatch):
    monkeypatch.setattr(download, "_CHUNK", 32)
    body = gzip.compress(json.dumps([{"id": n} for n in range(2000)]).encode())
    stream = network[0]([body[:1024], body[1024:]])
    rows = download.iter_rows([part()])
    assert next(rows) == {"id": 0}
    rows.close()
    assert stream.closed and stream.count == 1


def test_validate_last_bytes_even_after_first_row(network, monkeypatch):
    monkeypatch.setattr(download, "_CHUNK", 32)
    compressed = gzip.compress(json.dumps([{"id": n} for n in range(2000)]).encode())[:-1]
    stream = network[0]([compressed[:1024], compressed[1024:]])
    rows = download.iter_rows([part()])
    assert next(rows) == {"id": 0}
    assert stream.count == 1
    with pytest.raises(AmazonAPIError) as err:
        list(rows)
    assert err.value.error_code == "INCOMPLETE_ADS_REPORT"
    assert stream.closed


@pytest.mark.parametrize("status", [206, 302, 403, 500])
def test_reject_partial_redirect_or_failed_transfer(network, status):
    network[0](gzip.compress(b"[]"), code=status, Location=BASE + "elsewhere")
    rejected([part()], "REPORT_DOWNLOAD_FAILED")
    assert len(network[1]) == 1


def test_transport_errors_do_not_disclose_signed_url(network):
    network[2].append(httpx.ConnectError(part()["url"]))
    rejected([part()], "REPORT_DOWNLOAD_FAILED")
