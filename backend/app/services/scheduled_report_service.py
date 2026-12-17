"""Services for scheduled operational reports."""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import defer

from app.config import settings
from app.models.amazon_account import AmazonAccount
from app.models.scheduled_report import ScheduledReport, ScheduledReportRun
from app.models.user import Organization
from app.schemas.report import (
    ScheduledReportCreate,
    ScheduledReportParameters,
    ScheduledReportResponse,
    ScheduledReportRunResponse,
    ScheduledReportUpdate,
)
from app.services.export_service import ExportService
from app.services.quarterly_report.data import QuarterScope, quarter_bounds
from app.services.quarterly_report.service import (
    PPTX_CONTENT_TYPE,
    generate_quarterly_deck,
    quarterly_filename,
)
from app.services.scheduled_report_pdf_service import ScheduledOperationalPdfBuilder
from app.services.scheduled_report_utils import compute_next_run_at, resolve_report_period, utcnow

logger = logging.getLogger(__name__)

STUCK_RUN_THRESHOLD = timedelta(minutes=30)


def _download_only(run: ScheduledReportRun) -> bool:
    """The queued run owns the delivery choice, even after the schedule is edited."""
    return not run.recipients_snapshot and run.report_types_snapshot == ["quarterly_review"]


def _filename_slug(name: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "_" for ch in name).strip("_")[:48] or "report"


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _serialize_parameters(parameters: dict[str, Any]) -> ScheduledReportParameters:
    return ScheduledReportParameters(**(parameters or {}))


def scheduled_report_to_response(schedule: ScheduledReport) -> ScheduledReportResponse:
    """Serialize a scheduled report model."""
    return ScheduledReportResponse(
        id=str(schedule.id),
        name=schedule.name,
        report_types=list(schedule.report_types or []),
        frequency=schedule.frequency,
        format=schedule.format,
        timezone=schedule.timezone,
        account_ids=list(schedule.account_ids or []),
        recipients=list(schedule.recipients or []),
        parameters=_serialize_parameters(schedule.parameters or {}),
        schedule_config=schedule.schedule_config or {},
        is_enabled=schedule.is_enabled,
        last_run_at=_iso(schedule.last_run_at),
        last_run_status=schedule.last_run_status,
        next_run_at=_iso(schedule.next_run_at),
        created_at=_iso(schedule.created_at) or "",
        updated_at=_iso(schedule.updated_at) or "",
    )


def scheduled_report_run_to_response(run: ScheduledReportRun) -> ScheduledReportRunResponse:
    """Serialize a scheduled report run model."""
    return ScheduledReportRunResponse(
        id=str(run.id),
        scheduled_report_id=str(run.scheduled_report_id),
        status=run.status,
        generation_status=run.generation_status,
        delivery_status=run.delivery_status,
        progress_step=run.progress_step,
        error_message=run.error_message,
        triggered_at=run.triggered_at.isoformat(),
        period_start=run.period_start.isoformat(),
        period_end=run.period_end.isoformat(),
        completed_at=_iso(run.completed_at),
        artifact_filename=run.artifact_filename,
        download_ready=bool(run.artifact_data_compressed),
        recipients=list(run.recipients_snapshot or []),
    )


