"""Reports and data endpoints."""
import asyncio
from typing import List, Optional
from datetime import date, datetime, time as dt_time, timedelta, timezone
from uuid import UUID
from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import and_, select, func, Date, cast
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, CurrentOrganization, DbSession
from app.config import settings
from app.models.amazon_account import AmazonAccount
from app.models.order import Order, OrderItem
from app.models.scheduled_report import ScheduledReport, ScheduledReportRun
from app.models.sales_data import SalesData
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale, total_order_items_expr
from app.models.inventory import InventoryData
from app.models.product import Product
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics
from app.schemas.report import (
    SalesDataResponse, SalesDataAggregated,
    OrderListResponse, OrderResponse,
    InventoryDataResponse, AdvertisingMetricsResponse,
    ScheduledReportCreate, ScheduledReportResponse,
    QuarterlyReportRequest, ScheduledReportRunResponse, ScheduledReportUpdate,
)
from app.services.quarterly_report.data import QuarterScope
from app.services.quarterly_report.service import (
    PPTX_CONTENT_TYPE,
    generate_quarterly_deck,
    quarterly_filename,
)
from app.services.scheduled_report_service import (
    ScheduledReportService,
    enqueue_scheduled_run_processing,
    scheduled_report_run_to_response,
    scheduled_report_to_response,
)

router = APIRouter()


def _broker_reachable() -> bool:
    """Best-effort fallback for deployments using Celery beat."""
    try:
        from kombu import Connection

        with Connection(settings.CELERY_BROKER_URL, connect_timeout=1) as conn:
            conn.ensure_connection(max_retries=0, timeout=1)
        return True
    except Exception:
        return False


def _report_worker_available(scheduler) -> bool:
    """Prefer a live report scan on this app before probing the Celery broker."""
    if scheduler is not None:
        from apscheduler.schedulers.base import STATE_RUNNING

        # APScheduler's 'running' property is also true while paused.
        if scheduler.state == STATE_RUNNING:
            scan = scheduler.get_job("scheduled-report-scan")
            if scan is not None and scan.next_run_time is not None:
                return True
    return _broker_reachable()


def _check_sender_verified() -> Optional[bool]:
    """Best-effort, non-sending check that the configured sender can deliver.

    Returns True/False when SendGrid's verified-senders API gives a clear
    answer, or None when it can't be determined. Never raises.
    """
    if not settings.SENDGRID_API_KEY:
        return None
    try:
        from app.services.notification_service import NotificationService

        service = NotificationService(sendgrid_api_key=settings.SENDGRID_API_KEY)
        return service.check_sender_verified(settings.SENDGRID_FROM_EMAIL)
    except Exception:
        return None


async def _last_delivery_error(db: DbSession, organization_id) -> Optional[str]:
    """Surface the error from the most recent failed delivery, if any.

    Used as an honest fallback so the UI can show that sends are currently
    failing even when a live sender check is inconclusive. Never raises.
    """
    try:
        query = (
            select(ScheduledReportRun.error_message)
            .where(
                ScheduledReportRun.organization_id == organization_id,
                ScheduledReportRun.delivery_status.in_(("failed", "not_configured")),
                ScheduledReportRun.error_message.isnot(None),
            )
            .order_by(ScheduledReportRun.triggered_at.desc())
            .limit(1)
        )
        result = await db.execute(query)
        return result.scalar_one_or_none()
    except Exception:
        return None


