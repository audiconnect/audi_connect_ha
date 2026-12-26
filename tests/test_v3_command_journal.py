"""One command execution history for both normal and engineering actions."""

from pathlib import Path

from custom_components.audiconnect.v3.command_journal import (
    CommandRecord,
    HISTORY_LIMIT,
)
from custom_components.audiconnect.v3.development_profiles import DevelopmentProfile
from custom_components.audiconnect.v3.profile_store import restore_profile
from custom_components.audiconnect.v3.registry import CapabilityRegistry, VehicleContext

ROOT = Path(__file__).resolve().parents[1] / "custom_components/audiconnect/v3"


def model():
    return CapabilityRegistry.from_json_file(ROOT / "full_catalog.json")


def test_shared_journal_survives_restart_without_replaying():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    attempt = p.begin_test("charging", "start", "cariad.charging.start", now=10)
    p.observe_http(attempt.sequence, 200)
    p.confirm(attempt.sequence, worked=True, inspected_vehicle=True, now=20)
    p.track_command(
        CommandRecord.begin("charging", "stop", "cariad.charging.stop", 200)
    )
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert [record.origin for record in recovered.command_journal] == [
        "workbench",
        "home_assistant",
    ]
    assert recovered.command_journal[0].state == "verified"
    assert recovered.last_command is recovered.command_journal[1]
    assert recovered.last_command.unresolved


def test_history_is_bounded():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    for i in range(HISTORY_LIMIT + 5):
        record = CommandRecord.begin("charging", "start", "cariad.charging.start", i)
        record.state = "backend_completed"
        p.track_command(record)
    assert len(p.command_journal) == HISTORY_LIMIT
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert len(recovered.command_journal) == HISTORY_LIMIT


def test_context_change_invalidates_evidence_but_preserves_pending_action():
    old = VehicleContext(auth="auth0", region="DE")
    new = VehicleContext(auth="auth0", region="BE")
    p = DevelopmentProfile(model(), old, cooldown_seconds=0)
    attempt = p.begin_test("charging", "start", "cariad.charging.start", now=10)
    p.observe_http(attempt.sequence, 200)
    restored = restore_profile(model(), new, p.snapshot())
    assert restored.discovery.context == new
    assert restored.discovery._active is not None
    assert restored.invalidated_attempt_sequence == attempt.sequence
    restored.confirm(attempt.sequence, worked=True, inspected_vehicle=True, now=20)
    assert restored.control_results == {}
    assert restored.active == {}
    assert restored.command_journal[-1].state == "verified"


def test_old_uncertain_command_does_not_block_or_exhaust_journal():
    from custom_components.audiconnect.v3.command_journal import (
        check_command_sequence,
        unresolved_normal_commands,
    )
    import pytest

    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    uncertain = CommandRecord.begin("access", "unlock", "cariad.access.unlock", 1)
    uncertain.state = "uncertain"
    p.track_command(uncertain)
    check_command_sequence(p, 100, capability="climate", action="stop")
    with pytest.raises(RuntimeError, match="uncertain"):
        check_command_sequence(p, 10, capability="access", action="lock")
    check_command_sequence(p, 100, capability="access", action="lock")
    for i in range(HISTORY_LIMIT + 2):
        other = CommandRecord.begin(
            "climate", "start", "cariad.climate.start.stored", 100 + i * 20
        )
        other.observe_http(200)
        other.observe_backend("backend_completed", other.started_at)
        p.track_command(other)
    assert len(p.command_journal) == HISTORY_LIMIT
    restored = restore_profile(model(), p.discovery.context, p.snapshot())
    assert not unresolved_normal_commands(restored)
    check_command_sequence(restored, 3000, capability="access", action="lock")
    check_command_sequence(restored, 3000, capability="charging", action="start")