class ScheduledReportService:
    """CRUD and orchestration for scheduled reports."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def _validate_accounts(self, organization_id: UUID, account_ids: list[UUID]) -> list[str]:
        if not account_ids:
            return []
        result = await self.db.execute(
            select(AmazonAccount.id).where(
                AmazonAccount.organization_id == organization_id,
                AmazonAccount.id.in_(account_ids),
            )
        )
        found = {row[0] for row in result.all()}
        missing = [account_id for account_id in account_ids if account_id not in found]
        if missing:
            raise ValueError("One or more account IDs are invalid")
        return [str(account_id) for account_id in account_ids]

    async def _persist_org_timezone(self, organization: Organization, timezone_name: str) -> None:
        current = dict(organization.settings or {})
        if current.get("timezone") != timezone_name:
            current["timezone"] = timezone_name
            organization.settings = current

    async def list_schedules(self, organization_id: UUID) -> list[ScheduledReport]:
        result = await self.db.execute(
            select(ScheduledReport)
            .where(ScheduledReport.organization_id == organization_id)
            .order_by(ScheduledReport.created_at.desc())
        )
        return result.scalars().unique().all()

    async def get_schedule(self, schedule_id: UUID, organization_id: UUID) -> Optional[ScheduledReport]:
        result = await self.db.execute(
            select(ScheduledReport).where(
                ScheduledReport.id == schedule_id,
                ScheduledReport.organization_id == organization_id,
            )
        )
        return result.scalar_one_or_none()

    async def create_schedule(
        self,
        organization: Organization,
        user_id: UUID,
        payload: ScheduledReportCreate,
    ) -> ScheduledReport:
        account_ids = await self._validate_accounts(organization.id, payload.account_ids)
        await self._persist_org_timezone(organization, payload.timezone)

        next_run_at = compute_next_run_at(payload.frequency, payload.schedule_config, payload.timezone)
        schedule = ScheduledReport(
            organization_id=organization.id,
            created_by_id=user_id,
            name=payload.name.strip(),
            report_types=list(payload.report_types),
            frequency=payload.frequency,
            format=payload.format,
            timezone=payload.timezone,
            account_ids=account_ids,
            recipients=[str(email) for email in payload.recipients],
            parameters=payload.parameters.model_dump(),
            schedule_config=payload.schedule_config,
            is_enabled=payload.is_enabled,
            next_run_at=next_run_at if payload.is_enabled else None,
        )
        self.db.add(schedule)
        await self.db.flush()
        await self.db.refresh(schedule)
        return schedule

    async def update_schedule(
        self,
        schedule: ScheduledReport,
        organization: Organization,
        payload: ScheduledReportUpdate,
    ) -> ScheduledReport:
        current = ScheduledReportCreate(
            name=payload.name if payload.name is not None else schedule.name,
            report_types=payload.report_types if payload.report_types is not None else list(schedule.report_types),
            frequency=payload.frequency if payload.frequency is not None else schedule.frequency,
            format=payload.format if payload.format is not None else schedule.format,
            timezone=payload.timezone if payload.timezone is not None else schedule.timezone,
            account_ids=[UUID(account_id) for account_id in (
                [str(account_id) for account_id in payload.account_ids] if payload.account_ids is not None else schedule.account_ids
            )],
            recipients=payload.recipients if payload.recipients is not None else list(schedule.recipients),
            parameters=payload.parameters if payload.parameters is not None else _serialize_parameters(schedule.parameters or {}),
            schedule_config=payload.schedule_config if payload.schedule_config is not None else (schedule.schedule_config or {}),
            is_enabled=payload.is_enabled if payload.is_enabled is not None else schedule.is_enabled,
        )

        schedule.name = current.name.strip()
        schedule.report_types = list(current.report_types)
        schedule.frequency = current.frequency
        schedule.format = current.format
        schedule.timezone = current.timezone
        schedule.account_ids = await self._validate_accounts(organization.id, current.account_ids)
        schedule.recipients = [str(email) for email in current.recipients]
        schedule.parameters = current.parameters.model_dump()
        schedule.schedule_config = current.schedule_config
        schedule.is_enabled = current.is_enabled
        schedule.next_run_at = (
            compute_next_run_at(schedule.frequency, schedule.schedule_config, schedule.timezone)
            if schedule.is_enabled
            else None
        )
        await self._persist_org_timezone(organization, current.timezone)
        await self.db.flush()
        await self.db.refresh(schedule)
        return schedule

    async def toggle_schedule(self, schedule: ScheduledReport, enabled: bool) -> ScheduledReport:
        schedule.is_enabled = enabled
        schedule.next_run_at = (
            compute_next_run_at(schedule.frequency, schedule.schedule_config, schedule.timezone)
            if enabled
            else None
        )
        await self.db.flush()
        await self.db.refresh(schedule)
        return schedule

    async def delete_schedule(self, schedule: ScheduledReport) -> None:
        await self.db.delete(schedule)
        await self.db.flush()

    async def list_runs(self, schedule_id: UUID, organization_id: UUID, limit: int = 20) -> list[ScheduledReportRun]:
        result = await self.db.execute(
            select(ScheduledReportRun)
            .where(
                ScheduledReportRun.scheduled_report_id == schedule_id,
                ScheduledReportRun.organization_id == organization_id,
            )
            .order_by(ScheduledReportRun.triggered_at.desc())
            .limit(limit)
        )
        return result.scalars().all()

    async def get_run(self, run_id: UUID, organization_id: UUID) -> Optional[ScheduledReportRun]:
        result = await self.db.execute(
            select(ScheduledReportRun).where(
                ScheduledReportRun.id == run_id,
                ScheduledReportRun.organization_id == organization_id,
            )
        )
        return result.scalar_one_or_none()

    async def create_run(self, schedule: ScheduledReport, reference_time: Optional[datetime] = None) -> ScheduledReportRun:
        period_start, period_end = resolve_report_period(schedule.frequency, schedule.timezone, reference_time)
        account_ids = list(schedule.account_ids or [])
        if not account_ids:
            ids = await self.db.scalars(
                select(AmazonAccount.id).where(AmazonAccount.organization_id == schedule.organization_id)
            )
            account_ids = [str(account_id) for account_id in ids]
        run = ScheduledReportRun(
            scheduled_report_id=schedule.id,
            organization_id=schedule.organization_id,
            status="pending",
            generation_status="pending",
            delivery_status="pending",
            progress_step="Queued",
            triggered_at=utcnow(),
            period_start=period_start,
            period_end=period_end,
            report_name=schedule.name,
            format=schedule.format,
            timezone=schedule.timezone,
            recipients_snapshot=list(schedule.recipients or []),
            parameters_snapshot={**(schedule.parameters or {}), "account_ids": account_ids},
            report_types_snapshot=list(schedule.report_types or []),
        )
        if _download_only(run):
            run.delivery_status = "download_only"
        self.db.add(run)
        schedule.last_run_at = run.triggered_at
        schedule.last_run_status = "pending"
        await self.db.flush()
        await self.db.refresh(run)
        return run


class ScheduledReportArtifactService:
    """Generate report artifacts for scheduled runs."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.export_service = ExportService(db)

    async def build_artifact(self, schedule: ScheduledReport, run: ScheduledReportRun) -> tuple[bytes, str, str]:
        # A queued run must use the same scope as its recipient list. Older
        # runs predate account snapshots and cannot supply that information.
        parameters = getattr(run, "parameters_snapshot", None) or {}
        if "account_ids" in parameters:
            ids = [UUID(value) for value in parameters["account_ids"]]
            if not ids:
                raise ValueError("No account was available when the report was requested")
            await ScheduledReportService(self.db)._validate_accounts(run.organization_id, ids)
            # Use a detached configuration so generation cannot overwrite edits.
            schedule = ScheduledReport(
                organization_id=run.organization_id,
                name=run.report_name,
                format=run.format,
                report_types=run.report_types_snapshot,
                account_ids=parameters["account_ids"],
                parameters=parameters,
            )
        if "quarterly_review" in (schedule.report_types or []):
            return await self._quarterly_deck(schedule, run)

        if schedule.format == "excel":
            payload, filename = await self.export_service.generate_excel_bundle(
                organization_id=schedule.organization_id,
                report_types=list(schedule.report_types),
                start_date=run.period_start,
                end_date=run.period_end,
                account_ids=[UUID(account_id) for account_id in (schedule.account_ids or [])] or None,
                group_by=(schedule.parameters or {}).get("group_by", "day"),
                low_stock_only=bool((schedule.parameters or {}).get("low_stock_only", False)),
                language=(schedule.parameters or {}).get("language", "en"),
                include_comparison=bool((schedule.parameters or {}).get("include_comparison", True)),
            )
            return payload, filename, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        sections = await self._pdf_sections(schedule, run)
        builder = ScheduledOperationalPdfBuilder(
            title=schedule.name,
            subtitle=f"{run.period_start.isoformat()} to {run.period_end.isoformat()}",
            generated_at=utcnow(),
            sections=sections,
        )
        filename = f"{_filename_slug(schedule.name)}_{run.period_start.isoformat()}_{run.period_end.isoformat()}.pdf"
        return builder.build(), filename, "application/pdf"

    async def _quarterly_deck(self, schedule: ScheduledReport, run: ScheduledReportRun) -> tuple[bytes, str, str]:
        """Use the same report engine and scope as the manual download, for this run's dates."""
        account_ids = [UUID(account_id) for account_id in (schedule.account_ids or [])]
        if not account_ids:
            result = await self.db.execute(
                select(AmazonAccount.id).where(AmazonAccount.organization_id == schedule.organization_id)
            )
            account_ids = [row[0] for row in result.all()]
        year, quarter = run.period_start.year, (run.period_start.month - 1) // 3 + 1
        params = schedule.parameters or {}
        custom = (run.period_start, run.period_end) != quarter_bounds(year, quarter)
        scope = QuarterScope(
            organization_id=schedule.organization_id,
            account_ids=account_ids,
            year=year,
            quarter=quarter,
            language=params.get("language", "it"),
            brand=params.get("brand"), category=params.get("category"), asins=params.get("asins"),
            competitor_asins=params.get("competitor_asins"), presentation_mode=params.get("presentation_mode", False),
            start_date=run.period_start if custom else None, end_date=run.period_end if custom else None,
        )
        deck = await generate_quarterly_deck(self.db, scope)
        return deck, quarterly_filename(year, quarter, presentation_mode=scope.presentation_mode,
                                        start=scope.start_date, end=scope.end_date), PPTX_CONTENT_TYPE

    async def _pdf_sections(self, schedule: ScheduledReport, run: ScheduledReportRun) -> list[dict[str, Any]]:
        lang = (schedule.parameters or {}).get("language", "en")
        accounts = await self.export_service._get_accounts(
            schedule.organization_id,
            [UUID(account_id) for account_id in (schedule.account_ids or [])] or None,
        )
        sections: list[dict[str, Any]] = []
        for report_type in schedule.report_types:
            if report_type == "sales":
                collected = await self.export_service._collect_sales_data(
                    accounts,
                    run.period_start,
                    run.period_end,
                    (schedule.parameters or {}).get("group_by", "day"),
                    lang,
                    bool((schedule.parameters or {}).get("include_comparison", True)),
                )
            elif report_type == "inventory":
                collected = await self.export_service._collect_inventory_data(
                    accounts,
                    bool((schedule.parameters or {}).get("low_stock_only", False)),
                    lang,
                    bool((schedule.parameters or {}).get("include_comparison", True)),
                    as_of=run.period_end,
                )
            else:
                collected = await self.export_service._collect_advertising_data(
                    accounts,
                    run.period_start,
                    run.period_end,
                    lang,
                    bool((schedule.parameters or {}).get("include_comparison", True)),
                )

            sections.append(
                {
                    "title": self.export_service._text(lang, f"{report_type}_report"),
                    "summary_headers": [self.export_service._text(lang, column) for column in collected["summary_columns"]],
                    "summary_columns": collected["summary_columns"],
                    "summary_rows": collected["summary_rows"],
                    "sheets": [
                        {
                            "name": sheet["name"],
                            "headers": [self.export_service._text(lang, column) for column in sheet["columns"]],
                            "columns": sheet["columns"],
                            "rows": sheet["rows"],
                        }
                        for sheet in collected["sheets"]
                    ],
                }
            )
        return sections


