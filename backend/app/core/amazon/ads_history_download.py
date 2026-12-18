"""Stream Amazon Ads v1 GZIP_JSON history, with one budget for the entire report."""
from __future__ import annotations

import zlib
from contextlib import suppress
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urlsplit

import httpx
import ijson

from app.core.exceptions import AmazonAPIError


# Leave room on the worker for the application, grouped metrics and DB writes.
# Oversized reports are retried by the caller with smaller scopes.
MAX_COMPRESSED_BYTES = 8 * 1024 * 1024
MAX_DECODED_BYTES = 24 * 1024 * 1024
MAX_ROWS = 20_000
_CHUNK = 32 * 1024


def _require(valid):
    if not valid:
        raise AmazonAPIError("Malformed Amazon Ads history report", error_code="INCOMPLETE_ADS_REPORT")


def _limit(actual, maximum):
    if actual > maximum:
        raise AmazonAPIError("Split this Amazon Ads history request", error_code="ADS_HISTORY_TOO_LARGE")


@dataclass
class _Budget:
    compressed: int = 0
    decoded: int = 0
    rows: int = 0


def _validate_parts(parts):
    # V1 supports up to 100 parts. Even a report without activity must contain
    # a downloadable array. A missing file does not establish zero activity.
    _require(isinstance(parts, list) and 1 <= len(parts) <= 100)
    seen = set()
    total = 0
    for part in parts:
        _require(isinstance(part, dict))
        url = part.get("url")
        _require(isinstance(url, str) and url.isascii() and url.isprintable()
                 and " " not in url and "\\" not in url and "#" not in url)
        parsed = urlsplit(url)
        _require(parsed.scheme == "https" and parsed.hostname and parsed.hostname.endswith(".amazonaws.com")
                 and parsed.username is None and parsed.password is None and parsed.port in (None, 443)
                 and parsed.path not in ("", "/"))
        # A refreshed signature on the same S3 object isn't a different part.
        key = (parsed.hostname, httpx.URL(url).path)
        _require(key not in seen)
        seen.add(key)
        if "sizeInBytes" in part:
            size = part["sizeInBytes"]
            _require(type(size) is int and size >= 0)
            total += size
    _limit(total, MAX_COMPRESSED_BYTES)


def _events(response, budget, size):
    # iter_raw deliberately bypasses automatic HTTP Content-Encoding decoding.
    # Limit zlib's *output* per call so a small compressed part cannot cause
    # a large allocation before the decoded budget is checked.
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    events = ijson.sendable_list()
    parser = ijson.basic_parse_coro(events)
    start = budget.compressed
    try:
        for piece in response.iter_raw(chunk_size=_CHUNK):
            budget.compressed += len(piece)
            _limit(budget.compressed, MAX_COMPRESSED_BYTES)
            while piece:
                data = inflater.decompress(piece, _CHUNK)
                _require(not inflater.unused_data)
                piece = inflater.unconsumed_tail
                if data:
                    budget.decoded += len(data)
                    _limit(budget.decoded, MAX_DECODED_BYTES)
                    parser.send(data)
                    yield from events
                    events.clear()
        _require(inflater.eof and (size is None or size == budget.compressed - start))
    except BaseException:
        # A cancelled or oversize stream can also have incomplete JSON.
        # Close the coroutine without masking the original failure.
        with suppress(ijson.JSONError):
            parser.close()
        raise
    parser.close()
    yield from events


def _rows(events, budget):
    # V1 columns are flat, including dotted names. Validate the root and all
    # records explicitly so an unexpected object can't pass as an empty array.
    _require(next(events, None) == ("start_array", None))
    event, _ = next(events, (None, None))
    while event == "start_map":
        budget.rows += 1
        _limit(budget.rows, MAX_ROWS)
        row = {}
        while True:
            field, name = next(events, (None, None))
            if field == "end_map":
                break
            _require(field == "map_key" and name not in row)
            _limit(len(row) + 1, 128)
            kind, value = next(events, (None, None))
            _require(kind in {"string", "number", "boolean", "null"})
            row[name] = value
        yield row
        event, _ = next(events, (None, None))
    # Drain through the gzip trailer and JSON EOF before succeeding.
    _require(event == "end_array" and next(events, None) is None)


def iter_rows(parts: list[dict]) -> Iterator[dict]:
    """Yield rows in part order. Consume to EOF before committing any changes."""
    budget = _Budget()
    try:
        _validate_parts(parts)
        for part in parts:
            with httpx.stream("GET", part["url"], follow_redirects=False, trust_env=False,
                              headers={"Accept-Encoding": "identity"}, timeout=60.0) as response:
                if response.status_code != 200:
                    raise AmazonAPIError("Amazon Ads history download failed", error_code="REPORT_DOWNLOAD_FAILED")
                size = part.get("sizeInBytes")
                if "content-length" in response.headers:
                    length = int(response.headers["content-length"])
                    _limit(budget.compressed + length, MAX_COMPRESSED_BYTES)
                    _require(length >= 0 and (size is None or size == length))
                    size = length
                yield from _rows(_events(response, budget, size), budget)
    except (httpx.InvalidURL, ValueError, OverflowError, zlib.error, ijson.JSONError):
        raise AmazonAPIError("Malformed Amazon Ads history report", error_code="INCOMPLETE_ADS_REPORT") from None
    except httpx.HTTPError:
        # The original exception can include the complete signed query string.
        raise AmazonAPIError("Amazon Ads history download failed", error_code="REPORT_DOWNLOAD_FAILED") from None