def test_control_resolution_only_blocks_affected_capability():
    from types import SimpleNamespace as NS
    from custom_components.audiconnect.v3.control_resolution import control_decision
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi", "Q8", "q8", "DE")
    car.auth_family = "auth0"
    car.advertised_capabilities.update({"access", "remoteLockUnlock", "charging"})
    p = DevelopmentProfile(model(), car.context)
    auth = NS(uses_auth0=True, service=NS(_spin="1234"))
    baseline = control_decision(car, p, auth, "access", "lock")
    climate = control_decision(car, p, auth, "climate", "stop")
    row = CommandRecord.begin(
        "climate", "window_heating_start", "cariad.climate.window_heating_start", 1
    )
    row.state = "uncertain"
    p.track_command(row)
    assert control_decision(car, p, auth, "access", "lock") == baseline
    assert control_decision(car, p, auth, "climate", "stop") == climate
    row = CommandRecord.begin("access", "unlock", "cariad.access.unlock", 100)
    row.state = "uncertain"
    p.track_command(row)
    assert control_decision(car, p, auth, "access", "lock") == baseline


def test_http_outcome_is_per_command_and_survives_restart():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    attempt = p.begin_test("charging", "start", "cariad.charging.start", now=10)
    p.observe_http(attempt.sequence, 502)
    assert p.engineering_record(attempt.sequence).http_status == 502
    assert p.engineering_record(attempt.sequence).state == "uncertain"
    normal = CommandRecord.begin("charging", "start", "cariad.charging.start", 200)
    normal.observe_http(204)
    p.track_command(normal)
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert [r.http_status for r in recovered.command_journal] == [502, 204]
    assert (
        CommandRecord.restore(
            {k: v for k, v in normal.snapshot().items() if k != "http_status"}
        ).http_status
        is None
    )


def test_old_uncertain_access_records_do_not_exhaust_journal():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    for i in range(HISTORY_LIMIT):
        record = CommandRecord.begin("access", "unlock", "cariad.access.unlock", i)
        record.state = "uncertain"
        p.track_command(record)
    p.track_command(
        CommandRecord.begin("charging", "start", "cariad.charging.start", 100)
    )
    assert len(p.command_journal) == HISTORY_LIMIT
    restored = restore_profile(model(), p.discovery.context, p.snapshot())
    assert restored.last_command.command_id == p.last_command.command_id
    assert len(restored.command_journal) == HISTORY_LIMIT


def test_full_routine_journal_allows_new_discovery():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    for i in range(HISTORY_LIMIT):
        record = CommandRecord.begin("access", "unlock", "cariad.access.unlock", i)
        record.state = "uncertain"
        p.track_command(record)
    attempt = p.begin_test("charging", "start", "cariad.charging.start", now=100)
    assert p.engineering_record(attempt.sequence) is not None
    assert len(p.command_journal) == HISTORY_LIMIT


def test_wake_budget_survives_restart_and_journal_eviction():
    import pytest
    from custom_components.audiconnect.v3.command_journal import check_wake_budget

    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    for i in range(4):
        record = CommandRecord.begin(
            "remote", "wake", "cariad.remote.wake", 10000 + i * 1800
        )
        record.state = "backend_completed"
        p.track_command(record)
    for i in range(HISTORY_LIMIT + 5):
        record = CommandRecord.begin(
            "climate", "stop", "cariad.climate.stop", 16000 + i
        )
        record.state = "backend_completed"
        p.track_command(record)
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert len([row for row in recovered.command_journal if row.is_wake]) == 4
    with pytest.raises(RuntimeError, match="wake budget"):
        check_wake_budget(recovered, 20000)
    check_wake_budget(recovered, 100000)


def test_known_access_acceptance_has_bounded_cooldown_not_permanent_review():
    import pytest
    from custom_components.audiconnect.v3.command_journal import check_command_sequence

    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    row = CommandRecord.begin("access", "unlock", "cariad.access.unlock", 1000)
    row.observe_http(200)
    p.track_command(row)
    assert not row.requires_review
    with pytest.raises(RuntimeError, match="cooldown"):
        check_command_sequence(p, 1010, capability="access", action="lock")
    check_command_sequence(p, 1031, capability="access", action="lock")
    check_command_sequence(p, 1100, capability="climate", action="stop")
    row.backend_result = "unknown"
    row.state = "uncertain"  # B29 status GET outcome, not mutation uncertainty.
    restored = restore_profile(model(), p.discovery.context, p.snapshot())
    assert restored.last_command.state == "accepted_unconfirmed"
    check_command_sequence(restored, 1100, capability="access", action="lock")
    row.backend_result = "transport_uncertain"
    assert not row.requires_review
    with pytest.raises(RuntimeError, match="uncertain"):
        check_command_sequence(p, 1010, capability="access", action="lock")
    check_command_sequence(p, 1100, capability="access", action="lock")