def enqueue_scheduled_run_processing(run_id: str) -> None:
    """Queue background execution for a scheduled report run."""
    if not settings.run_tasks_inline:
        try:
            from workers.tasks.scheduled_reports import process_scheduled_report_run_task

            process_scheduled_report_run_task.delay(run_id)
            return
        except Exception:
            logger.exception("Failed to enqueue scheduled report run %s, using local worker", run_id)

    threading.Thread(target=process_scheduled_report_run_job, args=(run_id,), daemon=True).start()


async def scan_due_reports(session_factory) -> int:
    """Claim each due schedule once and commit before a worker opens its own session."""
    now = utcnow()
    run_ids = []
    async with session_factory() as db:
        schedules = await db.scalars(
            select(ScheduledReport)
            .where(ScheduledReport.is_enabled.is_(True), ScheduledReport.next_run_at <= now)
            .with_for_update(skip_locked=True)
        )
        service = ScheduledReportService(db)
        for schedule in schedules:
            # A late poll crossing midnight still belongs to the scheduled day.
            run = await service.create_run(schedule, schedule.next_run_at)
            schedule.next_run_at = compute_next_run_at(
                schedule.frequency, schedule.schedule_config, schedule.timezone, now=now,
            )
            run_ids.append(str(run.id))
        await db.commit()

    for run_id in run_ids:
        enqueue_scheduled_run_processing(run_id)
    return len(run_ids)


