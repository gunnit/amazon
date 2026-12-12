"""Sales gap detection window grouping and per-account repair."""
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models.amazon_account import AccountType
from app.services.data_extraction import VENDOR_REPORT_LAG_DAYS
from app.services import extraction_runner
from app.services.extraction_runner import (
    SALES_GAP_LOOKBACK_DAYS,
    SALES_GAP_MAX_WINDOWS_PER_ACCOUNT,
    SALES_GAP_PUBLISH_LAG_DAYS,
    _missing_date_windows,
    _repair_sales_gaps_one,
)


def test_no_gaps_returns_empty():
    start, end = date(2026, 6, 1), date(2026, 6, 5)
    existing = {date(2026, 6, d) for d in range(1, 6)}
    assert _missing_date_windows(existing, start, end) == []


def test_contiguous_missing_dates_group_into_one_window():
    start, end = date(2026, 6, 1), date(2026, 6, 10)
    existing = {date(2026, 6, d) for d in (1, 2, 6, 7, 8, 9, 10)}
    assert _missing_date_windows(existing, start, end) == [
        (date(2026, 6, 3), date(2026, 6, 5)),
    ]


def test_multiple_windows_are_most_recent_first():
    start, end = date(2026, 6, 1), date(2026, 6, 10)
    existing = {date(2026, 6, d) for d in (2, 3, 5, 6, 8, 9)}
    assert _missing_date_windows(existing, start, end) == [
        (date(2026, 6, 10), date(2026, 6, 10)),
        (date(2026, 6, 7), date(2026, 6, 7)),
        (date(2026, 6, 4), date(2026, 6, 4)),
        (date(2026, 6, 1), date(2026, 6, 1)),
    ]


def test_gap_extending_to_range_end_is_closed():
    start, end = date(2026, 6, 1), date(2026, 6, 5)
    existing = {date(2026, 6, 1), date(2026, 6, 2)}
    assert _missing_date_windows(existing, start, end) == [
        (date(2026, 6, 3), date(2026, 6, 5)),
    ]


def test_everything_missing_is_one_window():
    start, end = date(2026, 6, 1), date(2026, 6, 5)
    assert _missing_date_windows(set(), start, end) == [(start, end)]


def test_lookback_covers_amazon_two_year_history():
    assert SALES_GAP_LOOKBACK_DAYS == 730


class FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar(self):
        return self._value

    def all(self):
        return self._value


class FakeRepairDb:
    """Answers `_repair_sales_gaps_one`'s queries in order: account lookup,
    earliest sentinel date, then existing sentinel dates."""

    def __init__(self, account, earliest, existing, receipts=(), shipments=()):
        self._results = [
            FakeResult(account),
            FakeResult(earliest),
            FakeResult([(d, d in shipments) for d in sorted(existing)]),
            FakeResult(receipts),
        ]
        self.commits = 0

    async def execute(self, _stmt):
        return self._results.pop(0)

    async def commit(self):
        self.commits += 1


def _session_factory(db):
    class _Ctx:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_exc):
            return False

    return lambda: _Ctx()


class FakeExtractionService:
    calls = []
    vendor_sales_marketplace_mismatch = False

    def __init__(self, _db):
        pass

    async def _load_organization(self, _account):
        return SimpleNamespace(id=uuid4())

    async def sync_sales_data(self, _account, _organization, start, end):
        FakeExtractionService.calls.append(("seller", start, end))
        return 1

    async def sync_vendor_sales_data(self, _account, _organization, *, start_date, end_date, wait_for_reports):
        assert wait_for_reports is False
        FakeExtractionService.calls.append(("vendor", start_date, end_date))
        return 1


def _account(account_type=AccountType.SELLER):
    return SimpleNamespace(id=uuid4(), account_name="Test", account_type=account_type, is_active=True,
                           marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT",
                           sp_api_refresh_token_encrypted="synthetic", sync_error_code=None)


@pytest.fixture
def fake_service(monkeypatch):
    FakeExtractionService.calls = []
    monkeypatch.setattr(extraction_runner, "DataExtractionService", FakeExtractionService)
    return FakeExtractionService


@pytest.mark.asyncio
async def test_repair_never_probes_before_first_data_point(fake_service):
    today = date.today()
    earliest = today - timedelta(days=10)
    end = today - timedelta(days=SALES_GAP_PUBLISH_LAG_DAYS)
    hole = today - timedelta(days=8)
    existing = {
        earliest + timedelta(days=offset)
        for offset in range((end - earliest).days + 1)
    } - {hole}

    db = FakeRepairDb(_account(), earliest, existing)
    repaired = await _repair_sales_gaps_one(uuid4(), _session_factory(db))

    # Only the hole inside [earliest, end] is repaired even though the 730-day
    # lookback reaches far before the account's first data point.
    assert fake_service.calls == [("seller", hole, hole)]
    assert repaired == 1
    assert db.commits == 1