@router.get("/email-status")
async def get_reports_email_status(
    request: Request,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Expose email/worker readiness so the UI can warn without exposing secrets.

    ``email_configured`` means "a SendGrid key is present". ``sender_verified``
    is the honest signal of whether a real send can actually succeed: it is the
    result of a cheap, read-only SendGrid check (no live email sent), falling
    back to None when unknown. ``email_status_message`` carries a human-readable
    reason (e.g. an unverified sender or the last delivery error) for the UI.
    """
    configured = bool(settings.SENDGRID_API_KEY)
    from_email = settings.SENDGRID_FROM_EMAIL

    sender_verified: Optional[bool] = None
    message: Optional[str] = None
    if configured:
        sender_verified = _check_sender_verified()
        if sender_verified is False:
            message = (
                f"Mittente {from_email} non verificato su SendGrid: "
                "gli invii falliranno finché la Sender Identity non è verificata."
            )
        elif sender_verified is None:
            # Live check inconclusive — surface the last real failure if we have one.
            message = await _last_delivery_error(db, organization.id)
    else:
        message = "Invio email non configurato: chiave SendGrid mancante sul server."

    return {
        "email_configured": configured,
        "from_email": from_email,
        "worker_available": await asyncio.to_thread(
            _report_worker_available, getattr(request.app.state, "scheduler", None)
        ),
        # Honest "can it actually send?" signal: True/False/None (unknown).
        "sender_verified": sender_verified,
        "email_status_message": message,
    }


@router.get("/sales", response_model=List[SalesDataResponse])
async def get_sales_data(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default_factory=lambda: date.today() - timedelta(days=29)),
    end_date: date = Query(default_factory=lambda: date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    asins: Optional[List[str]] = Query(default=None),
    limit: int = Query(default=1000, le=10000),
    offset: int = Query(default=0),
):
    """Get sales data for specified date range."""
    # Get organization's accounts
    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))

    query = (
        select(SalesData, AmazonAccount.account_type)
        .join(AmazonAccount, AmazonAccount.id == SalesData.account_id)
        .where(
            SalesData.account_id.in_(accounts_query),
            SalesData.asin != DAILY_TOTAL_ASIN,
            SalesData.date >= start_date,
            SalesData.date <= end_date,
        )
        .order_by(SalesData.date.desc(), SalesData.asin)
        .limit(limit)
        .offset(offset)
    )

    if asins:
        query = query.where(SalesData.asin.in_(asins))

    result = await db.execute(query)
    from app.models.amazon_account import AccountType
    records = []
    for data, account_type in result.all():
        record = SalesDataResponse.model_validate(data)
        if account_type == AccountType.VENDOR:
            record.total_order_items = None
        records.append(record)
    return records


@router.get("/sales/aggregated", response_model=List[SalesDataAggregated])
async def get_sales_aggregated(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default_factory=lambda: date.today() - timedelta(days=29)),
    end_date: date = Query(default_factory=lambda: date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    group_by: str = Query(default="day", pattern="^(day|week|month)$"),
):
    """Get aggregated sales data."""
    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))

    if group_by == "week":
        period_expr = cast(func.date_trunc("week", SalesData.date), Date)
    elif group_by == "month":
        period_expr = cast(func.date_trunc("month", SalesData.date), Date)
    else:
        period_expr = SalesData.date

    query = (
        select(
            period_expr.label("period_date"),
            func.sum(display_units_expr()).label("total_units"),
            func.sum(display_revenue_expr()).label("total_sales"),
            total_order_items_expr().label("total_orders"),
            SalesData.currency,
            func.count(SalesData.shipped_revenue).label("shipped_account_days"),
            func.count(display_revenue_expr()).label("reported_account_days"),
        )
        .where(
            SalesData.account_id.in_(accounts_query),
            SalesData.asin == DAILY_TOTAL_ASIN,
            has_display_sale(),
            SalesData.date >= start_date,
            SalesData.date <= end_date,
        )
        .group_by(period_expr, SalesData.currency)
        .order_by(period_expr)
    )

    result = await db.execute(query)
    rows = result.all()

    return [
        SalesDataAggregated(
            date=row.period_date,
            total_units=row.total_units,
            total_sales=row.total_sales,
            total_orders=row.total_orders,
            currency=row.currency or "EUR",
            shipped_account_days=row.shipped_account_days,
            reported_account_days=row.reported_account_days,
        )
        for row in rows
    ]


@router.get("/orders", response_model=OrderListResponse)
async def get_orders_report(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default_factory=lambda: date.today() - timedelta(days=29)),
    end_date: date = Query(default_factory=lambda: date.today()),
    account_id: Optional[UUID] = Query(default=None),
    order_status: Optional[str] = Query(default=None),
    asin: Optional[str] = Query(default=None, min_length=1, max_length=20),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Get persisted order-level data with filters and pagination."""
    if start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )

    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_id:
        accounts_query = accounts_query.where(AmazonAccount.id == account_id)

    start_datetime = datetime.combine(start_date, dt_time.min).replace(tzinfo=timezone.utc)
    end_datetime = datetime.combine(end_date + timedelta(days=1), dt_time.min).replace(tzinfo=timezone.utc)

    filters = [
        Order.account_id.in_(accounts_query),
        Order.purchase_date >= start_datetime,
        Order.purchase_date < end_datetime,
    ]
    if order_status:
        filters.append(Order.order_status == order_status)

    items_query = select(Order).options(selectinload(Order.items)).where(*filters)
    count_query = select(func.count(Order.id)).where(*filters)

    if asin:
        items_query = items_query.join(OrderItem).where(OrderItem.asin == asin).distinct()
        count_query = (
            select(func.count(func.distinct(Order.id)))
            .select_from(Order)
            .join(OrderItem)
            .where(*filters, OrderItem.asin == asin)
        )

    items_query = (
        items_query
        .order_by(Order.purchase_date.desc(), Order.id.desc())
        .offset(offset)
        .limit(limit)
    )

    result = await db.execute(items_query)
    total = (await db.execute(count_query)).scalar_one()
    orders = result.scalars().unique().all()

    return OrderListResponse(
        items=[OrderResponse.model_validate(order) for order in orders],
        total=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(orders) < total,
    )