def run_scheduled_report_scan() -> None:
    """In-process scheduler entrypoint: find due schedules and enqueue them.

    The private engine keeps APScheduler's worker thread separate from the
    asyncpg pool bound to the API event loop.
    """
    from app.services.alert_check_service import _run_with_private_engine

    queued = _run_with_private_engine("scheduled report scan", scan_due_reports)
    if queued:
        logger.info("In-process scan queued %d scheduled report run(s)", queued)


def process_scheduled_report_run_job(run_id: str) -> None:
    """Generate the artifact and enqueue email only when requested."""
    from app.db.session import db_url as _db_url

    engine = create_async_engine(
        _db_url,
        echo=settings.APP_DEBUG,
        pool_size=2,
        max_overflow=1,
    )
    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)

    async def _process() -> bool:
        async with SessionLocal() as db:
            run_result = await db.execute(
                select(ScheduledReportRun).where(
                    ScheduledReportRun.id == UUID(run_id),
                    ScheduledReportRun.status == "pending",
                    ScheduledReportRun.generation_status == "pending",
                ).with_for_update(skip_locked=True)
            )
            run = run_result.scalar_one_or_none()
            if not run:
                return False

            schedule_result = await db.execute(select(ScheduledReport).where(ScheduledReport.id == run.scheduled_report_id))
            schedule = schedule_result.scalar_one_or_none()
            if not schedule:
                run.status = "failed"
                run.error_message = "Scheduled report not found"
                run.completed_at = utcnow()
                await db.commit()
                return False

            run.status = "processing"
            run.generation_status = "processing"
            run.progress_step = "Generating report"
            schedule.last_run_status = "processing"
            await db.commit()

            try:
                # Roll back failed queries before recording the failure. A
                # PostgreSQL statement error otherwise aborts the status update.
                async with db.begin_nested():
                    artifact_service = ScheduledReportArtifactService(db)
                    data, filename, content_type = await artifact_service.build_artifact(schedule, run)
                    if not data:
                        raise ValueError("The generated report was empty")
                    run.artifact_data = data
                    run.artifact_filename = filename
                    run.artifact_content_type = content_type
                    run.generation_status = "generated"
                    run.status = "generated"
                    run.progress_step = "Report generated"
                    schedule.last_run_status = "generated"
                    if _download_only(run):
                        run.delivery_status = "download_only"
                        run.completed_at = utcnow()
                        schedule.last_run_at = run.completed_at
            except Exception as exc:
                logger.exception("Scheduled report generation failed for run %s", run_id)
                run.status = "failed"
                run.generation_status = "failed"
                run.delivery_status = "failed"
                run.error_message = (
                    "Report data could not be loaded" if isinstance(exc, SQLAlchemyError) else str(exc)[:500]
                )
                run.progress_step = "Generation failed"
                run.completed_at = utcnow()
                schedule.last_run_status = "failed"
                await db.commit()
                return False
            await db.commit()
            return not _download_only(run)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        generated = loop.run_until_complete(_process())
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()

    if not generated:
        return
    if not settings.run_tasks_inline:
        try:
            from workers.tasks.scheduled_reports import deliver_scheduled_report_run_task

            deliver_scheduled_report_run_task.delay(run_id)
            return
        except Exception:
            logger.exception("Failed to enqueue delivery for scheduled report run %s", run_id)
    # Delivery creates its own loop. The generator's loop must be closed first.
    deliver_scheduled_report_run_job(run_id)


