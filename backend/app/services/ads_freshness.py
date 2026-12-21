"""Reconcile the daily advertising refresh against its existing durable receipts."""
from collections import defaultdict
from datetime import datetime, timezone, timedelta

from sqlalchemy import select, tuple_

from app.models.advertising import AdvertisingReportRequest as Receipt, AdvertisingReportRetry as Retry
from app.models.amazon_account import AmazonAccount, SyncStatus
from app.services.data_extraction import ADS_REPORT_MAX_WINDOW_DAYS, ADS_REPORTS_BY_PRODUCT

FORMATS = frozenset(r for formats in ADS_REPORTS_BY_PRODUCT.values() for r in formats)
WIDTH = timedelta(days=ADS_REPORT_MAX_WINDOW_DAYS - 1)


def _utc(value):
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def summarize(account, receipts, retries):
    """Only the current grant, generation, and exact rolling window can resolve an alert."""
    started = _utc(account.last_sync_started_at)
    end = started.date()
    start = end - WIDTH
    latest = {}
    completed = {}
    for r in receipts:
        if r.report_type not in FORMATS or r.profile_id != account.advertising_profile_id or r.account_id != account.id:
            continue
        if r.status == "completed" and r.end_date <= end:
            completed[r.report_type] = max(completed.get(r.report_type, r.end_date), r.end_date)
        if (r.start_date, r.end_date) != (start, end) or _utc(r.requested_at) < started:
            continue
        old = latest.get(r.report_type)
        if old is None or (r.requested_at, r.id) > (old.requested_at, old.id):
            latest[r.report_type] = r
    waiting = {r.report_type for r in retries if r.account_id == account.id
               and r.profile_id == account.advertising_profile_id and r.report_type in FORMATS
               and (r.start_date, r.end_date) == (start, end)}
    waiting.update(k for k, r in latest.items() if r.status == "pending")
    done = {k for k, r in latest.items() if r.status == "completed"} - waiting
    return dict(window_end=end, completed=len(done), expected=len(FORMATS),
                pending=len(waiting), missing=sorted(FORMATS - waiting - done),
                latest_common_end=min(completed.values()) if len(completed) == len(FORMATS) else None,
                completed_at=max((_utc(latest[k].last_checked_at) for k in done
                                  if latest[k].last_checked_at), default=None))


def reconcile(account, state):
    """Remove only a proven recovered Ads warning, keeping concurrent failures intact."""
    if (state["completed"] != len(FORMATS) or not account.sync_error_message
            or account.sync_status != SyncStatus.SUCCESS or account.sync_error_kind != "warning"):
        return False
    end = state["window_end"]
    prefixes = [
        f"Advertising sync warning for {account.account_name}: {detail} for {account.account_name} "
        f"({end - WIDTH}..{end}): "
        for detail in ("All advertising reports failed", "Advertising reports deferred")
    ]
    entries = account.sync_error_message.split(" | ")
    remaining = [m for m in entries if not any(m.startswith(prefix) and
                 set(m[len(prefix):].split(", ")) == FORMATS for prefix in prefixes)]
    if entries == remaining:
        return False
    account.sync_error_message = " | ".join(remaining) or None
    if not remaining:
        account.sync_error_kind = account.sync_error_code = None
    elif not account.sync_error_code or account.sync_error_code in {"ADS_ALL_REPORTS_FAILED", "ADS_REPORTS_DEFERRED"}:
        from app.services.data_extraction import catalog_warning_code
        account.sync_error_code = catalog_warning_code(remaining[0]) or "SYNC_WARNING"
    return True


async def read_states(db, accounts):
    if not accounts:
        return {}
    scopes = [(a.id, a.advertising_profile_id) for a in accounts]
    lower = min(_utc(a.last_sync_started_at).date() for a in accounts) - WIDTH
    # Limit reads to recent rolling windows. Historical backfills must not
    # resolve a failure from this morning, even if their end dates agree.
    by_account, queued = defaultdict(list), defaultdict(list)
    for model, dest in ((Receipt, by_account), (Retry, queued)):
        rows = await db.scalars(select(model).where(
            tuple_(model.account_id, model.profile_id).in_(scopes),
            model.end_date >= lower,
            model.end_date - model.start_date == WIDTH.days,
            model.report_type.in_(FORMATS),
        ))
        for row in rows:
            dest[row.account_id].append(row)
    return {a.id: summarize(a, by_account[a.id], queued[a.id]) for a in accounts}


async def attach_ads_freshness(db, accounts):
    from app.schemas.account import AdsRefresh

    scopes = [a for a in accounts if a.is_active and a.has_advertising_refresh_token
              and a.advertising_profile_id and a.last_sync_started_at]
    states = await read_states(db, scopes)
    for account in scopes:
        state = states[account.id]
        account.ads_refresh = AdsRefresh(**state)
        reconcile(account, state)


async def reconcile_recovered_ads(db, account_id, profile_id):
    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.advertising_profile_id == profile_id,
        AmazonAccount.is_active.is_(True), AmazonAccount.advertising_refresh_token_encrypted != "",
        AmazonAccount.last_sync_started_at.is_not(None), AmazonAccount.sync_status == SyncStatus.SUCCESS,
        AmazonAccount.sync_error_kind == "warning",
        AmazonAccount.sync_error_message.contains("Advertising sync warning"),
    ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if account is not None:
        state = (await read_states(db, [account]))[account.id]
        return reconcile(account, state)
    return False