@router.get("/inventory", response_model=List[InventoryDataResponse])
async def get_inventory_data(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    snapshot_date: Optional[date] = Query(default=None),
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    account_id: Optional[UUID] = Query(default=None),
    account_ids: Optional[List[UUID]] = Query(default=None),
    asin: Optional[str] = Query(default=None),
    asins: Optional[List[str]] = Query(default=None),
    low_stock_only: bool = Query(default=False),
    limit: int = Query(default=1000, le=10000),
):
    """Get inventory data."""
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date cannot be after end_date",
        )

    selected_account_ids = []
    if account_id:
        selected_account_ids.append(account_id)
    if account_ids:
        selected_account_ids.extend(account_ids)

    selected_asins = []
    if asin:
        selected_asins.append(asin)
    if asins:
        selected_asins.extend(asins)

    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if selected_account_ids:
        accounts_query = accounts_query.where(
            AmazonAccount.id.in_(list(dict.fromkeys(selected_account_ids)))
        )

    from app.services.inventory_metrics import available_inventory_expr, latest_inventory_dates

    query = (select(InventoryData, Product.title)
             .join(AmazonAccount, AmazonAccount.id == InventoryData.account_id)
             .outerjoin(Product, and_(Product.account_id == InventoryData.account_id, Product.asin == InventoryData.asin))
             .where(InventoryData.account_id.in_(accounts_query)))

    if snapshot_date:
        query = query.where(InventoryData.snapshot_date == snapshot_date)
    elif start_date or end_date:
        if start_date:
            query = query.where(InventoryData.snapshot_date >= start_date)
        if end_date:
            query = query.where(InventoryData.snapshot_date <= end_date)
    else:
        latest = latest_inventory_dates(accounts_query)
        query = query.join(latest, and_(latest.c.account_id == InventoryData.account_id,
                                        latest.c.snapshot_date == InventoryData.snapshot_date))

    if selected_asins:
        query = query.where(InventoryData.asin.in_(list(dict.fromkeys(selected_asins))))

    if low_stock_only:
        query = query.where(available_inventory_expr() < 10)

    query = query.order_by(InventoryData.snapshot_date.desc(), InventoryData.asin).limit(limit)

    result = await db.execute(query)
    rows = []
    for row, title in result.all():
        row.title = title
        rows.append(row)
    return rows


