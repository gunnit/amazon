"""Exercise workerless dispatch and report polling on the web process."""
import asyncio
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import deps
from app.api.v1 import brand_intelligence as api
from app.db import session
from app.models.alert import Alert
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.services import brand_intelligence_service as service
from app.services import job_dispatch


@pytest.mark.asyncio
async def test_paused_scans_preserve_subscriptions(monkeypatch):
    from fastapi import HTTPException
    from app.config import Settings
    from workers.tasks.brand_intelligence import scan_brand_intelligence_due

    assert Settings.model_fields["ENABLE_WEEKLY_BRAND_INTELLIGENCE"].default is False
    monkeypatch.setattr(api.settings, "ENABLE_WEEKLY_BRAND_INTELLIGENCE", False)
    assert service.run_brand_intelligence_scan() is None
    assert scan_brand_intelligence_due() == {"queued": 0, "paused": True}
    account_id = uuid4()
    org = SimpleNamespace(id=uuid4())
    saved = api.ScheduleConfig(account_id=account_id, is_enabled=True, day_of_week=2, timezone="Europe/Rome")
    stub = SimpleNamespace(resolve_account=AsyncMock(return_value=object()),
                           get_schedule=AsyncMock(return_value=saved), upsert_schedule=AsyncMock())
    monkeypatch.setattr(api, "BrandIntelligenceService", lambda db: stub)
    paused = await api.get_schedule(None, org, None, account_id)
    assert paused.is_paused and paused.is_enabled and paused.day_of_week == 2
    with pytest.raises(HTTPException) as exc:
        await api.update_schedule(saved, None, org, None)
    assert exc.value.status_code == 409
    stub.upsert_schedule.assert_not_called()
    monkeypatch.setattr(api.settings, "ENABLE_WEEKLY_BRAND_INTELLIGENCE", True)
    resumed = await api.get_schedule(None, org, None, account_id)
    assert not resumed.is_paused and resumed.is_enabled


@pytest.mark.parametrize("scheduler,broker,unreachable", [
    (True, "redis://example", False),
    (False, "", False),
    (False, "redis://example", True),
    (False, "redis://example", False),
])
def test_dispatch_once_without_connecting_to_an_unconfigured_broker(
    monkeypatch, caplog, scheduler, broker, unreachable,
):
    from workers.tasks.brand_intelligence import process_brand_intelligence_report as task

    monkeypatch.setattr(api.settings, "ENABLE_INPROCESS_SCHEDULER", scheduler)
    monkeypatch.setattr(api.settings, "EXECUTE_TASKS_INLINE", False)
    monkeypatch.setattr(api.settings, "CELERY_BROKER_URL", broker)
    enqueue = Mock(side_effect=RuntimeError("sensitive connection details") if unreachable else None)
    monkeypatch.setattr(task, "delay", enqueue)
    spawn = Mock()
    monkeypatch.setattr(job_dispatch, "threading", SimpleNamespace(Thread=spawn))
    api._enqueue("report-id")
    if scheduler or not broker:
        enqueue.assert_not_called()
    else:
        enqueue.assert_called_once_with("report-id")
    if scheduler or not broker or unreachable:
        spawn.assert_called_once_with(
            target=service.process_brand_intelligence_report_job, args=("report-id",), daemon=True,
        )
        spawn.return_value.start.assert_called_once()
    else:
        spawn.assert_not_called()
    assert "sensitive connection details" not in caplog.text


@pytest.mark.asyncio
async def test_workerless_forecast_and_sheets_dispatch_local_jobs_after_commit(monkeypatch):
    from app.api.v1 import exports, google_sheets
    from app.services import google_sheets_service
    from workers.tasks.google_sheets import process_google_sheets_sync_task

    monkeypatch.setattr(job_dispatch.settings, "ENABLE_INPROCESS_SCHEDULER", True)
    forecast_publish, sheets_publish = Mock(), Mock()
    monkeypatch.setattr(exports.process_forecast_export, "delay", forecast_publish)
    monkeypatch.setattr(process_google_sheets_sync_task, "delay", sheets_publish)
    db = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock())
    job = SimpleNamespace(id=uuid4())
    user, org = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    launches = []
    api_thread = threading.get_ident()

    def spawn(target, args, daemon):
        assert threading.get_ident() != api_thread and daemon
        assert db.commit.await_count == len(launches) + 1
        assert args == (str(job.id),)
        return SimpleNamespace(start=lambda: launches.append(target))

    monkeypatch.setattr(job_dispatch, "threading", SimpleNamespace(Thread=spawn))
    monkeypatch.setattr(exports.ForecastExportService, "create_job", AsyncMock(return_value=job))
    monkeypatch.setattr(exports, "_forecast_export_job_to_response", lambda job: job)
    request = exports.ForecastExportCreate(forecast_id=str(uuid4()))
    assert await exports.create_forecast_export_package(request, user, org, db) is job
    monkeypatch.setattr(google_sheets.GoogleSheetsService, "get_sync", AsyncMock(return_value=object()))
    monkeypatch.setattr(google_sheets.GoogleSheetsService, "create_run", AsyncMock(return_value=job))
    monkeypatch.setattr(google_sheets, "google_sheets_sync_run_to_response", lambda job: job)
    assert await google_sheets.run_google_sheets_sync_now(uuid4(), user, org, db) is job
    assert launches == [exports.process_forecast_export_job, google_sheets_service.process_google_sheets_sync_job]
    forecast_publish.assert_not_called()
    sheets_publish.assert_not_called()


