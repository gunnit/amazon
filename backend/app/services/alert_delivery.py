"""Shared recipient policy for the rule preview and the in-process sender."""
from __future__ import annotations

from dataclasses import dataclass
import hmac
from typing import Iterable

from sqlalchemy import String, cast, select

from app.config import settings
from app.models.alert import Alert
from app.models.user import Organization, OrganizationMember, User

RETRYABLE = ("pending", "queued", "failed", "partial")
MANUAL_TYPES = {"low_stock", "sync_failure", "price_change", "bsr_drop"}


def normalize_emails(emails: Iterable[str] | None) -> list[str]:
    return list(dict.fromkeys(address.strip().lower() for address in emails or [] if address.strip()))


async def member_preferences(db, organization_id):
    """Only members of this organization can override its explicit email rules."""
    rows = await db.execute(
        select(User.email, User.is_active, Organization.settings["notification_prefs_" + cast(User.id, String)])
        .select_from(User)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .join(Organization, Organization.id == OrganizationMember.organization_id)
        .where(Organization.id == organization_id)
    )
    return {
        address.strip().lower(): (prefs or {}) if active else {"alert_emails": False}
        for address, active, prefs in rows.all()
    }


def eligible_emails(rule, preferences) -> list[str]:
    if not rule.is_enabled or rule.archived_at or "email" not in (rule.notification_channels or []):
        return []
    allowed = []
    for address in normalize_emails(rule.notification_emails):
        prefs = preferences.get(address, {})
        if not prefs.get("alert_emails", True):
            continue
        # An external recipient has no Inthezon notification settings.
        if rule.alert_type == "sync_failure" and address in preferences and not prefs.get("sync_notifications", False):
            continue
        allowed.append(address)
    return allowed


@dataclass(frozen=True)
class Destination:
    channel: str
    address: str
    ordinal: int

    def key(self, rule_id):
        # A stable identifier within one rule. Never copy email addresses or
        # webhook URLs to alert history, provider payloads or error messages.
        data = f"alert-target:{rule_id}:{self.channel}:{self.address}".encode()
        return hmac.digest(settings.APP_SECRET_KEY.encode(), data, "sha256").hex()


def destinations(rule) -> dict[str, Destination]:
    targets = []
    channels = rule.notification_channels or []
    if "email" in channels:
        targets.extend(Destination("email", address, i)
                       for i, address in enumerate(normalize_emails(rule.notification_emails), 1))
    if "webhook" in channels and rule.webhook_url:
        targets.append(Destination("webhook", rule.webhook_url, 1))
    return {target.key(rule.id): target for target in targets}


def pending_state(targets):
    return {key: {"channel": target.channel, "ordinal": target.ordinal, "status": "pending"}
            for key, target in targets.items()}


def finish_state(alert, state):
    statuses = {row["status"] for row in state.values()}
    alert.delivery_state = state
    if "failed" in statuses:
        alert.notification_status = "partial" if "sent" in statuses else "failed"
        alert.notification_error = "One or more destinations failed"
    elif "pending" in statuses:
        alert.notification_status = "pending"
        alert.notification_error = None
    else:
        alert.notification_status = "sent" if "sent" in statuses else "skipped"
        alert.notification_error = None


async def reconcile_queue(db, rule, previous):
    """Retire removed destinations. Never forward old incidents to new recipients."""
    retained = destinations(rule) if rule.is_enabled and not rule.archived_at else {}
    if retained == previous and rule.is_enabled:
        return
    rows = await db.scalars(
        select(Alert).where(
            Alert.rule_id == rule.id,
            Alert.notification_status.in_(RETRYABLE),
        ).with_for_update()
    )
    for alert in rows:
        initial = alert.delivery_state if alert.delivery_state is not None else pending_state(previous)
        state = {
            key: {**row, "status": "skipped"} if key not in retained and row["status"] != "sent" else row
            for key, row in initial.items()
        }
        finish_state(alert, state)
