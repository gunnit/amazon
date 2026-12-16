"""Use the real job/session boundaries against local PostgreSQL, never a broker or mail service."""
import asyncio
import os
import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import session
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.scheduled_report import ScheduledReport, ScheduledReportRun
from app.models.user import Organization
from app.schemas.report import ScheduledReportCreate, ScheduledReportUpdate
from app.services import scheduled_report_service as reports
from app.services.notification_service import NotificationService
from app.services.quarterly_report import service as quarterly
from workers.tasks import scheduled_reports as tasks

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")]


@pytest_asyncio.fixture
async def setup(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(session, "db_url", url)
    monkeypatch.setattr(reports.settings, "SENDGRID_API_KEY", "mock")
    monkeypatch.setattr(reports.settings, "ENABLE_INPROCESS_SCHEDULER", True)
    monkeypatch.setattr(tasks.process_scheduled_report_run_task, "delay", Mock(side_effect=RuntimeError("no broker")))
    monkeypatch.setattr(tasks.deliver_scheduled_report_run_task, "delay", Mock(side_effect=RuntimeError("no broker")))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(NotificationService, "send_email", send)
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid4()
    try:
        async with sessions() as db:
            db.add(Organization(id=org_id, name="Reports", slug=org_id.hex))
            await db.flush()
            account = AmazonAccount(
                organization_id=org_id, account_type=AccountType.VENDOR, account_name="Selected",
                marketplace_id="market", marketplace_country="IT",
            )
            db.add(account)
            await db.flush()
            schedule = ScheduledReport(
                organization_id=org_id, name="Weekly", frequency="weekly", format="excel", timezone="UTC",
                report_types=["sales"], account_ids=[str(account.id)], recipients=["test@example.org"],
                schedule_config={"weekday": 0, "hour": 8, "minute": 0}, parameters={"language": "it"},
                is_enabled=True, next_run_at=reports.utcnow() - timedelta(minutes=5),
            )
            db.add(schedule)
            await db.commit()
        yield sessions, schedule, send
    finally:
        async with sessions() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
        await engine.dispose()


@pytest.mark.parametrize("inline", [True, False])
async def test_generation_and_delivery_use_original_run_scope_once(setup, monkeypatch, inline):
    sessions, config, send = setup
    monkeypatch.setattr(reports.settings, "ENABLE_INPROCESS_SCHEDULER", inline)
    monkeypatch.setattr(reports.settings, "EXECUTE_TASKS_INLINE", False)
    build = AsyncMock(return_value=(b"workbook", "report.xlsx"))
    monkeypatch.setattr(reports.ExportService, "generate_excel_bundle", build)
    async with sessions() as db:
        schedule = await db.get(ScheduledReport, config.id)
        run = await reports.ScheduledReportService(db).create_run(schedule)
        schedule.account_ids = []
        schedule.report_types = ["inventory"]
        schedule.parameters = {"language": "en"}
        schedule.recipients = ["other@example.org"]
        await db.commit()

    await asyncio.to_thread(reports.process_scheduled_report_run_job, str(run.id))
    await asyncio.to_thread(reports.process_scheduled_report_run_job, str(run.id))
    await asyncio.to_thread(reports.deliver_scheduled_report_run_job, str(run.id))
    build.assert_awaited_once()
    assert build.await_args.kwargs["report_types"] == ["sales"]
    assert build.await_args.kwargs["account_ids"] == [UUID(config.account_ids[0])]
    assert build.await_args.kwargs["language"] == "it"
    send.assert_awaited_once()
    assert send.await_args.kwargs["to_emails"] == ["test@example.org"]
    assert send.await_args.kwargs["attachments"][0]["content"] == b"workbook"
    assert tasks.deliver_scheduled_report_run_task.delay.call_count == (0 if inline else 1)
    async with sessions() as db:
        stored = await db.get(ScheduledReportRun, run.id)
        assert (stored.status, stored.delivery_status, stored.artifact_data) == ("delivered", "sent", b"workbook")


async def test_run_now_preserves_automatic_schedule_and_disabled_schedules(setup):
    sessions, config, _ = setup
    async with sessions() as db:
        schedule = await db.get(ScheduledReport, config.id)
        service = reports.ScheduledReportService(db)
        run = await service.create_run(schedule)
        assert abs((run.triggered_at - reports.utcnow()).total_seconds()) < 30
        assert schedule.next_run_at == config.next_run_at
        await service.toggle_schedule(schedule, False)
        await service.create_run(schedule)
        assert schedule.next_run_at is None


@pytest.mark.parametrize("email", [False, True])
async def test_quarterly_download_uses_original_account_and_delivery_mode(setup, monkeypatch, email):
    sessions, config, send = setup
    # Render a real deck without contacting the external insight provider.
    monkeypatch.setattr(quarterly, "build_insights", lambda _: [])
    deck = AsyncMock(wraps=reports.generate_quarterly_deck)
    monkeypatch.setattr(reports, "generate_quarterly_deck", deck)
    if not email:
        monkeypatch.setattr(reports.settings, "SENDGRID_API_KEY", "")
        monkeypatch.setattr(reports.settings, "ENABLE_INPROCESS_SCHEDULER", False)
        monkeypatch.setattr(reports.settings, "EXECUTE_TASKS_INLINE", False)
    addresses = ["quarter@example.org"]
    account_id = UUID(config.account_ids[0])
    async with sessions() as db:
        org = await db.get(Organization, config.organization_id)
        service = reports.ScheduledReportService(db)
        schedule = await service.create_schedule(org, None, ScheduledReportCreate(
            name="Quarter", report_types=["quarterly_review"], frequency="quarterly", format="pptx",
            timezone="Europe/Rome", account_ids=[account_id], recipients=addresses if email else [],
            schedule_config={"hour": 9, "minute": 0}, parameters={"language": "it"},
        ))
        assert schedule.next_run_at and schedule.format == "pptx"
        run = await service.create_run(schedule, datetime(2026, 10, 1, 8, tzinfo=timezone.utc))
        await service.update_schedule(schedule, org, ScheduledReportUpdate(
            recipients=[] if email else addresses, account_ids=[], parameters={"language": "en"},
        ))
        await db.commit()
    await asyncio.to_thread(reports.process_scheduled_report_run_job, str(run.id))
    await asyncio.to_thread(reports.deliver_scheduled_report_run_job, str(run.id))
    scope = deck.await_args.args[1]
    assert (scope.account_ids, scope.year, scope.quarter, scope.language) == ([account_id], 2026, 3, "it")
    async with sessions() as db:
        stored = await db.get(ScheduledReportRun, run.id)
        assert stored.artifact_filename == "report-trimestrale-2026-Q3.pptx"
        with ZipFile(BytesIO(stored.artifact_data)) as presentation:
            assert "ppt/slides/slide1.xml" in presentation.namelist()
        assert stored.completed_at and not stored.error_message
        assert reports.scheduled_report_run_to_response(stored).download_ready
        if email:
            assert (stored.status, stored.delivery_status) == ("delivered", "sent")
            assert send.await_args.kwargs["to_emails"] == addresses
            send.assert_awaited_once()
        else:
            assert (stored.status, stored.delivery_status) == ("generated", "download_only")
            tasks.deliver_scheduled_report_run_task.delay.assert_not_called()
            send.assert_not_awaited()


async def test_broker_failure_generates_private_client_pptx_from_frozen_scope(setup, monkeypatch):
    sessions, config, send = setup
    monkeypatch.setattr(reports.settings, "ENABLE_INPROCESS_SCHEDULER", False)
    monkeypatch.setattr(reports.settings, "EXECUTE_TASKS_INLINE", False)
    monkeypatch.setattr(reports.settings, "SENDGRID_API_KEY", "")
    # Capture the actual fallback thread so the test can join it before checking PostgreSQL.
    threads = []

    def create_thread(**kwargs):
        thread = threading.Thread(**kwargs)
        threads.append(thread)
        return thread

    monkeypatch.setattr(reports, "threading", SimpleNamespace(Thread=create_thread))
    insights = Mock(side_effect=AssertionError("Private reports do not request external narrative"))
    monkeypatch.setattr(quarterly, "build_insights", insights)
    deck = AsyncMock(wraps=reports.generate_quarterly_deck)
    monkeypatch.setattr(reports, "generate_quarterly_deck", deck)
    account_id = UUID(config.account_ids[0])
    async with sessions() as db:
        org = await db.get(Organization, config.organization_id)
        service = reports.ScheduledReportService(db)
        schedule = await service.create_schedule(org, None, ScheduledReportCreate(
            name="Monthly", report_types=["quarterly_review"], frequency="monthly", format="pptx",
            timezone="Europe/Rome", account_ids=[account_id], recipients=[],
            schedule_config={"day_of_month": 1, "hour": 9, "minute": 0},
            parameters={"language": "it", "brand": "BrandOne", "category": "Grocery", "asins": ["B0TEST0001"],
                        "competitor_asins": ["B0TEST0002"], "presentation_mode": True},
        ))
        run = await service.create_run(schedule, datetime(2026, 11, 1, 8, tzinfo=timezone.utc))
        await service.update_schedule(schedule, org, ScheduledReportUpdate(
            recipients=["other@example.org"], account_ids=[], parameters={"language": "en", "brand": "BrandTwo"},
        ))
        await db.commit()
    await asyncio.to_thread(reports.enqueue_scheduled_run_processing, str(run.id))
    tasks.process_scheduled_report_run_task.delay.assert_called_once_with(str(run.id))
    assert len(threads) == 1
    await asyncio.to_thread(threads[0].join, 30)
    assert not threads[0].is_alive()
    deck.assert_awaited_once()
    scope = deck.await_args.args[1]
    assert (scope.account_ids, scope.language, scope.brand, scope.category) == ([account_id], "it", "BrandOne", "Grocery")
    assert scope.asins == ["B0TEST0001"] and scope.competitor_asins == ["B0TEST0002"]
    assert scope.presentation_mode and (scope.start_date, scope.end_date) == (run.period_start, run.period_end)
    insights.assert_not_called()
    send.assert_not_awaited()
    tasks.deliver_scheduled_report_run_task.delay.assert_not_called()
    async with sessions() as db:
        stored = await db.get(ScheduledReportRun, run.id)
        assert stored.artifact_filename == "report-2026-10-01-2026-10-31-presentation.pptx"
        assert (stored.status, stored.delivery_status) == ("generated", "download_only")
        with ZipFile(BytesIO(stored.artifact_data)) as presentation:
            assert "ppt/slides/slide1.xml" in presentation.namelist()
            assert b"BrandOne" not in b"".join(presentation.read(name) for name in presentation.namelist())


async def test_generation_database_error_records_failure(setup, monkeypatch):
    from sqlalchemy import text

    sessions, config, send = setup

    async def broken(self, *_):
        await self.db.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(reports.ScheduledReportArtifactService, "build_artifact", broken)
    async with sessions() as db:
        run = await reports.ScheduledReportService(db).create_run(await db.get(ScheduledReport, config.id))
        await db.commit()
    await asyncio.to_thread(reports.process_scheduled_report_run_job, str(run.id))
    async with sessions() as db:
        stored = await db.get(ScheduledReportRun, run.id)
        assert stored.status == stored.generation_status == "failed"
        assert stored.completed_at and stored.error_message and not stored.artifact_data
    send.assert_not_awaited()


async def test_scans_lock_due_schedule_and_commit_before_dispatch(setup, monkeypatch):
    sessions, config, _ = setup
    now = datetime(2026, 12, 8, 0, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(reports, "utcnow", lambda: now)
    async with sessions() as db:
        schedule = await db.get(ScheduledReport, config.id)
        schedule.next_run_at = now - timedelta(minutes=5)
        schedule.schedule_config = {"weekday": 0, "hour": 23, "minute": 58}
        schedule.account_ids = []
        await db.commit()
    events = []
    commit = AsyncSession.commit

    async def record_commit(db):
        await commit(db)
        events.append("commit")

    monkeypatch.setattr(AsyncSession, "commit", record_commit)
    monkeypatch.setattr(reports, "enqueue_scheduled_run_processing", events.append)
    counts = await asyncio.gather(reports.scan_due_reports(sessions), reports.scan_due_reports(sessions))
    assert sorted(counts) == [0, 1]
    assert events[0] == "commit"
    async with sessions() as db:
        runs = list(await db.scalars(select(ScheduledReportRun).where(ScheduledReportRun.scheduled_report_id == config.id)))
        assert len(runs) == 1
        assert [event for event in events if event != "commit"] == [str(runs[0].id)]
        assert runs[0].period_end == now.date() - timedelta(days=2)
        assert runs[0].parameters_snapshot["account_ids"] == config.account_ids
        assert (await db.get(ScheduledReport, config.id)).next_run_at > now


async def test_recovery_only_sends_unattempted_new_files_and_never_resubmits(setup):
    sessions, config, send = setup
    cases = {}
    async with sessions() as db:
        schedule = await db.get(ScheduledReport, config.id)
        for state in ("pending", "processing", "sent", "not_configured", "failed", "legacy", "fresh"):
            run = await reports.ScheduledReportService(db).create_run(schedule)
            run.artifact_data = b"workbook"
            run.status = "delivered" if state == "sent" else "generated"
            run.generation_status = "generated"
            run.delivery_status = "pending" if state in ("legacy", "fresh") else state
            if state == "legacy":
                run.parameters_snapshot = {}
            if state != "fresh":
                run.triggered_at = reports.utcnow() - timedelta(hours=1)
            cases[state] = run.id
        await db.commit()
    result = await reports.recover_stalled_reports(sessions)
    assert result == {"redeliver": [str(cases["pending"])], "failed": 1}
    await asyncio.gather(*[
        asyncio.to_thread(reports.deliver_scheduled_report_run_job, str(cases["pending"])) for _ in range(2)
    ])
    send.assert_awaited_once()
    assert await reports.recover_stalled_reports(sessions) == {"redeliver": [], "failed": 0}
    async with sessions() as db:
        unconfirmed = await db.get(ScheduledReportRun, cases["processing"])
        assert unconfirmed.delivery_status == "failed"
        assert unconfirmed.status == "generated" and unconfirmed.artifact_data == b"workbook"
        assert unconfirmed.completed_at and "confirm" in unconfirmed.error_message


async def test_stalled_generation_updates_current_schedule_without_sending(setup):
    sessions, config, send = setup
    async with sessions() as db:
        schedule = await db.get(ScheduledReport, config.id)
        run = await reports.ScheduledReportService(db).create_run(schedule)
        run.triggered_at = schedule.last_run_at = reports.utcnow() - timedelta(hours=1)
        await db.commit()
    assert await reports.recover_stalled_reports(sessions) == {"redeliver": [], "failed": 1}
    async with sessions() as db:
        assert (await db.get(ScheduledReport, config.id)).last_run_status == "failed"
        assert (await db.get(ScheduledReportRun, run.id)).status == "failed"
    send.assert_not_awaited()
