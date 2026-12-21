"""Use real PostgreSQL commits to check that a rerun preserves the last deck."""
import asyncio
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException, UploadFile
from sqlalchemy import delete, inspect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import brand_analysis as routes
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.brand_analysis import BrandAnalysisJob
from app.models.user import Organization, User
from app.services import brand_analysis_service as service

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")]

ORIGINALS = {
    2024: b"ASIN,Total Revenue\nB000000001,100\n",
    2025: b"ASIN,Total Revenue\nB000000001,200\n",
}
REPLACEMENT = b"ASIN,Total Revenue\nB000000001,250\n"
DECK = b"original deck bytes"


@pytest_asyncio.fixture
async def finished_report(monkeypatch):
    monkeypatch.setattr(routes.settings, "EXECUTE_TASKS_INLINE", True)
    monkeypatch.setattr(routes.settings, "BRAND_ANALYSIS_STORAGE_BACKEND", "db")
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    org_id, user_id = uuid4(), uuid4()
    try:
        async with sessions() as db:
            org = Organization(id=org_id, name="Brand reports", slug=org_id.hex)
            user = User(id=user_id, email=f"{user_id.hex}@example.org", hashed_password="unused")
            db.add_all([org, user])
            await db.flush()
            old = BrandAnalysisJob(
                organization_id=org_id, created_by_id=user_id, brand_name="Example",
                mode="manual", language="it", market_query="Example",
            )
            db.add(old)
            await db.flush()
            for year, data in ORIGINALS.items():
                await service.BrandAnalysisService(db).save_source_file(
                    job=old, year=year, filename=f"{year}.csv", data=data,
                    content_type="text/csv", uploaded_by_id=user_id,
                )
            old.status = "completed_with_limitations"
            old.progress_pct = 100
            old.completed_at = datetime.now(timezone.utc)
            old.metrics = {"revenue": 200}
            old.artifact_filename = "original.pptx"
            old.artifact_data = DECK
            await db.commit()
        yield sessions, user, org, old.id
    finally:
        async with sessions() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()


async def _check_original(db, user, org, old_id):
    listed = await routes.list_brand_analysis_jobs(user, org, db)
    assert [job.id for job in listed if job.download_ready] == [str(old_id)]
    old = await service.BrandAnalysisService(db).get_job(old_id, org.id)
    assert old.status == "completed_with_limitations"
    assert old.completed_at and old.progress_pct == 100
    assert old.metrics == {"revenue": 200}
    assert {s.year: s.file_data for s in old.source_files} == ORIGINALS
    response = await routes.download_brand_analysis_pptx(old_id, user, org, db)
    assert "original.pptx" in response.headers["Content-Disposition"]
    assert b"".join([chunk async for chunk in response.body_iterator]) == DECK


async def test_list_identifies_downloads_without_loading_deck_or_export_bytes(finished_report):
    sessions, user, org, old_id = finished_report
    async with sessions() as db:
        jobs = await service.BrandAnalysisService(db).list_jobs(org.id)
        assert {"artifact_data", "metrics"} <= inspect(jobs[0]).unloaded
        assert all("file_data" in inspect(source).unloaded for source in jobs[0].source_files)
        listed = await routes.list_brand_analysis_jobs(user, org, db)
        assert [(job.id, job.source_years, job.download_ready) for job in listed] == [
            (str(old_id), [2024, 2025], True),
        ]
        assert "artifact_data" in inspect(jobs[0]).unloaded


@contextmanager
def _capture_dispatch(monkeypatch):
    dispatched = []
    start = threading.Thread.start

    def capture(thread):
        if thread._target is service.process_brand_analysis_job:
            dispatched.append(thread._args[0])
            return
        return start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", capture)
        yield dispatched


async def test_failed_rerun_keeps_original_download_and_queues_only_once(finished_report, monkeypatch):
    sessions, user, org, old_id = finished_report
    with _capture_dispatch(monkeypatch) as dispatched:
        async with sessions() as db:
            new = await routes.start_brand_analysis_processing(old_id, user, org, db)
            new_id = UUID(new.id)
            assert new_id != old_id
            assert (new.status, new.progress_step, new.progress_pct) == ("pending", "Queued", 0)
            assert not new.download_ready and not new.artifact_filename
            assert new.completed_at is None and new.metrics is None
            assert (new.mode, new.language, new.market_query) == ("manual", "it", "Example")
            assert {s.year for s in new.source_files} == ORIGINALS.keys()
        async with sessions() as db:
            with pytest.raises(HTTPException) as exc:
                await routes.start_brand_analysis_processing(new_id, user, org, db)
            assert exc.value.status_code == 409
    assert dispatched == [new.id]
    async with sessions() as db:
        rerun = await service.BrandAnalysisService(db).get_job(new_id, org.id)
        assert {s.year: s.file_data for s in rerun.source_files} == ORIGINALS
        rerun.status = "failed"
        rerun.error_message = "Generation failed"
        await db.commit()
    async with sessions() as db:
        await _check_original(db, user, org, old_id)