def deliver_scheduled_report_run_job(run_id: str) -> None:
    """Deliver a generated scheduled report via email."""
    from app.db.session import db_url as _db_url
    from app.services.notification_service import NotificationService

    engine = create_async_engine(
        _db_url,
        echo=settings.APP_DEBUG,
        pool_size=2,
        max_overflow=1,
    )
    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)

    async def _deliver() -> None:
        async with SessionLocal() as db:
            # Commit the pending -> processing transition under a row lock.
            # Concurrent retries then cannot submit the same email twice.
            run_result = await db.execute(
                select(ScheduledReportRun).where(
                    ScheduledReportRun.id == UUID(run_id),
                    ScheduledReportRun.status == "generated",
                    ScheduledReportRun.generation_status == "generated",
                    ScheduledReportRun.delivery_status == "pending",
                ).with_for_update(skip_locked=True)
            )
            run = run_result.scalar_one_or_none()
            if not run:
                return

            schedule_result = await db.execute(select(ScheduledReport).where(ScheduledReport.id == run.scheduled_report_id))
            schedule = schedule_result.scalar_one_or_none()
            if not schedule:
                return

            # Generation already succeeded by the time we get here. A delivery
            # problem must not retroactively mark the run "failed": the artifact
            # stays downloadable and the run stays "generated" with a separate,
            # actionable delivery_status.
            if not run.artifact_data_compressed:
                # No artifact means generation actually failed upstream.
                run.status = "failed"
                run.generation_status = "failed"
                run.delivery_status = "failed"
                run.error_message = "Artifact is not available for delivery"
                run.progress_step = "Generation failed"
                run.completed_at = utcnow()
                schedule.last_run_status = "failed"
                await db.commit()
                return

            # Handle any pending job created by a worker on the previous release.
            if _download_only(run):
                run.delivery_status = "download_only"
                run.completed_at = utcnow()
                schedule.last_run_at = run.completed_at
                schedule.last_run_status = "generated"
                await db.commit()
                return

            def _mark_not_configured(message: str) -> None:
                run.delivery_status = "not_configured"
                run.status = "generated"
                run.error_message = message
                run.progress_step = "Delivery not configured"
                run.completed_at = utcnow()
                schedule.last_run_status = "generated"
                schedule.last_run_at = run.completed_at

            if not settings.SENDGRID_API_KEY:
                _mark_not_configured(
                    "Invio email non configurato: chiave SendGrid mancante sul server. "
                    "Il report e stato generato ed e scaricabile dallo storico."
                )
                await db.commit()
                return

            if not run.recipients_snapshot:
                _mark_not_configured(
                    "Invio email non configurato: nessun destinatario impostato. "
                    "Aggiungi almeno un destinatario o scarica il report manualmente."
                )
                await db.commit()
                return

            try:
                run.delivery_status = "processing"
                run.progress_step = "Sending email"
                schedule.last_run_status = "generated"
                await db.commit()

                service = NotificationService(sendgrid_api_key=settings.SENDGRID_API_KEY)
                sent = await service.send_email(
                    to_emails=list(run.recipients_snapshot or []),
                    subject=f"Inthezon Scheduled Report: {run.report_name}",
                    from_email=settings.SENDGRID_FROM_EMAIL,
                    html_content=(
                        f"<p>Your scheduled report <strong>{run.report_name}</strong> is attached.</p>"
                        f"<p>Period: {run.period_start.isoformat()} to {run.period_end.isoformat()}</p>"
                    ),
                    attachments=[
                        {
                            "filename": run.artifact_filename or "report",
                            "content": run.artifact_data,
                            "content_type": run.artifact_content_type or "application/octet-stream",
                        }
                    ],
                )

                run.completed_at = utcnow()
                if sent:
                    run.delivery_status = "sent"
                    run.status = "delivered"
                    run.progress_step = "Delivered"
                    run.error_message = None
                    schedule.last_run_status = "delivered"
                else:
                    # Delivery failed but the artifact is intact and downloadable.
                    run.delivery_status = "failed"
                    run.status = "generated"
                    run.error_message = service.last_error or (
                        "Invio email fallito: verifica chiave SendGrid, mittente e destinatari."
                    )
                    run.progress_step = "Delivery failed"
                    schedule.last_run_status = "generated"
                schedule.last_run_at = run.completed_at
                await db.commit()
            except Exception as exc:
                logger.exception("Scheduled report delivery failed for run %s", run_id)
                run.delivery_status = "failed"
                run.status = "generated"
                run.error_message = str(exc)[:500]
                run.progress_step = "Delivery failed"
                run.completed_at = utcnow()
                schedule.last_run_status = "generated"
                schedule.last_run_at = run.completed_at
                await db.commit()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_deliver())
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()