@router.get("/advertising", response_model=List[AdvertisingMetricsResponse])
async def get_advertising_data(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    start_date: date = Query(default_factory=lambda: date.today() - timedelta(days=29)),
    end_date: date = Query(default_factory=lambda: date.today()),
    account_ids: Optional[List[UUID]] = Query(default=None),
    campaign_types: Optional[List[str]] = Query(default=None),
    limit: int = Query(default=1000, le=10000),
    offset: int = Query(default=0, ge=0),
):
    """Get advertising performance data in the campaign's console window."""
    from app.services.ads_attribution import console_metric, console_sales, console_units
    from app.services.catalog_service import _marketplace_currency
    if start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )

    accounts_query = select(AmazonAccount.id).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        accounts_query = accounts_query.where(AmazonAccount.id.in_(account_ids))

    query = (
        select(
            AdvertisingMetrics,
            AdvertisingCampaign.account_id,
            AmazonAccount.marketplace_country,
            console_sales(AdvertisingMetrics).label("native_sales"),
            console_units(AdvertisingMetrics).label("native_units"),
            console_metric(AdvertisingMetrics, AdvertisingMetrics.attributed_orders,
                           AdvertisingMetrics.attributed_orders_14d).label("native_orders"),
            AdvertisingCampaign.campaign_id.label("external_campaign_id"),
            AdvertisingCampaign.campaign_name,
            AdvertisingCampaign.campaign_type,
        )
        .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
        .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
        .where(
            AdvertisingCampaign.account_id.in_(accounts_query),
            AdvertisingMetrics.date >= start_date,
            AdvertisingMetrics.date <= end_date,
        )
        .order_by(AdvertisingMetrics.date.desc(), AdvertisingMetrics.id.desc())
        .offset(offset)
        .limit(limit)
    )
    if campaign_types:
        query = query.where(
            AdvertisingCampaign.campaign_type.in_(list(dict.fromkeys(campaign_types)))
        )

    result = await db.execute(query)
    rows = result.all()

    return [
        AdvertisingMetricsResponse(
            id=row.AdvertisingMetrics.id,
            account_id=row.account_id,
            campaign_id=row.external_campaign_id,
            campaign_name=row.campaign_name or "",
            campaign_type=row.campaign_type or "",
            date=row.AdvertisingMetrics.date,
            impressions=row.AdvertisingMetrics.impressions,
            clicks=row.AdvertisingMetrics.clicks,
            cost=row.AdvertisingMetrics.cost,
            currency=_marketplace_currency(row.marketplace_country),
            attributed_sales=row.native_sales,
            attributed_units=row.native_units,
            attributed_orders=row.native_orders,
            attributed_sales_7d=row.AdvertisingMetrics.attributed_sales_7d,
            attributed_units_ordered_7d=row.AdvertisingMetrics.attributed_units_ordered_7d,
            ctr=row.AdvertisingMetrics.ctr,
            cpc=row.AdvertisingMetrics.cpc,
            acos=row.AdvertisingMetrics.cost * 100 / row.native_sales if row.native_sales else None,
            roas=row.native_sales / row.AdvertisingMetrics.cost if row.AdvertisingMetrics.cost and row.native_sales is not None else None,
        )
        for row in rows
    ]


