"""Manage Vendor grant candidates without mixing two authorizations' Retail data."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import exists, select, update

from app.core.security import encrypt_value
from app.models.amazon_account import AccountType, AmazonAccount, SyncStatus
from app.models.inventory import InventoryData
from app.models.order import Order
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData, SellerAsinPeriod
from app.models.user import Organization, OrganizationMember, User, UserRole
from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate
from app.models.vendor_sales_report import RETURN_EVIDENCE_STATUSES, VendorSalesReportRequest


def token_fingerprint(ciphertext):
    return sha256(ciphertext.encode()).hexdigest() if ciphertext else None


async def is_org_admin(db, organization_id, user_id):
    membership = (
        select(OrganizationMember.id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == organization_id,
            User.id == user_id,
            User.is_active.is_(True),
            OrganizationMember.role == UserRole.ADMIN,
        )
    )
    return await db.scalar(select(membership.exists()))


def incumbent_matches(account, group, fingerprint, market, country):
    return (
        account.is_active
        and account.account_type == AccountType.VENDOR
        and account.marketplace_id == market
        and account.marketplace_country == country
        and account.seller_id == group
        and bool(fingerprint)
        and token_fingerprint(account.sp_api_refresh_token_encrypted) == fingerprint
    )


async def lock_vendor_market(db, organization_id):
    # This serializes candidate promotions with a new Vendor OAuth binding in the same organization.
    await db.scalar(select(Organization.id).where(Organization.id == organization_id).with_for_update())


async def locked_account(db, organization_id, account_id):
    return await db.scalar(
        select(AmazonAccount)
        .where(AmazonAccount.organization_id == organization_id, AmazonAccount.id == account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def clear_candidate(candidate, status, code):
    candidate.status = status
    candidate.failure_code = code
    candidate.candidate_token_encrypted = None
    candidate.lease_until = None


async def stage_candidate(db, state, account, returned_group, refresh_token):
    """The callback can stage a grant only for the known failed binding that initiated consent."""
    guard = state.get("vendor_reconnect")
    if not guard or not returned_group or len(returned_group) > 100:
        return None
    org_id = UUID(state["org"])
    actor_id = UUID(state["sub"])
    account = await locked_account(db, org_id, account.id)
    if (
        not account
        or account.sync_error_code != "VENDOR_MARKETPLACE_MISMATCH"
        or not incumbent_matches(
            account,
            guard["group"],
            guard["fingerprint"],
            state["marketplace_id"],
            state["marketplace_country"],
        )
        or returned_group == account.seller_id
        or not await is_org_admin(db, org_id, actor_id)
    ):
        return None
    now = datetime.now(timezone.utc)
    active = await db.scalar(
        select(Candidate)
        .where(Candidate.account_id == account.id, Candidate.status.in_(("pending", "verified")))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if active:
        if active.expires_at <= now:
            clear_candidate(active, "failed", "VENDOR_RECONNECT_EXPIRED")
        elif active.status == "verified" and incumbent_matches(
            account,
            active.prior_partner_id,
            active.incumbent_token_fingerprint,
            active.marketplace_id,
            active.marketplace_country,
        ):
            return active if active.returned_partner_id == returned_group else None
        elif active.consent_nonce == state["jti"]:
            return active
        else:
            clear_candidate(active, "superseded", "VENDOR_RECONNECT_SUPERSEDED")
        await db.flush()
    candidate = Candidate(
        organization_id=org_id,
        account_id=account.id,
        marketplace_id=account.marketplace_id,
        marketplace_country=account.marketplace_country,
        requested_by=actor_id,
        prior_partner_id=account.seller_id,
        returned_partner_id=returned_group,
        incumbent_token_fingerprint=guard["fingerprint"],
        candidate_token_encrypted=encrypt_value(refresh_token),
        consent_nonce=state["jti"],
        status="pending",
        created_at=now,
        expires_at=now + timedelta(days=7),
        report_date=now.date() - timedelta(days=7),
    )
    db.add(candidate)
    await db.commit()
    return candidate


async def prior_callback(db, state, returned_group):
    if not state.get("vendor_reconnect") or not returned_group:
        return None
    prior = await db.scalar(
        select(Candidate).where(
            Candidate.consent_nonce == state["jti"],
            Candidate.organization_id == UUID(state["org"]),
            Candidate.account_id == UUID(state["account_id"]),
            Candidate.returned_partner_id == returned_group,
            Candidate.requested_by == UUID(state["sub"]),
        )
    )
    return prior


async def retire_active_candidates(db, account_id):
    await db.execute(
        update(Candidate)
        .where(Candidate.account_id == account_id, Candidate.status.in_(("pending", "verified")))
        .values(
            status="superseded",
            candidate_token_encrypted=None,
            lease_until=None,
            failure_code="VENDOR_RECONNECT_SUPERSEDED",
        )
    )


async def require_account_admin(db, organization_id, actor_id, account_id):
    if not await is_org_admin(db, organization_id, actor_id):
        raise HTTPException(403, "Administrator role required")
    if not await db.scalar(
        select(AmazonAccount.id).where(
            AmazonAccount.id == account_id,
            AmazonAccount.organization_id == organization_id,
            AmazonAccount.account_type == AccountType.VENDOR,
        )
    ):
        raise HTTPException(404, "Account not found")


async def latest_candidate(db, organization_id, account_id):
    return await db.scalar(
        select(Candidate)
        .where(Candidate.account_id == account_id, Candidate.organization_id == organization_id)
        .order_by(Candidate.created_at.desc(), Candidate.id.desc())
        .limit(1)
    )


async def has_retail_history(db, account_id):
    # Source-reported zeros are evidence. Catalogue and Ads are independently authorized and identified.
    sources = (SalesData, InventoryData, Order, ReturnData, SellerAsinPeriod)
    queries = [exists().where(table.account_id == account_id) for table in sources]
    queries.append(
        exists().where(
            VendorSalesReportRequest.account_id == account_id,
            VendorSalesReportRequest.retired_by_candidate_id.is_(None),
            VendorSalesReportRequest.status.in_(("completed", *RETURN_EVIDENCE_STATUSES)),
        )
    )
    return any((await db.execute(select(*queries))).one())


async def activate_candidate(db, organization_id, account_id, candidate_id, actor_id):
    await require_account_admin(db, organization_id, actor_id, account_id)
    await lock_vendor_market(db, organization_id)
    account = await locked_account(db, organization_id, account_id)
    candidate = await db.scalar(
        select(Candidate)
        .where(
            Candidate.organization_id == organization_id,
            Candidate.account_id == account_id,
            Candidate.id == candidate_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not account or not candidate:
        raise HTTPException(404, "Vendor reconnection not found")
    if candidate.status == "activated":
        return candidate
    now = datetime.now(timezone.utc)
    if candidate.status in ("pending", "verified") and candidate.expires_at <= now:
        clear_candidate(candidate, "failed", "VENDOR_RECONNECT_EXPIRED")
        await db.commit()
        raise HTTPException(409, "VENDOR_RECONNECT_EXPIRED")
    if (
        candidate.status != "verified"
        or not candidate.verified_at
        or not candidate.sales_verified_at
        or not candidate.inventory_verified_at
        or not candidate.sales_report_id
        or not candidate.inventory_report_id
        or candidate.sales_report_id == candidate.inventory_report_id
        or (not candidate.rejected_sales_report_id and candidate.sales_verified_date not in (None, candidate.report_date))
        or (candidate.rejected_sales_report_id and (
            candidate.rejected_sales_report_id in {candidate.sales_report_id, candidate.inventory_report_id}
            or not candidate.sales_verified_date
            or not 1 <= (candidate.report_date - candidate.sales_verified_date).days <= 7
        ))
        or not candidate.candidate_token_encrypted
    ):
        raise HTTPException(409, "VENDOR_RECONNECT_NOT_VERIFIED")
    if not incumbent_matches(
        account,
        candidate.prior_partner_id,
        candidate.incumbent_token_fingerprint,
        candidate.marketplace_id,
        candidate.marketplace_country,
    ):
        clear_candidate(candidate, "failed", "VENDOR_RECONNECT_STALE_BINDING")
        await db.commit()
        raise HTTPException(409, "VENDOR_RECONNECT_STALE_BINDING")
    if await db.scalar(
        select(
            exists().where(
                AmazonAccount.id != account_id,
                AmazonAccount.organization_id == organization_id,
                AmazonAccount.marketplace_id == candidate.marketplace_id,
                AmazonAccount.seller_id == candidate.returned_partner_id,
            )
        )
    ):
        raise HTTPException(409, "VENDOR_RECONNECT_GROUP_CONFLICT")
    if await has_retail_history(db, account_id):
        raise HTTPException(409, "VENDOR_RECONNECT_RETAIL_HISTORY")
    if account.sync_status == SyncStatus.SYNCING or account.last_backfill_status == "running":
        raise HTTPException(409, "VENDOR_RECONNECT_SYNC_IN_PROGRESS")
    # Preserve the old reports' original outcomes, including the scope of each SOURCING-only decision.
    await db.execute(
        update(VendorSalesReportRequest)
        .where(
            VendorSalesReportRequest.account_id == account_id,
            VendorSalesReportRequest.retired_by_candidate_id.is_(None),
        )
        .values(retired_by_candidate_id=candidate.id, poll_lease_until=None)
    )
    account.sp_api_refresh_token_encrypted = candidate.candidate_token_encrypted
    account.seller_id = candidate.returned_partner_id
    account.sync_status = SyncStatus.SYNCING
    account.sync_error_code = account.sync_error_kind = account.sync_error_message = None
    # The normal recovery sweep resumes this window if the process exits between commit and dispatch.
    from app.models.amazon_account import BackfillStatus
    from app.services.extraction_runner import (
        VENDOR_BACKFILL_MAX_MONTHS,
        _resolve_backfill_window,
        initial_sync_in_thread,
    )

    start, end = _resolve_backfill_window(
        VENDOR_BACKFILL_MAX_MONTHS, max_months=VENDOR_BACKFILL_MAX_MONTHS, today=now.date()
    )
    account.last_backfill_status = BackfillStatus.RUNNING.value
    account.last_backfill_started_at = now
    account.last_backfill_completed_at = None
    account.last_backfill_error = None
    account.last_backfill_range_start, account.last_backfill_range_end = start, end
    candidate.activated_at = now
    candidate.activated_by = actor_id
    clear_candidate(candidate, "activated", None)
    await db.commit()
    initial_sync_in_thread(account_id)
    return candidate