async def recover_stalled_reports(session_factory) -> dict:
    """Retry unsent files, keeping downloads intact if provider acceptance is unknown."""
    cutoff = utcnow() - STUCK_RUN_THRESHOLD
    redeliver = []
    failed = 0
    async with session_factory() as db:
        runs = await db.scalars(
            select(ScheduledReportRun)
            .options(defer(ScheduledReportRun.artifact_data_compressed))
            .where(
                ScheduledReportRun.triggered_at <= cutoff,
                or_(
                    ScheduledReportRun.status.in_(("pending", "processing")),
                    and_(
                        ScheduledReportRun.status == "generated",
                        ScheduledReportRun.generation_status == "generated",
                        ScheduledReportRun.delivery_status.in_(("pending", "processing")),
                        # Legacy generated files lack an account snapshot. Do
                        # not turn a deployment into a historical mail replay.
                        ScheduledReportRun.parameters_snapshot["account_ids"].is_not(None),
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        for run in runs:
            if run.status == "generated":
                if run.delivery_status == "pending":
                    redeliver.append(str(run.id))
                    continue
                # A crash during sending can happen after the provider accepted
                # the message. Do not retry an ambiguous submission.
                run.error_message = "Email delivery could not be confirmed. The report is available to download."
                run.progress_step = "Delivery unconfirmed"
            else:
                run.status = "failed"
                run.generation_status = "failed"
                run.error_message = "Run stalled before completion and was failed by the monitor"
                run.progress_step = "Stalled"
                await db.execute(
                    update(ScheduledReport).where(
                        ScheduledReport.id == run.scheduled_report_id,
                        ScheduledReport.last_run_at == run.triggered_at,
                    ).values(last_run_status="failed")
                )
            run.delivery_status = "failed"
            run.completed_at = utcnow()
            failed += 1
        await db.commit()
    return {"redeliver": redeliver, "failed": failed}


def run_scheduled_report_recovery() -> None:
    """Recover stalled generation and delivery on in-process installations."""
    from app.services.alert_check_service import _run_with_private_engine

    outcome = _run_with_private_engine("scheduled report recovery", recover_stalled_reports) or {}
    for run_id in outcome.get("redeliver", []):
        try:
            deliver_scheduled_report_run_job(run_id)
        except Exception:  # noqa: BLE001
            logger.exception("Recovery delivery failed for scheduled report run %s", run_id)
    if outcome.get("redeliver") or outcome.get("failed"):
        logger.info(
            "Scheduled report recovery: %d redelivered, %d failed",
            len(outcome.get("redeliver", [])), outcome.get("failed", 0),
        )
