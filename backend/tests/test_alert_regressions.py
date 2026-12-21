"""Exercise the live alert contracts using local fixtures and a dummy sender."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql

from app.api import deps
from app.api.v1 import alerts as api
from app.models.alert import Alert, AlertRule
from app.services.alert_check_service import _deliver_batch, _deliver_pending_alerts
from app.services.alert_delivery import destinations, pending_state, member_preferences, eligible_emails


def rule_for(kind="low_stock"):
    return AlertRule(id=uuid4(), organization_id=uuid4(), name="Test", alert_type=kind,
                     is_enabled=True, conditions={"threshold": 0}, notification_channels=["email"],
                     notification_emails=["first@example.com"])


def incident(rule):
    return Alert(id=uuid4(), rule_id=rule.id, message="Test", severity="critical",
                 triggered_at=datetime.now(timezone.utc), last_seen_at=datetime.now(timezone.utc),
                 event_kind="test", dedup_key="test", notification_status="pending")


def mock_db(rule, alerts):
    return NS(
        execute=AsyncMock(return_value=NS(scalar_one_or_none=lambda: rule, all=lambda: [])),
        scalars=AsyncMock(return_value=alerts), refresh=AsyncMock(), flush=AsyncMock(),
        delete=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_archiving_never_deletes_rule_or_history_and_cancels_queued_alerts():
    rule = rule_for()
    alert = incident(rule)
    rule.alerts = [alert]
    db = mock_db(rule, [alert])
    await api.delete_alert_rule(rule.id, None, NS(id=rule.organization_id), db)
    db.delete.assert_not_awaited()
    assert rule.archived_at and not rule.is_enabled and not rule.notification_emails
    assert rule.alerts == [alert] and alert.notification_status == "skipped"
    assert "archived_at IS NULL" not in str(api._alert_select())


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [[], None])
async def test_clear_last_recipient_works_for_current_and_legacy_forms(value):
    rule = rule_for()
    alert = incident(rule)
    db = mock_db(rule, [alert])
    response = await api.update_alert_rule(
        rule.id, api.AlertRuleUpdate(notification_emails=value, conditions={"threshold": 0}),
        None, NS(id=rule.organization_id), db,
    )
    assert response.notification_emails == response.effective_notification_emails == []
    assert response.conditions["threshold"] == 0
    assert alert.notification_status == "skipped"
    assert "notification_prefs_" in str(db.execute.await_args.args[0].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True},
    ))


@pytest.mark.asyncio
async def test_updates_keep_omitted_destinations_and_reject_type_conversion():
    rule = rule_for("sync_failure")
    db = mock_db(rule, [])
    org = NS(id=rule.organization_id)
    saved = await api.update_alert_rule(
        rule.id, api.AlertRuleUpdate(conditions={"grace_period_minutes": 0}), None, org, db)
    assert saved.conditions["grace_period_minutes"] == 0
    assert saved.notification_emails == ["first@example.com"]
    with pytest.raises(HTTPException, match="cannot change type"):
        await api.update_alert_rule(rule.id, api.AlertRuleUpdate(alert_type="bsr_drop"), None, org, db)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["brand_analysis_failed", "brand_analysis_ready", "brand_intelligence_ready", "product_trend"])
async def test_system_rules_remain_readable_but_cannot_be_edited_or_archived(kind):
    rule = rule_for(kind)
    db = mock_db(rule, [])
    org = NS(id=rule.organization_id)
    assert (await api.get_alert_rule(rule.id, None, org, db)).alert_type == kind
    with pytest.raises(HTTPException, match="read-only"):
        await api.update_alert_rule(rule.id, api.AlertRuleUpdate(name="Changed"), None, org, db)
    with pytest.raises(HTTPException, match="read-only"):
        await api.delete_alert_rule(rule.id, None, org, db)
    assert rule.is_enabled and not rule.archived_at


@pytest.mark.asyncio
async def test_member_opt_out_and_disabled_rule_override_queue():
    rule = rule_for()
    db = NS(execute=AsyncMock(return_value=NS(all=lambda: [
        ("FIRST@example.com", True, {"alert_emails": False}),
        ("inactive@example.com", False, None),
        ("team@example.com", True, {"alert_emails": True, "sync_notifications": False}),
    ])))
    prefs = await member_preferences(db, rule.organization_id)
    rule.notification_emails.extend(["inactive@example.com", "team@example.com", "other@example.com"])
    assert eligible_emails(rule, prefs) == ["team@example.com", "other@example.com"]
    rule.alert_type = "sync_failure"
    assert eligible_emails(rule, prefs) == ["other@example.com"]
    rule.notification_emails = ["first@example.com"]
    sender = NS(send_alert=AsyncMock())
    for enabled, preferences in [(True, prefs), (False, {})]:
        rule.is_enabled = enabled
        alert = incident(rule)
        assert not await _deliver_batch(sender, rule, [alert], preferences)
        assert alert.notification_status == "skipped"
    sender.send_alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_destinations_have_separate_results_and_only_failed_receivers_retry():
    rule = rule_for()
    rule.notification_channels.append("webhook")
    rule.webhook_url = "https://example.invalid/private"
    rule.notification_emails.extend(["second@example.com", "Second@example.com"])
    alert = incident(rule)
    sender = NS(send_alert=AsyncMock(side_effect=[
        {"email": True}, {"email": False}, {"webhook": True}, {"email": True},
    ]))
    assert await _deliver_batch(sender, rule, [alert], {}) == 0
    assert alert.notification_status == "partial"
    assert [call.args[4] for call in sender.send_alert.await_args_list] == [
        ["first@example.com"], ["second@example.com"], None,
    ]
    response = api._row_to_alert_response(alert, rule.name, rule.alert_type)
    assert [r.status for r in response.delivery] == ["sent", "failed", "sent"]
    assert "example" not in response.model_dump_json() and "example" not in str(alert.delivery_state)
    assert await _deliver_batch(sender, rule, [alert], {}) == 1
    assert sender.send_alert.await_count == 4
    assert sender.send_alert.await_args.args[4] == ["second@example.com"]
    assert alert.notification_status == "sent" and not alert.notification_error


@pytest.mark.asyncio
async def test_retry_never_redirects_an_old_alert_to_a_new_recipient():
    rule = rule_for()
    alert = incident(rule)
    alert.delivery_state = pending_state(destinations(rule))
    rule.notification_emails = ["new@example.com"]
    sender = NS(send_alert=AsyncMock())
    assert not await _deliver_batch(sender, rule, [alert], {})
    sender.send_alert.assert_not_awaited()
    assert alert.notification_status == "skipped"


@pytest.mark.asyncio
async def test_worker_rechecks_eligibility_before_delivery():
    db = NS(execute=AsyncMock(return_value=NS(all=lambda: [(uuid4(), None, uuid4())])),
            scalar=AsyncMock(return_value=None))
    assert await _deliver_pending_alerts(db) == 0
    for query in (db.execute, db.scalar):
        sql = str(query.await_args.args[0])
        assert "is_enabled IS true" in sql and "archived_at IS NULL" in sql


def test_scoped_counts_history_and_mark_read_share_same_filters():
    # Exercise real SQL predicates against a tiny in-memory database. Only
    # scalar columns are needed. No PostgreSQL or user credentials involved.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    org_id = uuid4()
    a, b, c = uuid4(), uuid4(), uuid4()
    app = FastAPI()
    app.include_router(api.router, prefix="/alerts")
    app.dependency_overrides[deps.get_current_user] = lambda: NS(id=uuid4())
    app.dependency_overrides[deps.get_user_organization] = lambda: NS(id=org_id)
    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE alert_rules(id TEXT, organization_id TEXT, alert_type TEXT, "
                             "is_enabled INTEGER, archived_at TEXT)")
        conn.exec_driver_sql("CREATE TABLE alerts(id TEXT, rule_id TEXT, account_id TEXT, severity TEXT, is_read INTEGER, triggered_at TEXT)")
        for oid, account, severity in [(org_id, a, "warning"), (org_id, a, "critical"), (org_id, b, "critical"),
                                       (org_id, c, "critical"), (uuid4(), a, "critical")]:
            rule_id = uuid4().hex
            conn.exec_driver_sql("INSERT INTO alert_rules VALUES (?,?, 'low_stock',1,NULL)", (rule_id, oid.hex))
            conn.exec_driver_sql("INSERT INTO alerts VALUES (?,?,?,?,0,NULL)", (uuid4().hex, rule_id, account.hex, severity))

        async def execute(statement):
            if statement.is_select and statement.column_descriptions[0].get("expr") is Alert:
                ids = conn.execute(statement.with_only_columns(Alert.id)).all()
                assert len(ids) == 2
                return NS(all=lambda: [])
            return conn.execute(statement)

        app.dependency_overrides[deps.get_db] = lambda: NS(execute=execute)
        client = TestClient(app)
        filters = {"account_ids": [str(a), str(b)], "severity": "critical", "status": "unread"}
        assert client.get("/alerts/summary").json()["unread_count"] == 4
        assert client.get("/alerts/summary", params=filters).json()["critical_count"] == 2
        assert client.get("/alerts", params=filters).json()["total"] == 2
        assert client.patch("/alerts", json={"scope": "filtered"}).status_code == 422
        assert client.patch("/alerts", json={"scope": "filtered", **filters}).json() == {"updated": 2, "unread_count": 2}
        assert client.get("/alerts/summary", params=filters).json()["critical_count"] == 0
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM alerts WHERE is_read = 0").scalar() == 3
    engine.dispose()
