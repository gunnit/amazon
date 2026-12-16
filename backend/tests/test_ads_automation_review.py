"""Dry-run service journeys with fixed clocks and independent source evidence."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.services.ads_automation import intake
from app.services.ads_automation.review import RequestChange, Review, State, Window

START = datetime(2026, 12, 17, 23, tzinfo=timezone.utc)  # Friday midnight in Rome
END = START + timedelta(hours=2)
ACTOR = uuid4()
ACTIVE, PAUSED = "900001", "900002"
PAUSE = Window(weekdays=[4], start_hour=0, end_hour=2, action="pause")
RESUME = Window(weekdays=[4], start_hour=0, end_hour=2, action="resume")
ADJUST = Window(weekdays=[4], start_hour=0, end_hour=2, action="bid", percent=10, keyword_id="8001")


def source(now=START, campaign=ACTIVE):
    return intake.example("account-1", campaign, now)


def view(state, now=START, campaign=ACTIVE):
    return Review(state, source(now, campaign), now, demo=True)


def request(state, kind, **fields):
    return RequestChange(policy=state.policy, revision=0, kind=kind, **fields)


def approve(review, kind, **fields):
    change = request(review.state, kind, **fields)
    event = uuid4()
    review.apply(change, review.plan(change), event, ACTOR)
    return event


def test_example_end_to_end_preview_and_reversible_bid_leave_evidence_unchanged():
    state, evidence = State(), source()
    original = evidence.model_dump_json()
    review = Review(state, evidence, START, demo=True)
    assert not review.problems and len(review.hours) == 24
    up, down, thin = [review.proposal(target) for target in review.targets.values()]
    assert (up["clicks"], up["spend"], up["sales"]) == (112, Decimal("58.80"), Decimal("352.80"))
    assert (up["proposed_bid"], down["proposed_bid"], thin["proposed_bid"]) == (
        Decimal("0.88"), Decimal("0.63"), None,
    )
    change = request(state, "bid", keyword_id=up["keyword_id"])
    plan = review.plan(change)
    assert all(value in plan["description"] for value in ("0,80", "0,88", "ROAS", up["asin"], "8001"))
    assert not state.bids and not state.undoable()
    event = uuid4()
    review.apply(change, plan, event, ACTOR)
    assert state.undoable() == {event}
    edited = Review(state, evidence, START, demo=True)
    assert edited.first.bid == up["proposed_bid"]
    with pytest.raises(ValueError):
        edited.plan(change)
    state.discard(event)
    with pytest.raises(ValueError):
        state.discard(event)
    assert Review(state, evidence, START, demo=True).first.bid == Decimal("0.80")
    assert evidence.model_dump_json() == original


def test_undo_does_not_reset_rolling_three_bid_limit():
    state = State()
    for _ in range(3):
        event = approve(view(state), "bid", keyword_id="8001")
        state.discard(event)
    with pytest.raises(ValueError, match="24 ore"):
        approve(view(state, START + timedelta(hours=23)), "bid", keyword_id="8002")
    approve(view(state, START + timedelta(days=1)), "bid", keyword_id="8002")


@pytest.mark.parametrize(("kind", "fields"), [
    ("disable", {}), ("bid", {}), ("bid", {"keyword_id": "other"}), ("bid", {"keyword_id": "8003"}),
    ("bid", {"rule": PAUSE, "keyword_id": "8001"}), ("rule", {"rule": RESUME}),
    ("rule", {"rule": PAUSE.model_copy(update={"keyword_id": "8001"})}),
    ("rule", {"rule": ADJUST.model_copy(update={"keyword_id": None})}),
    ("rule", {"rule": ADJUST.model_copy(update={"keyword_id": "other"})}),
    ("rule", {"rule": ADJUST.model_copy(update={"keyword_id": "8003"})}),
])
def test_refuse_unsuitable_recipient_or_combination(kind, fields):
    state = State()
    with pytest.raises(ValueError):
        approve(view(state), kind, **fields)
    assert not state.undoable()


def test_stale_unsaved_or_missing_evidence_and_paused_campaign():
    state = State()
    bid = request(state, "bid", keyword_id="8001")
    unsaved = state.policy.model_copy(update={"goal": Decimal("8")})
    with pytest.raises(ValueError, match="Salva"):
        view(state).plan(bid.model_copy(update={"policy": unsaved}))
    for review in (
        Review(state, None, START, demo=False),
        Review(state, source(), START + timedelta(minutes=16), demo=True),
        view(state, campaign=PAUSED),
    ):
        for change in (bid, request(state, "rule", rule=ADJUST)):
            with pytest.raises(ValueError):
                review.plan(change)


def test_bid_and_restoration_headroom_are_enforced_at_preview():
    state = State()
    state.policy = state.policy.model_copy(update={"max_bid": Decimal(".85")})
    assert view(state).plan(request(state, "bid", keyword_id="8001"))["after"] == "0.85"
    with pytest.raises(ValueError):
        approve(view(state), "rule", rule=ADJUST)
    state.policy = state.policy.model_copy(update={"max_daily_spend": Decimal("13.19")})
    with pytest.raises(ValueError, match="residua"):
        approve(view(state), "bid", keyword_id="8001")
    # 12.40 spent; a lower 0.72 bid could start, but the original 0.80 cannot be restored.
    with pytest.raises(ValueError, match="ripristino"):
        approve(view(state), "rule", rule=ADJUST.model_copy(update={"percent": -10}))


@pytest.mark.parametrize(("campaign", "rule", "before", "after"), [
    (ACTIVE, PAUSE, "ENABLED", "PAUSED"), (PAUSED, RESUME, "PAUSED", "ENABLED"),
    (ACTIVE, ADJUST, "0.80", "0.88"),
])
def test_scheduled_apply_hold_restore_and_replay_through_serialized_state(campaign, rule, before, after):
    state = State()
    preview = view(state, START - timedelta(minutes=1), campaign)
    change = request(state, "rule", rule=rule)
    plan = preview.plan(change)
    assert all(part in plan["description"] for part in ("ven", "00:00", "02:00", "Europe/Rome"))
    event = uuid4()
    preview.apply(change, plan, event, ACTOR)
    assert preview.tick() is None
    assert state.schedule.approver == ACTOR and not state.schedule.marker
    assert view(state, START, campaign).tick()
    saved = State.model_validate_json(state.model_dump_json())
    assert saved.schedule.marker.before == before and saved.schedule.marker.after == after
    live = view(saved, START, campaign)
    assert live.tick() is None
    if rule.action == "bid":
        assert live.first.bid == Decimal(after) and live.targets["8002"].bid == Decimal(".70")
    else:
        assert {t.campaign_state for t in live.targets.values()} == {after}
    assert view(saved, END, campaign).tick()
    assert view(saved, END, campaign).tick() is None
    assert saved.schedule.marker is None and saved.undoable() == {event}
    restored = view(saved, END, campaign)
    assert restored.first.bid == Decimal(".80")
    assert restored.first.campaign_state == ("PAUSED" if campaign == PAUSED else "ENABLED")


def test_approval_excludes_other_rules_or_bids_and_disable_preserves_earlier_overlay():
    state = State()
    event = approve(view(state), "bid", keyword_id="8001")
    with pytest.raises(ValueError):
        approve(view(state), "rule", rule=ADJUST)
    scheduled = approve(view(state), "rule", rule=PAUSE)
    assert view(state).tick()
    assert state.undoable() == {scheduled}
    with pytest.raises(ValueError):
        state.discard(event)
    with pytest.raises(ValueError):
        approve(view(state), "bid", keyword_id="8002")
    with pytest.raises(ValueError):
        approve(view(state), "rule", rule=RESUME)
    approve(view(state), "disable")
    assert state.undoable() == {event}
    assert view(state).first.campaign_state == "ENABLED"
    assert view(state).first.bid == Decimal("0.88")


def test_repeated_warnings_are_suppressed_and_fresh_current_state_is_required_for_restore():
    state = State()
    approve(view(state), "rule", rule=ADJUST)
    missing = Review(state, None, START, demo=True)
    assert missing.tick() and not state.schedule.marker
    assert missing.tick() is None
    assert view(state).tick() and state.schedule.warning is None
    assert Review(state, source(), END, demo=True).tick()
    assert state.schedule.marker and state.schedule.warning
    fresh = source(END)
    fresh.hours.clear()
    assert Review(state, fresh, END, demo=True).tick()
    assert not state.schedule.warning and not state.schedule.marker


def test_rule_expires_after_seven_days_without_starting_a_new_occurrence():
    state = State()
    approve(view(state), "rule", rule=PAUSE)
    assert view(state).tick()
    later = START + timedelta(days=7)
    assert "scaduta" in Review(state, None, later, demo=True).tick()
    assert state.schedule is None and not state.undoable()
    assert view(state, later).first.campaign_state == "ENABLED"


def test_cap_exhaustion_removes_increase_once_and_cannot_reapply_in_same_window():
    state = State()
    approve(view(state), "rule", rule=ADJUST)
    assert view(state).tick()
    spent = source()
    spent.targets = [t.model_copy(update={"daily_spend": Decimal(50)}) for t in spent.targets]
    assert Review(state, spent, START, demo=True).tick()
    assert not state.schedule.marker and view(state).tick() is None
    assert view(state).first.bid == Decimal("0.80")


def test_external_baseline_change_blocks_rule_at_first_activation():
    state = State()
    approve(view(state), "rule", rule=ADJUST)
    changed = source()
    changed.targets[0] = changed.targets[0].model_copy(update={"bid": Decimal("1.11")})
    assert Review(state, changed, START, demo=True).tick()
    assert state.schedule.warning and not state.schedule.marker


def test_hourly_gaps_and_mixed_provenance_disable_schedules_only():
    state = State()
    partial = source()
    partial.hours.pop()
    for review in (Review(state, partial, START, demo=True), Review(state, source(), START, demo=False)):
        assert review.hour_error and not review.hours
        with pytest.raises(ValueError):
            approve(review, "rule", rule=PAUSE)
        assert review.proposal(review.first)["proposed_bid"] == Decimal("0.88")


def test_stream_and_reports_require_matching_scope_and_provenance():
    # Reuse the in-memory reporting fixture; keep the real validation in place.
    with patch.object(intake, "validate_export", wraps=intake.validate_export) as validate:
        synthetic = source()
    bundle = validate.call_args.args[0].bundle
    scope = ("account_id", "profile_id", "marketplace_id", "campaign_id", "currency", "timezone")
    stream = intake.StreamExport(
        source="amazon-marketing-stream",
        rows=[row.model_copy(update={"source": "ads"}) for row in synthetic.hours],
        **{field: getattr(bundle, field) for field in scope},
    )
    export = intake.Export(bundle=bundle, stream=stream)
    evidence = intake.validate_export(export, START)
    assert evidence.report_ids == synthetic.report_ids
    assert len(Review(State(), evidence, START, demo=False).hours) == 24
    for field in scope:
        other = stream.model_copy(update={field: "different"})
        with pytest.raises(ValueError, match="altro account"):
            intake.validate_export(intake.Export(bundle=bundle, stream=other), START)
    with pytest.raises(ValueError, match="15 minuti"):
        intake.validate_export(export, START + timedelta(minutes=16))
    stream.rows[0] = synthetic.hours[0]
    with pytest.raises(ValueError, match="Fonte"):
        intake.validate_export(export, START)


def test_undo_active_schedule_discards_only_its_projection():
    state = State()
    event = approve(view(state), "rule", rule=PAUSE)
    assert view(state).tick()
    assert view(state).first.campaign_state == "PAUSED"
    state.discard(event)
    assert view(state).first.campaign_state == "ENABLED"
    assert view(state).tick() is None and not state.undoable()


def test_refresh_during_schedule_distinguishes_new_metrics_from_inventory_changes():
    original = source()
    refreshed = source(START + timedelta(days=1))
    refreshed.targets.reverse()
    target = refreshed.targets[0]
    refreshed.targets[0] = target.model_copy(update={"daily_spend": Decimal("21.47")})
    assert original.inventory() == refreshed.inventory()
    for changed in (
        {"bid": Decimal("1.11")}, {"campaign_state": "PAUSED"}, {"keyword_id": "9007"},
        {"timezone": "UTC"}, {"ad_group_id": "5009"}, {"asin": "B00000TEST"}, {"profile_id": "100"},
    ):
        refreshed.targets[0] = target.model_copy(update=changed)
        assert original.inventory() != refreshed.inventory()