def test_dispatch_readiness_matches_existing_cooldown_guard():
    from custom_components.audiconnect.v3.command_journal import dispatch_block_reason

    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    row = CommandRecord.begin("access", "lock", "cariad.access.lock", 1000)
    row.observe_http(200)
    p.track_command(row)
    assert "cooldown" in dispatch_block_reason(p, "access", "unlock", now=1010)
    assert dispatch_block_reason(p, "access", "unlock", now=1031) is None


def test_b41_legacy_accepted_access_records_preserve_verified_routes_on_restart():
    from types import SimpleNamespace as NS
    from custom_components.audiconnect.v3.command_journal import check_command_sequence
    from custom_components.audiconnect.v3.control_resolution import control_decision
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi", "Q8", "q8", "DE", auth_family="auth0")
    p = DevelopmentProfile(model(), car.context, cooldown_seconds=0)
    auth = NS(uses_auth0=True, service=NS(_spin="1234"))
    for i, action in enumerate(("unlock", "lock")):
        route = f"cariad.access.{action}"
        attempt = p.begin_test("access", action, route, now=100 + i * 100)
        p.observe_http(attempt.sequence, 200)
        p.confirm(
            attempt.sequence, worked=True, inspected_vehicle=True, now=101 + i * 100
        )
        p.choose_working("access", action, route)
        row = CommandRecord.begin("access", action, route, 150 + i * 100)
        row.state = "accepted_unconfirmed"
        row.backend_result = "accepted_unconfirmed"
        p.track_command(row)
    saved = p.snapshot()
    for row in saved["command_journal"]:
        if row["origin"] == "home_assistant":
            row.pop("http_status")
    restored = restore_profile(model(), car.context, saved, cooldown_seconds=0)
    assert restored.active == p.active
    assert restored.control_results == p.control_results
    for action in ("lock", "unlock"):
        result = control_decision(car, restored, auth, "access", action)
        assert result["status"] == "local_verified"
        assert result["operation"] == f"cariad.access.{action}"
        assert result["dispatch_ready"]
        check_command_sequence(restored, 1000, capability="access", action=action)
    assert restored.last_command.state == "accepted_unconfirmed"
    assert restored.last_command.http_status is None
    assert not restored.last_command.requires_review


def test_physical_review_survives_routine_and_discovery_history_rotation():
    from custom_components.audiconnect.v3.capability_status import build_status_report
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi", "Q8", "q8", "DE", auth_family="auth0")
    p = DevelopmentProfile(model(), car.context, cooldown_seconds=0)
    route = "cariad.charging.start"
    attempt = p.begin_test("charging", "start", route, now=10)
    p.observe_http(attempt.sequence, 200)
    p.confirm(attempt.sequence, worked=True, inspected_vehicle=True, now=20)
    p.choose_working("charging", "start", route)
    for i in range(HISTORY_LIMIT + 5):
        normal = CommandRecord.begin("charging", "start", route, 100 + i * 20)
        normal.observe_http(200)
        p.track_command(normal)
    assert p.engineering_record(attempt.sequence) is None
    for i in range(p.discovery.history_limit + 5):
        other = p.begin_test(
            "charging", "stop", "cariad.charging.stop", now=2000 + i * 20
        )
        p.observe_http(other.sequence, 200)
        p.confirm(
            other.sequence, worked=True, inspected_vehicle=True, now=2001 + i * 20
        )
        p.choose_working("charging", "stop", "cariad.charging.stop")
    assert len(p.discovery.history) == p.discovery.history_limit
    restored = restore_profile(model(), car.context, p.snapshot(), cooldown_seconds=0)
    assert restored.reviewed_control(route) == attempt.public()
    report = build_status_report(car, restored)
    row = next(row for row in report["operations"] if row["operation"] == route)
    assert row["discovery_review"] == attempt.public()
    restored.rebind_context(VehicleContext(auth="auth0", region="BE"))
    assert restored.reviewed_control(route) is None