async def test_replacing_one_export_preserves_original_and_other_year(finished_report):
    sessions, user, org, old_id = finished_report
    async with sessions() as db:
        with BytesIO(REPLACEMENT) as data:
            new = await routes.upload_brand_analysis_export(
                old_id, 2025, user, org, db, UploadFile(data, filename="updated.csv"),
            )
        assert UUID(new.id) != old_id
        assert new.status == "pending" and not new.download_ready
        assert {s.year: s.filename for s in new.source_files} == {2024: "2024.csv", 2025: "updated.csv"}
    async with sessions() as db:
        fork = await service.BrandAnalysisService(db).get_job(UUID(new.id), org.id)
        assert {s.year: s.file_data for s in fork.source_files} == {**ORIGINALS, 2025: REPLACEMENT}
        await _check_original(db, user, org, old_id)


async def test_market_tracker_rejects_ignored_uploads(finished_report):
    sessions, user, org, old_id = finished_report
    async with sessions() as db:
        job = await routes.create_brand_analysis_job(
            routes.BrandAnalysisCreate(brand_name="Market", mode="helium10_mt360", helium10_market_id=7),
            user, org, db,
        )
        with BytesIO(REPLACEMENT) as data, pytest.raises(HTTPException) as exc:
            await routes.upload_brand_analysis_export(
                UUID(job.id), 2025, user, org, db, UploadFile(data, filename="updated.csv"),
            )
        assert exc.value.status_code == 422
    async with sessions() as db:
        unchanged = await routes.get_brand_analysis_job(UUID(job.id), user, org, db)
        assert unchanged.source_files == []
        await _check_original(db, user, org, old_id)


async def test_internal_fallback_requires_both_uploads_then_works_without_account(finished_report, monkeypatch):
    from app.db import session

    sessions, user, org, _ = finished_report
    monkeypatch.setattr(session, "db_url", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(service.settings, "ANTHROPIC_API_KEY", "")

    async def no_alert(**kwargs):
        pass

    monkeypatch.setattr(service, "_emit_terminal_notification_factory", lambda sessions: no_alert)
    with _capture_dispatch(monkeypatch) as dispatched:
        async with sessions() as db:
            account = AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER,
                                    account_name="Test", marketplace_id="IT", marketplace_country="IT")
            db.add(account)
            await db.flush()
            job = await routes.create_brand_analysis_job(
                routes.BrandAnalysisCreate(brand_name="Example", account_id=str(account.id)), user, org, db,
            )
            job_id = UUID(job.id)
            with BytesIO(b"ASIN,Revenue,Brand\nB000000001,100,Example\nB000000002,400,Other\n") as data:
                await routes.upload_brand_analysis_export(
                    job_id, 2024, user, org, db, UploadFile(data, filename="2024.csv"),
                )
            with pytest.raises(HTTPException) as exc:
                await routes.start_brand_analysis_processing(job_id, user, org, db)
            assert exc.value.status_code == 422
            assert not dispatched
            await db.delete(account)
            await db.commit()
            with BytesIO(b"ASIN,Revenue,Brand\nB000000001,200,Example\nB000000002,600,Other\n") as data:
                draft = await routes.upload_brand_analysis_export(
                    job_id, 2025, user, org, db, UploadFile(data, filename="2025.csv"),
                )
            assert draft.account_id is None
            listed = await routes.list_brand_analysis_jobs(user, org, db)
            assert next(item for item in listed if item.id == job.id).progress_step == "Waiting for processing"
            await routes.start_brand_analysis_processing(job_id, user, org, db)
            listed = await routes.list_brand_analysis_jobs(user, org, db)
            assert next(item for item in listed if item.id == job.id).progress_step == "Queued"
        assert dispatched == [job.id]
    await asyncio.to_thread(service.process_brand_analysis_job, job.id)
    async with sessions() as db:
        ready = await routes.get_brand_analysis_job(job_id, user, org, db)
        assert ready.download_ready, ready.error_message
        assert ready.data_source_name == "manual_upload"
        for year, revenue in [(2024, 100), (2025, 200)]:
            assert ready.metrics[f"total_revenue_{year}"] == revenue
            assert ready.metrics["prospect"][f"revenue_{year}"] == revenue
        assert ready.metrics["market_share_2025"] == 25
        response = await routes.download_brand_analysis_pptx(job_id, user, org, db)
        deck = b"".join([chunk async for chunk in response.body_iterator])
        assert service.validate_pptx_bytes(deck)["slide_count"] >= 4