@pytest.mark.asyncio
async def test_health_probe_returns_while_queue_is_stalled(monkeypatch):
    from app.main import app

    report = SimpleNamespace(id=uuid4(), status="pending")
    db = SimpleNamespace(commit=AsyncMock())
    stub = SimpleNamespace(resolve_account=AsyncMock(return_value=object()),
                           create_pending_report=AsyncMock(return_value=report))
    monkeypatch.setattr(api, "BrandIntelligenceService", lambda db: stub)
    entered, finish = threading.Event(), threading.Event()

    def blocked_publish(report_id):
        assert report_id == str(report.id)
        db.commit.assert_awaited_once()
        entered.set()
        assert finish.wait(5)

    monkeypatch.setattr(api, "_enqueue", blocked_publish)
    task = asyncio.create_task(api.generate_report(
        api.GenerateRequest(account_id=uuid4()), object(), SimpleNamespace(id=uuid4()), db,
    ))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await asyncio.wait_for(client.get("/health"), timeout=2)
            assert response.status_code == 200 and response.json()["status"] == "ok"
        assert not task.done()
    finally:
        finish.set()
        result = await task
    assert result.id == report.id


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_generation_polling_is_isolated_and_retry_safe(monkeypatch):
    """Block generation in a worker and poll the real HTTP handler concurrently."""
    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(session, "db_url", url)
    monkeypatch.setattr(service.settings, "ANTHROPIC_API_KEY", None)
    monkeypatch.setattr(service.settings, "ENABLE_WEEKLY_BRAND_INTELLIGENCE", True)
    web_pool = session.engine, session.AsyncSessionLocal
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid4()
    account_id = uuid4()
    org = SimpleNamespace(id=org_id)

    async def get_db():
        async with factory() as db:
            yield db

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[deps.get_current_user] = lambda: object()
    app.dependency_overrides[deps.get_user_organization] = lambda: org
    app.dependency_overrides[deps.get_db] = get_db

    dispatches = []
    monkeypatch.setattr(api, "_enqueue", dispatches.append)
    entered, release = threading.Event(), threading.Event()
    generate = service.generate_intelligence

    def hold(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return generate(*args, **kwargs)

    monkeypatch.setattr(service, "generate_intelligence", hold)
    try:
        async with factory.begin() as db:
            db.add(Organization(id=org_id, name="Test", slug=uuid4().hex))
            await db.flush()
            db.add(AmazonAccount(id=account_id, organization_id=org_id, account_type=AccountType.SELLER,
                                 account_name="Test", marketplace_id="market", marketplace_country="IT"))

        payload = {"account_id": str(account_id), "week": "2026-12-01"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            initial = await client.post("/generate", json=payload)
            assert initial.status_code == 201
            report_id = initial.json()["id"]
            path = f"/reports/{report_id}"
            worker = asyncio.create_task(asyncio.to_thread(service.process_brand_intelligence_report_job, report_id))
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                assert web_pool == (session.engine, session.AsyncSessionLocal)
                # Retry during generation must not reset or generate twice.
                repeated = await client.post("/generate", json=payload)
                assert repeated.json() == {"id": report_id, "status": "generating"}
                assert dispatches == [report_id]
                await asyncio.to_thread(service.process_brand_intelligence_report_job, report_id)
                polls = await asyncio.gather(*(client.get(path) for _ in range(4)))
                assert all(r.status_code == 200 and r.json()["status"] == "generating" for r in polls)
                org.id = uuid4()
                assert (await client.get(path)).status_code == 404
                assert (await client.post("/generate", json=payload)).status_code == 404
                org.id = org_id
            finally:
                release.set()
                await worker

            assert web_pool == (session.engine, session.AsyncSessionLocal)
            result = (await client.get(path)).json()
            assert result["status"] == "completed" and result["sections"]
            assert result["model"] == service.FALLBACK_MODEL
            assert "snapshot" not in result and "diff" not in result
            listing = await client.get("/reports", params={"account_id": account_id})
            assert [item["id"] for item in listing.json()] == [report_id]
            async with factory() as db:
                assert (await db.scalars(select(Alert).where(Alert.organization_id == org_id))).one()
                from app.models.alert import AlertRule
                from app.services.alert_check_service import _deliverable_rule

                rule = select(AlertRule).where(AlertRule.organization_id == org_id)
                assert await db.scalar(rule.where(_deliverable_rule()))
                monkeypatch.setattr(service.settings, "ENABLE_WEEKLY_BRAND_INTELLIGENCE", False)
                assert await db.scalar(rule.where(_deliverable_rule())) is None
            # While a refresh is pending, the previous report isn't current.
            await client.post("/generate", json=payload)
            pending = (await client.get(path)).json()
            assert pending["status"] == "pending" and not pending["sections"]
            assert pending["model"] is None and pending["generated_at"] is None
    finally:
        async with factory.begin() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
        await engine.dispose()