@pytest.mark.asyncio
async def test_repair_caps_windows_most_recent_first(fake_service):
    today = date.today()
    earliest = today - timedelta(days=40)
    end = today - timedelta(days=SALES_GAP_PUBLISH_LAG_DAYS)
    holes = [today - timedelta(days=d) for d in (4, 8, 12, 16, 20, 24, 28)]
    existing = {
        earliest + timedelta(days=offset)
        for offset in range((end - earliest).days + 1)
    } - set(holes)

    db = FakeRepairDb(_account(), earliest, existing)
    repaired = await _repair_sales_gaps_one(uuid4(), _session_factory(db))

    expected = [("seller", hole, hole) for hole in holes[:SALES_GAP_MAX_WINDOWS_PER_ACCOUNT]]
    assert fake_service.calls == expected
    assert repaired == SALES_GAP_MAX_WINDOWS_PER_ACCOUNT


@pytest.mark.asyncio
async def test_repair_skips_accounts_with_no_history(fake_service):
    db = FakeRepairDb(_account(), None, set())
    repaired = await _repair_sales_gaps_one(uuid4(), _session_factory(db))

    assert repaired == 0
    assert fake_service.calls == []
    assert db.commits == 0


@pytest.mark.asyncio
async def test_repair_covers_vendor_accounts_behind_their_publish_lag(fake_service):
    today = date.today()
    earliest = today - timedelta(days=20)
    end = today - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    hole = today - timedelta(days=10)
    existing = {
        earliest + timedelta(days=offset)
        for offset in range((end - earliest).days + 1)
    } - {hole}

    db = FakeRepairDb(_account(AccountType.VENDOR), earliest, existing)
    repaired = await _repair_sales_gaps_one(uuid4(), _session_factory(db))

    # Vendor windows use the durable report queue, and days inside the
    # vendor publish lag are never treated as gaps.
    assert fake_service.calls == [("vendor", hole, hole)]
    assert repaired == 1


@pytest.mark.asyncio
async def test_vendor_gap_budget_counts_real_report_windows(fake_service):
    end = date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    earliest = end - timedelta(days=140)
    db = FakeRepairDb(_account(AccountType.VENDOR), earliest, {earliest})
    await _repair_sales_gaps_one(uuid4(), _session_factory(db))
    assert fake_service.calls == [
        ("vendor", end - timedelta(days=15 * idx + 14), end - timedelta(days=15 * idx))
        for idx in range(SALES_GAP_MAX_WINDOWS_PER_ACCOUNT)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["prior", "both", "later", "none", "far", "pending", "duplicate", "fatal", "bounds"])