async def test_rerun_hidden_from_other_organizations(finished_report):
    sessions, user, org, old_id = finished_report
    other_org = Organization(id=uuid4())
    async with sessions() as db:
        with pytest.raises(HTTPException) as exc:
            await routes.start_brand_analysis_processing(old_id, user, other_org, db)
        assert exc.value.status_code == 404
        with BytesIO(REPLACEMENT) as data, pytest.raises(HTTPException) as exc:
            await routes.upload_brand_analysis_export(
                old_id, 2025, user, other_org, db, UploadFile(data, filename="updated.csv"),
            )
        assert exc.value.status_code == 404
        await _check_original(db, user, org, old_id)


@pytest.mark.parametrize("filename,content", [
    ("invalid.csv", b"ASIN,Price\nB000000001,12\n"),
    ("missing.csv", b"ASIN,Revenue\nB000000001,N/A\n"),
    ("broken.xlsx", b"PK\x03\x04truncated"),
])
async def test_invalid_export_rolls_back_copy(finished_report, filename, content):
    sessions, user, org, old_id = finished_report
    async with sessions() as db:
        with BytesIO(content) as data, pytest.raises(HTTPException) as exc:
            await routes.upload_brand_analysis_export(
                old_id, 2025, user, org, db, UploadFile(data, filename=filename),
            )
        assert exc.value.status_code == 422
    async with sessions() as db:
        listed = await routes.list_brand_analysis_jobs(user, org, db)
        assert [job.id for job in listed] == [str(old_id)]
        await _check_original(db, user, org, old_id)


async def test_worker_builds_a_new_valid_deck_from_saved_files(finished_report, monkeypatch):
    from app.db import session

    sessions, user, org, old_id = finished_report
    monkeypatch.setattr(session, "db_url", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(service.settings, "ANTHROPIC_API_KEY", "")

    async def no_alert(**kwargs):
        pass

    monkeypatch.setattr(service, "_emit_terminal_notification_factory", lambda sessions: no_alert)
    async with sessions() as db:
        jobs = service.BrandAnalysisService(db)
        original = await jobs.get_job_for_update(old_id, org.id)
        job = await jobs.copy_for_rerun(original, user.id)
        job.progress_step = "Queued"
        await db.commit()
    await asyncio.to_thread(service.process_brand_analysis_job, str(job.id))
    async with sessions() as db:
        updated = await service.BrandAnalysisService(db).get_job(job.id, org.id)
        assert updated.status in {"completed", "completed_with_limitations"}, updated.error_message
        assert service.validate_pptx_bytes(updated.artifact_data)["slide_count"] >= 4
        history = await routes.list_brand_analysis_jobs(user, org, db)
        assert {item.id for item in history if item.download_ready} == {str(old_id), str(job.id)}


async def test_worker_accepts_limited_product_report_without_claiming_market_totals(finished_report, monkeypatch):
    from app.core import helium10
    from app.db import session

    sessions, user, org, old_id = finished_report
    monkeypatch.setattr(session, "db_url", os.environ["TEST_DATABASE_URL"])
    client = helium10.Helium10Client(helium10.DEFAULT_MCP_URL, api_key="test")
    client.list_markets = lambda: [{"id": 7, "name": "Market", "marketplace": "IT"}]

    def short_page(name, args):
        assert name == "get_market_products"
        count = 2 if args["date_from"].startswith("2025") else 1
        rows = [{"asin": "B000000001", "totalSales": 10, "totalRevenue": 20}]
        return {"data": {"data": rows, "total": count, "last_page": 1, "has_more": False}}

    client.call_tool = short_page
    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: client if oid == org.id else None)
    monkeypatch.setattr(service.BrandAnalysisNarrativeService, "generate", lambda *a, **k: pytest.fail("partial data"))

    async def no_alert(**kwargs):
        pass

    monkeypatch.setattr(service, "_emit_terminal_notification_factory", lambda sessions: no_alert)
    async with sessions() as db:
        job = BrandAnalysisJob(organization_id=org.id, created_by_id=user.id, brand_name="Market",
                               mode="helium10_mt360", language="it", market_query="7", progress_step="Queued")
        db.add(job)
        await db.commit()
    await asyncio.to_thread(service.process_brand_analysis_job, str(job.id))
    async with sessions() as db:
        updated = await service.BrandAnalysisService(db).get_job(job.id, org.id)
        assert updated.status == "completed_with_limitations", updated.error_message
        assert updated.metrics["partial_market"]["2025"]["expected"] == 2
        assert "total_revenue_2025" not in updated.metrics and not updated.narrative
        assert service.validate_pptx_bytes(updated.artifact_data)["slide_count"] == 4