@router.post("/quarterly")
async def generate_quarterly_report(
    payload: QuarterlyReportRequest,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Generate the quarterly business review deck (PPTX) for the selected scope."""
    account_ids = list(dict.fromkeys(payload.account_ids))
    found = (
        await db.execute(
            select(AmazonAccount.id).where(
                AmazonAccount.organization_id == organization.id,
                AmazonAccount.id.in_(account_ids),
            )
        )
    ).scalars().all()
    if len(set(found)) != len(account_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    scope = QuarterScope(
        organization_id=organization.id,
        account_ids=account_ids,
        year=payload.year,
        quarter=payload.quarter,
        brand=payload.brand,
        category=payload.category,
        asins=payload.asins,
        language=payload.language,
        presentation_mode=payload.presentation_mode,
    )
    try:
        deck = await generate_quarterly_deck(db, scope)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    filename = quarterly_filename(payload.year, payload.quarter, presentation_mode=payload.presentation_mode)
    return Response(
        content=deck,
        media_type=PPTX_CONTENT_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/schedules", response_model=List[ScheduledReportResponse])
async def list_report_schedules(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """List scheduled reports for the organization."""
    service = ScheduledReportService(db)
    schedules = await service.list_schedules(organization.id)
    return [scheduled_report_to_response(schedule) for schedule in schedules]


@router.post("/schedules", response_model=ScheduledReportResponse, status_code=status.HTTP_201_CREATED)
async def create_report_schedule(
    schedule_in: ScheduledReportCreate,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Create a new scheduled report."""
    service = ScheduledReportService(db)
    try:
        schedule = await service.create_schedule(organization, current_user.id, schedule_in)
        await db.commit()
        await db.refresh(schedule)
        return scheduled_report_to_response(schedule)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/schedules/{schedule_id}", response_model=ScheduledReportResponse)
async def get_report_schedule(
    schedule_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Get a single scheduled report."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    return scheduled_report_to_response(schedule)


@router.put("/schedules/{schedule_id}", response_model=ScheduledReportResponse)
async def update_report_schedule(
    schedule_id: UUID,
    schedule_in: ScheduledReportUpdate,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Update a scheduled report."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    try:
        updated = await service.update_schedule(schedule, organization, schedule_in)
        await db.commit()
        await db.refresh(updated)
        return scheduled_report_to_response(updated)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_report_schedule(
    schedule_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Delete a scheduled report and its run history."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    await service.delete_schedule(schedule)
    await db.commit()


@router.post("/schedules/{schedule_id}/toggle", response_model=ScheduledReportResponse)
async def toggle_report_schedule(
    schedule_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    enabled: bool = Query(...),
):
    """Enable or disable a scheduled report."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    updated = await service.toggle_schedule(schedule, enabled)
    await db.commit()
    await db.refresh(updated)
    return scheduled_report_to_response(updated)


@router.get("/schedules/{schedule_id}/runs", response_model=List[ScheduledReportRunResponse])
async def list_report_schedule_runs(
    schedule_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    limit: int = Query(default=20, ge=1, le=100),
):
    """List execution history for a scheduled report."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    runs = await service.list_runs(schedule_id, organization.id, limit=limit)
    return [scheduled_report_run_to_response(run) for run in runs]


@router.post("/schedules/{schedule_id}/run-now", response_model=ScheduledReportRunResponse)
async def run_report_schedule_now(
    schedule_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Create and enqueue an immediate scheduled report run."""
    service = ScheduledReportService(db)
    schedule = await service.get_schedule(schedule_id, organization.id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report not found")
    run = await service.create_run(schedule)
    await db.commit()
    enqueue_scheduled_run_processing(str(run.id))
    await db.refresh(run)
    return scheduled_report_run_to_response(run)


@router.get("/schedules/runs/{run_id}/download")
async def download_report_schedule_run(
    run_id: UUID,
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
):
    """Download the artifact produced by a scheduled report run."""
    service = ScheduledReportService(db)
    run = await service.get_run(run_id, organization.id)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled report run not found")
    if not run.artifact_data:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Report artifact is not ready")
    filename = run.artifact_filename or f"scheduled-report-{run.id}"
    return StreamingResponse(
        iter([run.artifact_data]),
        media_type=run.artifact_content_type or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
