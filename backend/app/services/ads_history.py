"""Resumable, organization-scoped Amazon Ads history.

Only the queue owns historical submissions. The daily refresh retains priority.
Every import rechecks the live grant and is committed with its dated receipts.
"""
import asyncio
from collections import defaultdict
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
import logging
from uuid import UUID

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.core.amazon.ads_history_report import HistoryReport, SOURCES, digest, valid_id
from app.core.amazon.advertising_client import ADS_MARKETPLACE_BY_COUNTRY, resolve_ads_base_url
from app.core.amazon.reporting_v1 import _check, _country
from app.core.exceptions import AmazonAPIError
from app.models.ads_history import AdsHistoryBatch as Batch
from app.models.advertising import (AdvertisingCampaign, AdvertisingReportRequest as Receipt,
                                    AdvertisingReportRetry as Retry)
from app.models.amazon_account import AmazonAccount as Account
from app.models.user import Organization
from app.services.ads_history_plan import earliest, gaps
from app.services.data_extraction import ADS_CAMPAIGN_TYPES, DataExtractionService
from app.services.ads_attribution import ad_format

log = logging.getLogger(__name__)
ONE = timedelta(days=1)
MAX_PROFILES = 5


async def _add(db, org, members, source, lo, hi, *, report_id=None):
    fingerprint = digest([str(org), members, source, str(lo), str(hi)])
    values = dict(organization_id=org, members=members, source=source, start_date=lo, end_date=hi,
                  fingerprint=fingerprint, status="queued", attempts=0, imported=0)
    if report_id:
        values.update(report_id=valid_id(report_id), status="waiting", requested_at=datetime.now(timezone.utc))
    stmt = insert(Batch).values(**values).on_conflict_do_update(
        index_elements=["fingerprint"], where=Batch.status.in_(("failed", "split")),
        set_={"status": values["status"], "report_id": values.get("report_id"),
              "scope_digest": None, "requested_at": values.get("requested_at"),
              "last_error": None, "attempts": 0, "next_check_at": datetime.now(timezone.utc)},
    )
    return int((await db.scalar(stmt.returning(Batch.id))) is not None)


