"""In-process alert-rule evaluation, delivery, and daily digest.

Ported from ``workers/tasks/notifications.py`` so deployments without
Celery/Redis (prod runs APScheduler inside the API process) still evaluate
configurable alert rules — low_stock, price_change, bsr_drop, sync_failure —
and send the daily digest. The Celery tasks delegate here so there is a
single implementation.

Uses a private engine + event loop per run, like the other ``run_*``
entrypoints, because APScheduler executes jobs in worker threads and the
shared asyncpg pool is bound to the API event loop.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Dict, Iterable, List, Optional
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings
from app.services.alert_delivery import (
    destinations, eligible_emails, finish_state, member_preferences, pending_state,
)
from app.core.sync_health import build_sync_incident, normalize_sync_failure_conditions

logger = logging.getLogger(__name__)

MAX_ALERTS_PER_BATCH = 25
DELIVERY_RETRY_AFTER = timedelta(minutes=15)


def _build_dedup_key(event_kind: str, account_id=None, asin: Optional[str] = None) -> str:
    return f"{event_kind}:{account_id or '-'}:{asin or '-'}"


async def _rule_account_ids(db, rule) -> List[UUID]:
    """Account ids a rule may evaluate: its own org's, never another tenant's."""
    from app.models.amazon_account import AmazonAccount

    result = await db.execute(
        select(AmazonAccount.id).where(
            AmazonAccount.organization_id == rule.organization_id
        )
    )
    org_account_ids = set(result.scalars().all())
    if rule.applies_to_accounts:
        org_account_ids &= {UUID(str(a)) for a in rule.applies_to_accounts}
    return list(org_account_ids)


def _serialize_detail(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "hex") and hasattr(value, "version"):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _serialize_detail(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize_detail(item) for item in value]
    return value


def _chunked(items: List[Any], size: int) -> Iterable[List[Any]]:
    for index in range(0, len(items), size):
        yield items[index:index + size]


def _build_batch_payload(rule, alerts) -> tuple[str, Dict[str, Any]]:
    if len(alerts) == 1:
        alert = alerts[0]
        details = dict(alert.details or {})
        details.update(
            {
                "alert_id": str(alert.id),
                "severity": alert.severity,
                "account_id": str(alert.account_id) if alert.account_id else None,
                "asin": alert.asin,
            }
        )
        return alert.message, details

    severity_counts: Dict[str, int] = defaultdict(int)
    for alert in alerts:
        severity_counts[alert.severity] += 1

    return (
        f"{len(alerts)} avvisi attivati per la regola '{rule.name}'",
        {
            "count": len(alerts),
            "rule_name": rule.name,
            "severity_counts": dict(severity_counts),
            "alerts": [
                {
                    "alert_id": str(alert.id),
                    "message": alert.message,
                    "severity": alert.severity,
                    "account_id": str(alert.account_id) if alert.account_id else None,
                    "asin": alert.asin,
                }
                for alert in alerts[:10]
            ],
        },
    )


def _bsr_baseline(history_rows, min_history_points: int):
    by_day: Dict[Any, int] = {}
    for row in history_rows:
        if row.bsr is None or row.bsr <= 0:
            continue
        current = by_day.get(row.date)
        if current is None or row.bsr < current:
            by_day[row.date] = row.bsr

    ordered = sorted(by_day.items(), key=lambda item: item[0], reverse=True)
    if len(ordered) < min_history_points:
        return None

    baseline_values = [bsr for _, bsr in ordered[1:]]
    if not baseline_values:
        return None

    return ordered[0][1], float(median(baseline_values))


async def _create_alert(
    db,
    rule,
    event_kind,
    message,
    severity="warning",
    account_id=None,
    asin=None,
    details=None,
):
    """Create or refresh an unresolved alert for the same incident."""
    from app.models.alert import Alert

    now = datetime.utcnow()
    dedup_key = _build_dedup_key(event_kind, account_id=account_id, asin=asin)
    existing = (
        await db.execute(
            select(Alert).where(
                Alert.rule_id == rule.id,
                Alert.dedup_key == dedup_key,
                Alert.resolved_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if existing:
        existing.message = message
        existing.details = _serialize_detail(details or {})
        existing.severity = severity
        existing.last_seen_at = now
        return existing, False

    alert = Alert(
        rule_id=rule.id,
        account_id=account_id,
        asin=asin,
        event_kind=event_kind,
        dedup_key=dedup_key,
        message=message,
        details=_serialize_detail(details or {}),
        severity=severity,
        is_read=False,
        last_seen_at=now,
        notification_status="pending",
        delivery_state=pending_state(destinations(rule)),
    )
    db.add(alert)
    rule.last_triggered_at = now
    return alert, True


async def _resolve_missing_alerts(db, rule, event_kinds, hold_keys):
    """Resolve stale alerts whose incident is no longer active."""
    from app.models.alert import Alert

    result = await db.execute(
        select(Alert).where(
            Alert.rule_id == rule.id,
            Alert.resolved_at.is_(None),
            Alert.event_kind.in_(event_kinds),
        )
    )
    resolved = 0
    now = datetime.utcnow()
    for alert in result.scalars().all():
        if alert.dedup_key in hold_keys:
            continue
        alert.resolved_at = now
        alert.last_seen_at = now
        resolved += 1
    return resolved


async def _evaluate_low_stock(db, rule):
    from app.models.amazon_account import AmazonAccount
    from app.models.inventory import InventoryData
    from app.services.inventory_metrics import available_inventory_expr, latest_inventory_dates

    threshold = int(rule.conditions.get("threshold", 10))
    recovery_buffer = max(int(rule.conditions.get("recovery_buffer", 2)), 0)

    account_ids = await _rule_account_ids(db, rule)
    if not account_ids:
        return 0

    latest = latest_inventory_dates(account_ids)
    query = select(InventoryData, AmazonAccount.account_name, available_inventory_expr()).join(
        AmazonAccount, AmazonAccount.id == InventoryData.account_id
    ).join(latest, and_(latest.c.account_id == InventoryData.account_id,
                        latest.c.snapshot_date == InventoryData.snapshot_date))
    if rule.applies_to_asins:
        query = query.where(InventoryData.asin.in_(rule.applies_to_asins))

    result = await db.execute(query)
    items = result.all()
    if not items:
        return 0

    created_count = 0
    hold_keys = set()
    for item, account_name, quantity in items:
        dedup_key = _build_dedup_key("low_stock", account_id=item.account_id, asin=item.asin)
        if quantity is None:
            # An unknown reading cannot confirm either a new incident or recovery.
            hold_keys.add(dedup_key)
            continue
        if quantity < threshold + recovery_buffer:
            hold_keys.add(dedup_key)
        if quantity >= threshold:
            continue

        severity = "critical" if quantity == 0 else "warning"
        _, was_created = await _create_alert(
            db,
            rule,
            event_kind="low_stock",
            message=(
                f"Scorte in esaurimento: {item.asin} ha {quantity} unità in {account_name} "
                f"(soglia: {threshold})"
            ),
            severity=severity,
            account_id=item.account_id,
            asin=item.asin,
            details={
                "account_name": account_name,
                "threshold": threshold,
                "recovery_buffer": recovery_buffer,
                "units": quantity,
                "snapshot_date": item.snapshot_date,
                "recommended_action": "Rifornisci o verifica le spedizioni in entrata prima che il prodotto vada esaurito.",
            },
        )
        if was_created:
            created_count += 1

    await _resolve_missing_alerts(db, rule, ["low_stock"], hold_keys)
    return created_count


async def _evaluate_sync_failure(db, rule):
    from app.models.alert import Alert
    from app.models.amazon_account import AmazonAccount

    conditions = normalize_sync_failure_conditions(rule.conditions)

    account_ids = await _rule_account_ids(db, rule)
    if not account_ids:
        return 0

    query = select(AmazonAccount).where(
        AmazonAccount.is_active == True,  # noqa: E712
        AmazonAccount.id.in_(account_ids),
    )

    result = await db.execute(query)
    accounts = result.scalars().all()
    account_ids = {account.id for account in accounts}
    now = datetime.utcnow()

    open_result = await db.execute(
        select(Alert).where(
            Alert.rule_id == rule.id,
            Alert.resolved_at.is_(None),
        )
    )
    open_alerts = open_result.scalars().all()
    open_by_account = {}
    for alert in open_alerts:
        incident_type = alert.event_kind or (alert.details or {}).get("incident_type", "sync_issue")
        open_by_account.setdefault(alert.account_id, {})[incident_type] = alert

    created_count = 0
    for account in accounts:
        incident = build_sync_incident(account, conditions=conditions, now=now)
        existing_alerts = open_by_account.get(account.id, {})

        if incident is None:
            for open_alert in existing_alerts.values():
                open_alert.resolved_at = now
                open_alert.last_seen_at = now
            continue

        incident_type = incident["incident_type"]
        for other_type, open_alert in existing_alerts.items():
            if other_type != incident_type:
                open_alert.resolved_at = now
                open_alert.last_seen_at = now

        current_alert = existing_alerts.get(incident_type)
        if current_alert:
            current_alert.message = incident["message"]
            current_alert.details = _serialize_detail(incident["details"])
            current_alert.severity = incident["severity"]
            current_alert.last_seen_at = now
            continue

        alert = Alert(
            rule_id=rule.id,
            account_id=account.id,
            asin=None,
            event_kind=incident_type,
            dedup_key=_build_dedup_key(incident_type, account_id=account.id),
            message=incident["message"],
            details=_serialize_detail(incident["details"]),
            severity=incident["severity"],
            is_read=False,
            last_seen_at=now,
            notification_status="pending",
        )
        db.add(alert)
        rule.last_triggered_at = now
        created_count += 1

    for account_id, incidents in open_by_account.items():
        if account_id not in account_ids:
            for open_alert in incidents.values():
                open_alert.resolved_at = now
                open_alert.last_seen_at = now

    return created_count


async def _evaluate_price_change(db, rule):
    from app.models.amazon_account import AmazonAccount
    from app.models.product import Product

    min_price = rule.conditions.get("min_price")
    max_price = rule.conditions.get("max_price")
    if min_price is None and max_price is None:
        return 0

    account_ids = await _rule_account_ids(db, rule)
    if not account_ids:
        return 0

    query = select(Product, AmazonAccount.account_name).join(
        AmazonAccount, AmazonAccount.id == Product.account_id
    ).where(
        Product.is_active == True,  # noqa: E712
        Product.current_price.isnot(None),
        Product.account_id.in_(account_ids),
    )
    if rule.applies_to_asins:
        query = query.where(Product.asin.in_(rule.applies_to_asins))

    filters = []
    if min_price is not None:
        filters.append(Product.current_price < min_price)
    if max_price is not None:
        filters.append(Product.current_price > max_price)

    query = query.where(or_(*filters)) if len(filters) == 2 else query.where(filters[0])

    result = await db.execute(query)
    products = result.all()

    count = 0
    hold_keys = set()
    for product, account_name in products:
        current_price = float(product.current_price)
        if min_price is not None and current_price < float(min_price):
            event_kind = "price_below_min"
            message = (
                f"Prezzo sotto il minimo: {product.asin} è ora a {current_price:.2f} "
                f"in {account_name} (min: {float(min_price):.2f})"
            )
        elif max_price is not None and current_price > float(max_price):
            event_kind = "price_above_max"
            message = (
                f"Prezzo sopra il massimo: {product.asin} è ora a {current_price:.2f} "
                f"in {account_name} (max: {float(max_price):.2f})"
            )
        else:
            continue

        hold_keys.add(_build_dedup_key(event_kind, account_id=product.account_id, asin=product.asin))
        _, was_created = await _create_alert(
            db,
            rule,
            event_kind=event_kind,
            message=message,
            severity="warning",
            account_id=product.account_id,
            asin=product.asin,
            details={
                "account_name": account_name,
                "current_price": current_price,
                "min_price": min_price,
                "max_price": max_price,
                "recommended_action": "Controlla le regole di repricing o le modifiche recenti alla scheda prodotto.",
            },
        )
        if was_created:
            count += 1
    await _resolve_missing_alerts(db, rule, ["price_below_min", "price_above_max"], hold_keys)
    return count


async def _evaluate_bsr_drop(db, rule):
    from app.models.amazon_account import AmazonAccount
    from app.models.product import BSRHistory, Product

    drop_percent = float(rule.conditions.get("drop_percent", 20))
    lookback_days = max(int(rule.conditions.get("lookback_days", 7)), 3)
    min_history_points = max(int(rule.conditions.get("min_history_points", 4)), 3)

    account_ids = await _rule_account_ids(db, rule)
    if not account_ids:
        return 0

    query = select(Product, AmazonAccount.account_name).join(
        AmazonAccount, AmazonAccount.id == Product.account_id
    ).where(
        Product.is_active == True,  # noqa: E712
        Product.current_bsr.isnot(None),
        Product.account_id.in_(account_ids),
    )
    if rule.applies_to_asins:
        query = query.where(Product.asin.in_(rule.applies_to_asins))

    result = await db.execute(query)
    products = result.all()

    count = 0
    hold_keys = set()
    for product, account_name in products:
        bsr_query = (
            select(BSRHistory)
            .where(BSRHistory.product_id == product.id)
            .order_by(BSRHistory.date.desc())
            .limit(lookback_days)
        )
        bsr_result = await db.execute(bsr_query)
        baseline = _bsr_baseline(bsr_result.scalars().all(), min_history_points=min_history_points)
        if baseline is None:
            continue

        latest_bsr, baseline_bsr = baseline
        if baseline_bsr <= 0:
            continue

        change_pct = ((latest_bsr - baseline_bsr) / baseline_bsr) * 100
        if change_pct > drop_percent:
            hold_keys.add(_build_dedup_key("bsr_drop", account_id=product.account_id, asin=product.asin))
            _, was_created = await _create_alert(
                db,
                rule,
                event_kind="bsr_drop",
                message=(
                    f"BSR peggiorato per {product.asin} in {account_name}: "
                    f"#{latest_bsr} contro baseline #{baseline_bsr:.0f} ({change_pct:.0f}% peggiore)"
                ),
                severity="warning",
                account_id=product.account_id,
                asin=product.asin,
                details={
                    "account_name": account_name,
                    "baseline_bsr": baseline_bsr,
                    "latest_bsr": latest_bsr,
                    "change_pct": round(change_pct, 1),
                    "threshold_pct": drop_percent,
                    "lookback_days": lookback_days,
                    "recommended_action": "Verifica ranking, prezzo e attività pubblicitaria per capire se il calo è persistente.",
                },
            )
            if was_created:
                count += 1
    await _resolve_missing_alerts(db, rule, ["bsr_drop"], hold_keys)
    return count


async def _evaluate_product_trends(db, rule) -> int:
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.services.data_extraction import VENDOR_REPORT_LAG_DAYS
    from app.services.extraction_runner import SALES_GAP_PUBLISH_LAG_DAYS
    from app.services.product_trends_service import ProductTrendsService

    accounts = await db.execute(select(AmazonAccount.id, AmazonAccount.account_type).where(
        AmazonAccount.organization_id == rule.organization_id,
        AmazonAccount.is_active.is_(True),
    ))
    service = ProductTrendsService(db)
    created = 0
    for account_id, account_type in accounts.all():
        lag = VENDOR_REPORT_LAG_DAYS if account_type == AccountType.VENDOR else SALES_GAP_PUBLISH_LAG_DAYS
        created += await service.evaluate_account_alerts(rule, account_id, date.today() - timedelta(days=lag))
    return created


EVALUATORS = {
    "product_trend": _evaluate_product_trends,
    "low_stock": _evaluate_low_stock,
    "sync_failure": _evaluate_sync_failure,
    "price_change": _evaluate_price_change,
    "bsr_drop": _evaluate_bsr_drop,
}


def _deliverable_rule():
    """Keep earlier weekly alerts out of deliveries and digests while paused."""
    from app.models.alert import AlertRule
    from app.services.brand_intelligence_service import BRAND_INTELLIGENCE_READY_ALERT_TYPE

    return and_(
        AlertRule.is_enabled.is_(True),
        AlertRule.archived_at.is_(None),
        settings.ENABLE_WEEKLY_BRAND_INTELLIGENCE or AlertRule.alert_type != BRAND_INTELLIGENCE_READY_ALERT_TYPE,
    )


def _pending_delivery(cutoff):
    from app.models.alert import Alert
    return and_(
        Alert.resolved_at.is_(None),
        or_(
            Alert.notification_status.in_(["pending", "failed", "partial"]),
            and_(Alert.notification_status == "queued", Alert.last_notification_attempt_at < cutoff),
        ),
    )


async def _deliver_batch(service, rule, alerts, preferences):
    """Send one private batch per eligible destination, never resending successes."""
    targets = destinations(rule)
    eligible = set(eligible_emails(rule, preferences))
    pending = defaultdict(list)
    before = {}
    for alert in alerts:
        initial = alert.delivery_state if alert.delivery_state is not None else pending_state(targets)
        before[alert.id] = {key: dict(row) for key, row in initial.items()}
        for key, row in before[alert.id].items():
            if row["status"] not in ("pending", "failed"):
                continue
            target = targets.get(key)
            if (not rule.is_enabled or rule.archived_at or target is None
                    or (target.channel == "email" and target.address not in eligible)):
                row["status"] = "skipped"
                continue
            pending[key].append(alert)

    for key, batch in pending.items():
        target = targets[key]
        message, details = _build_batch_payload(rule, batch)
        try:
            results = await service.send_alert(
                rule.alert_type,
                message,
                _serialize_detail(details),
                [target.channel],
                [target.address] if target.channel == "email" else None,
                target.address if target.channel == "webhook" else None,
                from_email=settings.SENDGRID_FROM_EMAIL,
            )
            sent = results.get(target.channel, False)
        except Exception as exc:  # never persist provider responses or recipient addresses
            logger.warning("Alert %s delivery failed (%s)", target.channel, type(exc).__name__)
            sent = False
        for alert in batch:
            before[alert.id][key]["status"] = "sent" if sent else "failed"
            alert.last_notification_attempt_at = datetime.utcnow()
            if sent:
                alert.notification_sent_at = alert.last_notification_attempt_at

    for alert in alerts:
        finish_state(alert, before[alert.id])
    return sum(alert.notification_status == "sent" for alert in alerts)


async def _deliver_pending_alerts(db) -> int:
    """Recheck eligibility after evaluation and serialize each batch with rule edits."""
    from app.models.alert import Alert, AlertRule
    from app.services.notification_service import NotificationService

    cutoff = datetime.utcnow() - DELIVERY_RETRY_AFTER
    candidates = await db.execute(
        select(Alert.rule_id, Alert.account_id, Alert.id)
        .join(AlertRule, Alert.rule_id == AlertRule.id)
        .where(_deliverable_rule(), _pending_delivery(cutoff))
        .order_by(Alert.triggered_at.asc())
    )
    groups = defaultdict(list)
    for rule_id, account_id, alert_id in candidates.all():
        groups[(rule_id, account_id)].append(alert_id)

    delivered = 0
    service = NotificationService(sendgrid_api_key=settings.SENDGRID_API_KEY)
    for (rule_id, _), ids in groups.items():
        for batch_ids in _chunked(ids, MAX_ALERTS_PER_BATCH):
            # Lock in the same order as edits (rule first, then alerts). Reload
            # the rule because the scheduler keeps objects across commits.
            rule = await db.scalar(
                select(AlertRule).where(AlertRule.id == rule_id, _deliverable_rule())
                .execution_options(populate_existing=True)
                .with_for_update(skip_locked=True)
            )
            if not rule:
                continue
            rows = await db.scalars(
                select(Alert).where(Alert.rule_id == rule_id, Alert.id.in_(batch_ids), _pending_delivery(cutoff))
                .execution_options(populate_existing=True)
                .with_for_update(skip_locked=True)
            )
            alerts = rows.all()
            preferences = await member_preferences(db, rule.organization_id) if rule.notification_emails else {}
            delivered += await _deliver_batch(service, rule, alerts, preferences)
            await db.commit()
    return delivered


async def check_alerts_once(SessionLocal) -> dict:
    """Evaluate every enabled alert rule, then deliver pending alerts."""
    from app.models.alert import AlertRule
    from app.models.amazon_account import AmazonAccount
    from app.services.product_trends_service import ProductTrendsService, TREND_ALERT_TYPE

    async with SessionLocal() as db:
        # A dashboard visit no longer provisions or mutates a rule. Leave
        # existing disabled rules alone, including intentionally paused ones.
        unconfigured = await db.scalars(select(AmazonAccount.organization_id).where(
            AmazonAccount.is_active.is_(True),
            ~select(AlertRule.id).where(
                AlertRule.organization_id == AmazonAccount.organization_id,
                AlertRule.alert_type == TREND_ALERT_TYPE,
            ).exists(),
        ).distinct())
        for org_id in unconfigured:
            await ProductTrendsService(db)._ensure_trend_alert_rule(org_id)

        result = await db.execute(
            select(AlertRule).where(AlertRule.is_enabled.is_(True), AlertRule.archived_at.is_(None))
        )
        rules = result.scalars().all()

        triggered = 0
        for rule in rules:
            rule_id = rule.id
            evaluator = EVALUATORS.get(rule.alert_type)
            if evaluator is None:
                # Readiness rules are triggered by their own pipeline.
                continue
            try:
                async with db.begin_nested():
                    count = await evaluator(db, rule)
                triggered += count
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to check alert rule %s: %s", rule_id, exc)

        await db.commit()

        delivered = await _deliver_pending_alerts(db)
        await db.commit()

    logger.info(
        "Alert check complete: %s rules, %s triggered, %s delivered",
        len(rules), triggered, delivered,
    )
    return {"checked": len(rules), "triggered": triggered, "delivered": delivered}


async def send_daily_digests_once(SessionLocal) -> dict:
    """Send daily metrics with explicit account coverage to each opted-in user."""
    from app.models.alert import Alert, AlertRule
    from app.models.user import Organization, OrganizationMember, User
    from app.services.analytics_service import AnalyticsService
    from app.services.notification_service import NotificationService
    from app.services.scheduled_report_utils import get_timezone, utcnow

    async with SessionLocal() as db:
        result = await db.execute(
            select(User, Organization)
            .join(OrganizationMember, OrganizationMember.user_id == User.id)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(User.is_active == True)  # noqa: E712
        )
        users = result.all()

        notification_service = NotificationService(sendgrid_api_key=settings.SENDGRID_API_KEY)
        analytics_service = AnalyticsService(db)

        sent_count = failed = blocked = 0
        # A send-only key may not authorize the non-sending credits probe.
        # In that case the first actual rejection is authoritative for this batch.
        email_issue = "credits_exhausted" if await notification_service.credits_exhausted() else None
        metrics_by_org = {}
        for user, org in users:
            prefs = (org.settings or {}).get(f"notification_prefs_{user.id}") or {}
            if not prefs.get("daily_digest", True):
                continue
            try:
                if org.id not in metrics_by_org:
                    try:
                        today = utcnow().astimezone(get_timezone(org.timezone)).date()
                    except ValueError:
                        today = utcnow().date()
                    metrics_by_org[org.id] = await analytics_service.daily_digest_metrics(org.id, today)
                digest_kpis = metrics_by_org[org.id]
                if not digest_kpis:
                    continue
                if email_issue:
                    blocked += 1
                    continue

                alerts_rows = await db.execute(
                    select(Alert)
                    .join(AlertRule, Alert.rule_id == AlertRule.id)
                    .where(
                        _deliverable_rule(),
                        AlertRule.organization_id == org.id,
                        prefs.get("alert_emails", True),
                        prefs.get("sync_notifications", False) or AlertRule.alert_type != "sync_failure",
                        Alert.triggered_at >= datetime.utcnow() - timedelta(hours=24),
                    )
                    .order_by(Alert.triggered_at.desc())
                    .limit(5)
                )
                recent_alerts = [
                    {"message": alert.message} for alert in alerts_rows.scalars().all()
                ]

                sent = await notification_service.send_daily_digest(
                    to_email=user.email,
                    kpis=digest_kpis,
                    alerts=recent_alerts,
                    from_email=settings.SENDGRID_FROM_EMAIL,
                )
                if sent:
                    sent_count += 1
                else:
                    failed += 1
                    email_issue = notification_service.last_email_issue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                logger.warning("Daily digest failed (%s)", type(exc).__name__)

        if failed or blocked:
            status = "partial" if sent_count else ("failed" if failed else "blocked")
        else:
            status = "accepted" if sent_count else "skipped"
        result = {
            "sent": sent_count, "total_users": len(users), "failed": failed,
            "blocked": blocked, "credits_exhausted": email_issue == "credits_exhausted",
            "status": status, "email_issue": email_issue,
        }
        log = logger.warning if failed or blocked else logger.info
        log("Daily digest delivery: accepted=%d failed=%d blocked=%d credits_exhausted=%s status=%s email_issue=%s",
            sent_count, failed, blocked, result["credits_exhausted"], status, email_issue)
        return result


def _run_with_private_engine(job_name: str, coro_fn):
    """Run an async job on a private engine + fresh event loop."""
    from app.db.session import db_url as _db_url

    engine = create_async_engine(_db_url, echo=False, pool_size=2, max_overflow=1)
    SessionLocal = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro_fn(SessionLocal))
    except Exception:
        logger.exception("In-process %s failed", job_name)
        return None
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()


def run_alert_check():
    """In-process scheduler entrypoint mirroring Celery ``check_alerts``."""
    return _run_with_private_engine("alert check", check_alerts_once)


def run_daily_digest():
    """In-process scheduler entrypoint mirroring Celery ``send_daily_digests``."""
    if not settings.SENDGRID_API_KEY:
        # Short-circuit before any engine work: nothing can be delivered.
        logger.info("Daily digest skipped: SendGrid not configured")
        return {"skipped": True, "reason": "sendgrid_not_configured", "sent": 0}
    result = _run_with_private_engine("daily digest", send_daily_digests_once)
    # APScheduler reports a normal return as success even when no email was accepted.
    if result is None:
        raise RuntimeError("Daily digest job failed")
    if result["status"] in {"failed", "blocked"}:
        raise RuntimeError(
            f"Daily digest {result['status']}: {result['email_issue'] or 'delivery_failed'} "
            f"failed={result['failed']} blocked={result['blocked']}"
        )
    return result
