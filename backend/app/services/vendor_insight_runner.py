"""Resume only pending reports that someone has explicitly requested."""
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.vendor_insight import VendorInsight
from app.services.data_extraction import DataExtractionService, VENDOR_MARKETPLACE_MISMATCH
from app.services.extraction_runner import _run_per_account_job, _with_account
from app.services.vendor_insights import resume_vendor_insights


async def due_accounts(db):
    grant = func.encode(func.sha256(func.convert_to(AmazonAccount.sp_api_refresh_token_encrypted, "UTF8")), "hex")
    return list(await db.scalars(
        select(AmazonAccount.id).join(VendorInsight, VendorInsight.account_id == AmazonAccount.id).where(
            AmazonAccount.is_active.is_(True), AmazonAccount.account_type == AccountType.VENDOR,
            AmazonAccount.sp_api_refresh_token_encrypted != "",
            AmazonAccount.sync_error_code.is_distinct_from(VENDOR_MARKETPLACE_MISMATCH),
            VendorInsight.marketplace_id == AmazonAccount.marketplace_id,
            VendorInsight.grant_fingerprint == grant,
            VendorInsight.status == "pending", VendorInsight.poll_after <= datetime.now(timezone.utc),
        ).group_by(AmazonAccount.id).order_by(func.min(VendorInsight.poll_after), AmazonAccount.id).limit(10)
    ))


async def _resume(db, account):
    if not account.is_active or account.account_type != AccountType.VENDOR:
        return 0
    org = await DataExtractionService(db)._load_organization(account)
    return await resume_vendor_insights(db, account, org)


def run_pending_vendor_insights():
    async def one(account_id, session_factory):
        return await _with_account(account_id, session_factory, _resume)

    return _run_per_account_job("Vendor insights", one, due_accounts)