async def enqueue_accounts(db, accounts, *, today=None, sources=None, accepted=None):
    """Plan once per profile and interval. Overlapping invocations see each other's plans."""
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise ValueError("Amazon Ads history is disabled in fixture mode")
    today = today or date.today()
    sources = list(SOURCES) if sources is None else list(sources)
    if not set(sources) <= SOURCES.keys():
        raise ValueError("Unknown history source")
    groups = defaultdict(list)
    for a in accounts:
        if a.is_active and a.advertising_refresh_token_encrypted and a.advertising_profile_id:
            groups[a.organization_id, resolve_ads_base_url(a.marketplace_country)].append(a)
    count = 0
    if accepted and len(groups) != 1:
        raise ValueError("Preselected reports must belong to one authorized scope")
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('ads-history-plan', 0))"))
    for (org, _), group in groups.items():
        members = sorted(Batch.member(a) for a in group)
        if len({m[1] for m in members}) != len(members):
            raise ValueError("Duplicate Ads profile in organization")
        covered = defaultdict(list)
        existing = (await db.scalars(select(Batch).where(
            Batch.organization_id == org, Batch.end_date >= earliest(today),
            Batch.status.in_(("queued", "waiting", "completed")),
        ))).all()
        for batch in existing:
            for m in batch.members:
                covered[tuple(m), batch.source].append((batch.start_date, batch.end_date))
        for source in sources:
            groups_by_window = defaultdict(list)
            for member in members:
                for lo, hi in gaps(earliest(today), today - ONE, covered[tuple(member), source]):
                    groups_by_window[lo, hi].append(member)
            for (lo, hi), subset in groups_by_window.items():
                for i in range(0, len(subset), MAX_PROFILES):
                    part = subset[i:i + MAX_PROFILES]
                    report_id = (accepted or {}).get((lo, hi, i // MAX_PROFILES)) if source == "campaigns" else None
                    if report_id and subset != members:
                        raise ValueError("Partial scope for an accepted report")
                    count += await _add(db, org, part, source, lo, hi, report_id=report_id)
    return count


async def _accounts(db, batch, *, lock=False):
    ids = [UUID(m[0]) for m in batch.members]
    q = select(Account).where(Account.id.in_(ids), Account.organization_id == batch.organization_id,
                              Account.is_active.is_(True)).order_by(Account.id)
    if lock:
        q = q.with_for_update(read=True).execution_options(populate_existing=True)
    accounts = list((await db.scalars(q)).all())
    _check(accounts and sorted(Batch.member(a) for a in accounts) == batch.members
           and all(a.advertising_refresh_token_encrypted for a in accounts), "ADS_PROFILE_CHANGED")
    return accounts


def _verify_lead(adapters):
    """A shared app key alone does not grant the first token access to its peers."""
    if len(adapters) <= 1:
        return
    lead = next(iter(adapters.values()))
    required = {(a.profile, a.country, a.advertiser) for a in adapters.values()}
    visible, seen = set(), set()
    body = {"maxResults": 100}
    while True:
        page = lead._post(lead.profile, "query/advertiserAccounts", body)
        for item in page.get("advertiserAccounts") or []:
            if item.get("isTestAccount") or (item.get("status") or {}).get("statusCode") != "APPROVED":
                continue
            for alt in item.get("alternateIds") or []:
                visible.add((str(alt.get("profileId")), _country(alt.get("countryCode")),
                             item.get("advertiserAccountId")))
        if required <= visible:
            return
        token = page.get("nextToken")
        _check(isinstance(token, str) and token and token not in seen, "ADS_HISTORY_SCOPE")
        seen.add(token)
        body["nextToken"] = token


def _resolve(service, accounts, org, stack):
    result = {}
    for account in accounts:
        client, profile = service._create_advertising_api_client(account, org)
        stack.callback(client.close)
        adapter = client.reporting_v1
        _check(profile == account.advertising_profile_id and adapter
               and account.marketplace_id == ADS_MARKETPLACE_BY_COUNTRY.get(adapter.country),
               "ADS_PROFILE_CHANGED")
        adapter.resolve(profile)
        result[account.id] = adapter
    _verify_lead(result)
    return result


async def _apply(db, service, accounts, batch, created, payload):
    # Account locks always follow one order. A fresh daily receipt outranks
    # an older file even when that file is collected after a restart.
    for account in accounts:
        profile = account.advertising_profile_id
        await service._lock_advertising_import(account, profile)
        stored = (await db.execute(select(
            AdvertisingCampaign.campaign_id, AdvertisingCampaign.id,
            ad_format(AdvertisingCampaign.campaign_type),
        ).where(AdvertisingCampaign.account_id == account.id))).all()
        campaigns = {external: internal for external, internal, _ in stored}
        formats = {external: product for external, _, product in stored}
        for kind in SOURCES[batch.source]:
            report_id = f"history:{kind}:{batch.report_id}"
            existing = await db.scalar(select(Receipt).where(
                Receipt.account_id == account.id, Receipt.profile_id == profile,
                Receipt.report_id == report_id))
            if existing:
                _check(existing.status == "completed" and existing.start_date == batch.start_date
                       and existing.end_date == batch.end_date and existing.report_type == kind)
                continue
            receipt = Receipt(account_id=account.id, profile_id=profile, report_id=report_id,
                              report_type=kind, requested_at=created, start_date=batch.start_date,
                              end_date=batch.end_date, last_checked_at=datetime.now(timezone.utc),
                              status="pending")
            db.add(receipt)
            await db.flush()
            rows = payload.get((account.id, kind), [])
            service._validate_advertising_snapshot(receipt, rows, account)
            product = kind[:2]
            for row in rows:
                external = service._normalize_campaign_id(row)
                _check(formats.setdefault(external, product) in
                       {product, ADS_CAMPAIGN_TYPES[product].lower()}, "ADS_HISTORY_FORMAT_CONFLICT")
            protected = await service._newer_advertising_days(receipt)
            # Keep reconciled campaign archive dates even if a cross-profile
            # history report was generated later than the original audit.
            reconciled = await db.execute(select(Receipt.start_date, Receipt.end_date).where(
                Receipt.account_id == account.id, Receipt.profile_id == profile, Receipt.report_type == kind,
                Receipt.report_id.like("unified:%"), Receipt.status == "completed",
                Receipt.end_date >= batch.start_date, Receipt.start_date <= batch.end_date))
            for left, right in reconciled:
                day = max(left, batch.start_date)
                while day <= min(right, batch.end_date):
                    protected.add(day)
                    day += ONE
            if kind.endswith("_campaigns"):
                batch.imported += await service._process_campaign_report(
                    kind, rows, account, campaigns, protected_days=protected, bulk=True)
            else:
                batch.imported += await service._process_breakdown_report(
                    kind, rows, account, campaigns, receipt.start_date, receipt.end_date,
                    protected_days=protected, preserve_unmatched=True, bulk=True)
            receipt.status = "completed"
    batch.status = "completed"
    batch.last_error = None
    await db.flush()


async def _process(db, batch, now):
    if batch.report_id is None and batch.start_date < earliest(now.date()):
        await _split(db, batch, "HISTORY_EXPIRED", now)
        return
    service = DataExtractionService(db)
    accounts = await _accounts(db, batch)
    grants = {a.id: a.advertising_refresh_token_encrypted for a in accounts}
    org = await db.get(Organization, batch.organization_id)
    with ExitStack() as stack:
        bindings = await asyncio.to_thread(_resolve, service, accounts, org, stack)
        report = HistoryReport(batch, bindings)
        batch.scope_digest = report.binding
        if batch.report_id is None:
            batch.report_id = await asyncio.to_thread(report.submit)
            batch.status = "waiting"
            batch.requested_at = now
            batch.next_check_at = now + timedelta(seconds=90)
            batch.last_error = None
            return
        result = await asyncio.to_thread(report.retrieve)
        if result is None:
            if batch.requested_at and now - batch.requested_at > timedelta(hours=24):
                raise AmazonAPIError("Expired history request", error_code="REPORT_EXPIRED")
            batch.last_error = None
            batch.next_check_at = now + timedelta(seconds=90)
            return
    accounts = await _accounts(db, batch, lock=True)
    _check(all(grants[a.id] == a.advertising_refresh_token_encrypted for a in accounts), "ADS_PROFILE_CHANGED")
    await _apply(db, service, accounts, batch, *result)


async def _split(db, batch, code, now):
    # Never certify the original interval as covered on failure. Child jobs
    # are independent and isolate an expired edge, large file or invalid grant.
    lo, hi = batch.start_date, batch.end_date
    members = batch.members
    batch.last_error = code
    if code == "HISTORY_EXPIRED":
        cut = min(earliest(now.date()), hi + ONE)
        if cut <= hi:
            await _add(db, batch.organization_id, members, batch.source, cut, hi)
        batch.end_date = cut - ONE
        batch.status = "expired"
        return
    if code == "ADS_HISTORY_TOO_LARGE" and lo < hi:
        middle = lo + (hi - lo) // 2
        await _add(db, batch.organization_id, members, batch.source, lo, middle)
        await _add(db, batch.organization_id, members, batch.source, middle + ONE, hi)
    elif len(members) > 1:
        pivot = len(members) // 2
        for subset in (members[:pivot], members[pivot:]):
            await _add(db, batch.organization_id, subset, batch.source, lo, hi)
    else:
        batch.status = "failed"
        return
    batch.status = "split"


async def _retry(db, batch, now, exc):
    code = (getattr(exc, "error_code", None) or type(exc).__name__)[:64]
    if code == "THROTTLED":
        delay = max(300 if batch.last_error == code else 120, getattr(exc, "retry_after", 0) or 0)
        batch.next_check_at = now + timedelta(seconds=delay)
        batch.last_error = code
        return
    batch.attempts += 1
    batch.last_error = code
    if code in {"ADS_HISTORY_TOO_LARGE", "ADS_PROFILE_CHANGED", "ADS_HISTORY_SCOPE",
                "ADS_HISTORY_FORMAT_CONFLICT", "ADS_UNAUTHORIZED"}:
        await _split(db, batch, code, now)
    elif code in ("REPORT_EXPIRED", "REPORT_FAILED") and batch.attempts < 3:
        batch.report_id = batch.requested_at = None
        batch.status = "queued"
        batch.next_check_at = now + timedelta(minutes=10)
    elif batch.attempts >= 5 or code in ("REPORT_EXPIRED", "REPORT_FAILED"):
        await _split(db, batch, code, now)
    else:
        wait = max(min(1800, 90 * 2 ** min(5, batch.attempts)), getattr(exc, "retry_after", 0) or 0)
        batch.next_check_at = now + timedelta(seconds=wait)
    log.warning("Amazon Ads history batch %s %s: %s", batch.id, batch.status, code)


async def tick(db, now=None):
    """Run one bounded operation. The lease expires with the transaction on crash."""
    if settings.DEV_FIXTURE_AMAZON_DIR:
        return "disabled"
    now = now or datetime.now(timezone.utc)
    if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended('ads-history-worker', 0))")):
        return "busy"
    # Keep the accepted ID for a late download, but don't reserve the
    # submission slot indefinitely if Amazon repeatedly throttles retrieval.
    job = await db.scalar(
        select(Batch).where(
            Batch.status == "waiting",
            (Batch.next_check_at <= now) | (Batch.requested_at > now - ONE),
        ).order_by(Batch.next_check_at).limit(1).with_for_update()
    )
    if job is None:
        # Allow quota for daily reports. Ignore stale receipts with revoked bindings.
        pending = await db.scalar(select(Receipt.id).join(Account, Account.id == Receipt.account_id).where(
            Account.is_active.is_(True), Account.advertising_profile_id == Receipt.profile_id,
            Account.advertising_refresh_token_encrypted != "",
            Receipt.status == "pending", Receipt.report_id.like("v1:%"),
            Receipt.requested_at > now - timedelta(hours=2)).limit(1))
        # Give the daily recovery worker two five-minute cycles to pick up
        # retries. A stale retry without a request must not stall history.
        due = await db.scalar(select(Retry.account_id).join(Account, Account.id == Retry.account_id).where(
            Account.is_active.is_(True), Account.advertising_profile_id == Retry.profile_id,
            Account.advertising_refresh_token_encrypted != "", Retry.retry_at > now - timedelta(minutes=10),
            Retry.retry_at <= now, Retry.end_date >= now.date() - ONE).limit(1))
        if pending or due:
            return "daily"
        cooling = await db.scalar(select(Batch.id).where(
            Batch.status == "queued", Batch.last_error == "THROTTLED", Batch.next_check_at > now,
        ).limit(1))
        if cooling:
            return "backoff"
        job = await db.scalar(select(Batch).where(Batch.status == "queued", Batch.next_check_at <= now).order_by(
            Batch.start_date, case((Batch.source == "campaigns", 0), else_=1),
            Batch.next_check_at, Batch.id).limit(1).with_for_update())
    if job is None:
        return "idle"
    if job.next_check_at > now:
        return "backoff"
    job_id = job.id
    try:
        async with db.begin_nested():
            await _process(db, job, now)
    except Exception as exc:
        job = await db.get(Batch, job_id, populate_existing=True)
        await _retry(db, job, now, exc)
    await db.flush()
    return job.status


def run_ads_history():
    from app.services.extraction_runner import _make_local_session_factory

    async def run():
        engine, factory = _make_local_session_factory()
        counts = None
        try:
            async with factory() as db, db.begin():
                status = await tick(db)
                if status in {"completed", "expired", "split", "failed"}:
                    counts = dict((await db.execute(
                        select(Batch.status, func.count()).group_by(Batch.status)
                    )).all())
            # Log progress only after commit. Never log grants, profile IDs or URLs.
            if counts is not None:
                log.info("Amazon Ads history %s: %s", status, counts)
            return status
        finally:
            await engine.dispose()
    return asyncio.run(run())