def test_accepted_control_boundary_survives_rejection_and_journal_rotation():
    from datetime import UTC, datetime
    from custom_components.audiconnect.v3.command_readback import configure_readback
    from custom_components.audiconnect.v3.product_contract import control_projection

    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    accepted = CommandRecord.begin(
        "charging", "start", "cariad.charging.start", 1790000100
    )
    configure_readback(accepted, {})
    accepted.observe_http(200)
    p.track_command(accepted)
    rejected = CommandRecord.begin(
        "charging", "stop", "cariad.charging.stop", 1790000200
    )
    configure_readback(rejected, {})
    rejected.observe_http(403)
    p.track_command(rejected)
    for i in range(HISTORY_LIMIT + 5):
        other = CommandRecord.begin(
            "climate", "start", "cariad.climate.start.stored", 1790000300 + i
        )
        configure_readback(other, {})
        other.observe_http(200)
        p.track_command(other)
    restored = restore_profile(model(), p.discovery.context, p.snapshot())
    assert len(restored.command_journal) == HISTORY_LIMIT
    assert accepted.command_id in {row.command_id for row in restored.command_journal}
    old = {
        "value": "off",
        "captured": datetime.fromtimestamp(1790000000, UTC).isoformat(),
        "status": "verified",
    }
    assert control_projection(
        restored,
        "chargingState",
        old,
        now=datetime.fromtimestamp(1790001000, UTC),
    ) == ("off", "last_known_vehicle")


def test_queue_backend_evidence_survives_restart_without_reactivating_intent():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    record = CommandRecord.begin("access", "lock", "cariad.access.lock", 100)
    record.observe_http(200)
    record.observe_backend("queued", 101)
    p.track_command(record)
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert "requested_climate_variant" not in record.snapshot()
    assert recovered.last_command.backend_result == "pending"
    assert recovered.last_command.state == "accepted_unconfirmed"
    assert recovered.last_command.restored


def test_pending_queue_does_not_turn_accepted_wake_into_uncertain_transport():
    for outcome in ("pending", "queued", "in_progress", "accepted", "not_listed"):
        record = CommandRecord.begin("remote", "wake", "cariad.remote.wake", 100)
        record.observe_http(200)
        record.observe_backend(outcome, 101)
        assert record.state == "accepted_unconfirmed"
        assert record.wake_accepted
        assert not record.unresolved
        assert record.backend_result == outcome
        snapshot = record.snapshot()
        assert snapshot["backend_result"] in ("pending", "accepted_unconfirmed")
        assert CommandRecord.restore(snapshot).wake_accepted


def test_stop_timeout_after_backend_completion_preserves_rejection_without_retry():
    record = CommandRecord.begin("charging", "stop", "cariad.charging.stop", 100)
    record.observe_http(200)
    record.observe_backend("backend_completed", 105)
    record.observe_backend("timeout", 110)
    assert record.state == "rejected"
    assert record.backend_result == "rejected"
    assert not record.stop_retry_timed_out


def test_stop_recovery_evidence_survives_restart_without_retry_authority():
    p = DevelopmentProfile(model(), VehicleContext(auth="auth0", region="DE"))
    original = CommandRecord.begin("charging", "stop", "cariad.charging.stop", 100)
    original.observe_http(200)
    original.observe_backend("timeout", 110)
    original.recovery_result = "fresh_still_charging"
    p.track_command(original)
    linked = CommandRecord.begin(
        "charging",
        "stop",
        "cariad.charging.stop",
        120,
        parent_command_id=original.command_id,
    )
    linked.observe_http(200)
    linked.observe_backend("timeout", 130)
    linked.recovery_result = "fresh_capture_unavailable"
    p.track_command(linked)
    assert original.stop_retry_timed_out
    recovered = restore_profile(model(), p.discovery.context, p.snapshot())
    assert [r.recovery_result for r in recovered.command_journal] == [
        "fresh_still_charging",
        "fresh_capture_unavailable",
    ]
    assert all(r.terminal_timeout_observed for r in recovered.command_journal)
    assert not any(r.stop_retry_timed_out for r in recovered.command_journal)
    assert all(r.state == "rejected" for r in recovered.command_journal)
    assert recovered.command_journal[1].parent_command_id == original.command_id
    old = original.snapshot()
    old.pop("stop_retry_timeout_at")
    old.pop("recovery_result")
    restored_old = CommandRecord.restore(old)
    assert not restored_old.terminal_timeout_observed
    assert restored_old.recovery_result is None