async def test_sparse_vendor_gap_uses_only_proven_nearby_shipments(fake_service, case):
    # Analogous to Apr 14–28, where Apr 9–23 yields explicit totals from Amazon.
    end = date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    last = end - timedelta(days=6)
    first = last - timedelta(days=14)
    anchor = first - timedelta(days=5)
    later = last + timedelta(days=5)
    earliest = first - timedelta(days=18)
    existing = {end - timedelta(days=n) for n in range((end - earliest).days + 1)}
    existing -= {first + timedelta(days=n) for n in range(15)}
    code = "REPORT_FATAL" if case == "fatal" else "VENDOR_SALES_INCOMPLETE"
    receipts = [(first, last, "failed", code)]
    shipments = {
        "both": {anchor, later}, "none": set(), "later": {later},
        "far": {first - timedelta(days=15)},
    }.get(case, {anchor})
    if case == "pending":
        receipts.append((anchor, first - timedelta(days=1), "pending", None))
    if case == "duplicate":
        receipts.append((anchor, anchor + timedelta(days=14), "completed", "VENDOR_SALES_INCOMPLETE"))
    if case == "bounds":
        shipments = {earliest - timedelta(days=1), end + timedelta(days=1)}
        existing.update(shipments)
    db = FakeRepairDb(_account(AccountType.VENDOR), earliest, existing, receipts, shipments)
    await _repair_sales_gaps_one(uuid4(), _session_factory(db))
    expected = []
    if case in {"both", "later"}:
        expected.append(("vendor", later - timedelta(days=14), later))
    if case in {"both", "prior"}:
        expected.append(("vendor", anchor, anchor + timedelta(days=9 if case == "both" else 14)))
    assert fake_service.calls == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected", [
    ("zero_neighbors", "past"),
    ("prior_attempt", "future"),
    ("both_tried", None),
    ("pending_before", "future"),
    ("pending_both", None),
    ("other_gap", "future"),
    ("near_start", "future"),
    ("near_end", "past"),
    ("too_narrow", None),
    ("nonzero", "positive"),
    ("other_error", None),
])
async def test_sparse_vendor_retry_includes_only_observed_neighbors(fake_service, monkeypatch, case, expected):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return settled + timedelta(days=VENDOR_REPORT_LAG_DAYS)

    monkeypatch.setattr(extraction_runner, "date", FixedDate)
    first, last = date(2025, 9, 13), date(2025, 9, 16)
    past, future = (date(2025, 9, 2), last), (first, date(2025, 9, 27))
    earliest = date(2025, 9, 3) if case in {"near_start", "too_narrow"} else date(2025, 8, 29)
    settled = date(2025, 9, 26) if case in {"near_end", "too_narrow"} else date(2025, 10, 1)
    prior, later = date(2025, 9, 11), date(2025, 9, 18)
    # Keep out-of-bounds markers in the fake result to exercise the planner's
    # limits independently of the SQL date filter.
    existing = {date(2025, 8, 29) + timedelta(days=n) for n in range(34)}
    existing -= {first + timedelta(days=n) for n in range(4)}
    shipments = {date(2025, 8, 29), date(2025, 10, 1)}
    code = "REPORT_FATAL" if case == "other_error" else "VENDOR_SALES_INCOMPLETE"
    receipts = [(first, last, "failed", code)]
    if case in {"prior_attempt", "both_tried"}:
        receipts.append((*past, "completed", "VENDOR_SALES_INCOMPLETE"))
    if case == "both_tried":
        receipts.append((*future, "completed", None))
    if case in {"pending_before", "pending_both"}:
        receipts.append((prior, prior, "pending", None))
    if case == "pending_both":
        receipts.append((later, later, "pending", None))
    if case == "other_gap":
        existing.remove(prior)
        receipts.append((prior, prior, "failed", "REPORT_FATAL"))
    if case == "nonzero":
        shipments.add(later)
    db = FakeRepairDb(_account(AccountType.VENDOR), earliest, existing, receipts, shipments)
    await _repair_sales_gaps_one(uuid4(), _session_factory(db))
    windows = {"past": past, "future": future, "positive": (first, later)}
    assert fake_service.calls == ([("vendor", *windows[expected])] if expected else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("distance", [1, 14])
async def test_anchored_vendor_requests_share_five_window_budget(fake_service, distance):
    end = date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    earliest = end - timedelta(days=99)
    gaps = [end - timedelta(days=15 * n) for n in range(7)]
    existing = {end - timedelta(days=n) for n in range(100)} - set(gaps)
    receipts = [(day, day, "completed", "VENDOR_SALES_INCOMPLETE") for day in gaps]
    anchors = {day - timedelta(days=1) for day in gaps} if distance == 1 else set()
    db = FakeRepairDb(_account(AccountType.VENDOR), earliest, existing, receipts, anchors)
    await _repair_sales_gaps_one(uuid4(), _session_factory(db))
    assert fake_service.calls == [
        ("vendor", day - timedelta(days=distance), day) for day in gaps[:SALES_GAP_MAX_WINDOWS_PER_ACCOUNT]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"sync_error_code": "VENDOR_MARKETPLACE_MISMATCH"},
    {"marketplace_country": "ES"},
    {"is_active": False},
    {"sp_api_refresh_token_encrypted": None},
])
async def test_vendor_gap_repair_rejects_mismatched_or_inactive_grants(fake_service, change):
    account = _account(AccountType.VENDOR)
    for key, value in change.items():
        setattr(account, key, value)
    db = FakeRepairDb(account, date.today() - timedelta(days=10), set())
    assert await _repair_sales_gaps_one(account.id, _session_factory(db)) == 0
    assert not fake_service.calls


@pytest.mark.asyncio
async def test_marketplace_rejection_stops_subsequent_vendor_windows(fake_service, monkeypatch):
    monkeypatch.setattr(fake_service, "vendor_sales_marketplace_mismatch", True)
    db = FakeRepairDb(_account(AccountType.VENDOR), date.today() - timedelta(days=60), set())
    assert await _repair_sales_gaps_one(uuid4(), _session_factory(db)) == 0
    assert len(fake_service.calls) == 1
