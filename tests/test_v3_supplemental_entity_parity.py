"""Independent historical diagnostics, local service and stale-state controls."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import asyncio

from custom_components.audiconnect.v3.entities import (
    V3StatusSensor,
    V3ApiQuotaSensor,
    V3LocalServiceSensor,
    V3LockEntity,
    V3ClimateQuickSwitch,
)
from custom_components.audiconnect.v3.vehicle import V3Vehicle
from custom_components.audiconnect.v3.attribute_runtime import _accept_observation
from custom_components.audiconnect.v3.derived_values import observe_derived

VIN = "WAUZZZ4M0MD123456"


def context():
    car = V3Vehicle(VIN, "Audi", "Audi Q8", "q8", "DE")
    now = datetime.now(UTC)
    engine = NS(
        last_cloud_poll_success=now,
        last_cloud_poll_attempt=now,
        auth=NS(service=NS(_spin="test-pin")),
        entry=NS(
            options={
                "local_dealers": {
                    VIN.lower(): {
                        "dealer_name": "Dealer",
                        "next_service_date": "2027-01-01",
                    }
                }
            }
        ),
        transport=NS(remaining_calls=44, remaining_calls_observed_at=now),
        control_enabled=lambda *a, params=None: (
            params is None
            or params
            in (
                {"climatisationWithoutExternalPower": False},
                {"climatisationWithoutExternalPower": True},
            )
        ),
        send_control=AsyncMock(),
    )
    coord = NS(
        engine=engine, last_update_success=True, async_add_listener=lambda cb: None
    )
    return car, coord, now


def test_historical_freshness_age_and_quota_are_distinct():
    car, co, now = context()
    car.readings["stateOfCharge"] = {
        "value": 80,
        "captured": (now - timedelta(hours=4)).isoformat(),
        "status": "readable_but_stale",
    }
    car.readings["invalid"] = {
        "value": 1,
        "captured": (now + timedelta(hours=4)).isoformat(),
        "status": "invalid_value",
    }
    fresh = V3StatusSensor(co, car, "freshness")
    age = V3StatusSensor(co, car, "age")
    quota = V3ApiQuotaSensor(co, car, "entry")
    assert fresh.unique_id == VIN.lower() + "_sensor_vehicle_data_freshness"
    assert fresh.native_value == "stale"
    assert age.native_value >= 240
    assert (
        quota.unique_id == "entry_api_requests_remaining" and quota.native_value == 44
    )
    assert fresh.extra_state_attributes["last_cloud_poll_succeeded"] is True
    car.readings["chargingState"] = {
        "value": "off",
        "captured": now.isoformat(),
        "status": "verified",
        "job": "charging",
    }
    assert age.native_value == 0
    assert fresh.native_value == "partial"
    coverage = fresh.extra_state_attributes["job_capture_coverage"]
    assert coverage["unclassified"]["oldest_minutes"] >= 240


def test_service_overview_and_dealer_are_vehicle_local_data():
    car, co, now = context()
    dealer = V3LocalServiceSensor(co, car, "local_dealer")
    service = V3LocalServiceSensor(co, car, "service_overview")
    assert dealer.native_value == "Dealer"
    assert service.native_value == "appointment_recorded"
    car.readings["MAINTENANCE_INTERVAL_TIME_TO_INSPECTION"] = {
        "value": 12,
        "captured": now.isoformat(),
        "status": "verified",
    }
    assert service.native_value == "due_soon"
    assert service.extra_state_attributes["inspection_due_days"] == 12


def test_parked_state_unknown_does_not_hide_authorized_control():
    car, co, now = context()
    stamp = (now - timedelta(hours=4)).isoformat()
    car.readings["doorLockStatus"] = {
        "value": "locked",
        "captured": stamp,
        "status": "readable_but_stale",
    }
    car.set_climate("off", stamp, route="test", observed_at=now, http_status=200)
    lock = V3LockEntity(co, car)
    quick = V3ClimateQuickSwitch(co, car)
    assert lock.available and lock.is_locked is True
    assert quick.available and quick.is_on is False
    lock.async_write_ha_state = lambda: None
    quick.async_write_ha_state = lambda: None
    asyncio.run(lock.async_lock())
    asyncio.run(quick.async_turn_on())
    assert co.engine.send_control.await_count == 2


def test_aliases_and_completion_keep_source_capture():
    car, co, now = context()
    stamp = now.isoformat()
    for key, value in (
        ("chargeType", "ac"),
        ("plugledColor", "green"),
        ("engineTypeFirstEngine", "gasoline"),
        ("chargingCurrentLimitA", 16),
        ("remainingChargingTime", 45),
    ):
        car.readings[key] = {
            "value": value,
            "captured": stamp,
            "job": "charging",
            "path": "test",
        }
    observe_derived(car, NS(), {}, now, _accept_observation)
    assert car.readings["charging_type"]["value"] == "ac"
    assert car.readings["max_charge_current"]["value"] == 16
    assert (
        car.readings["charging_complete_time"]["value"]
        == (now + timedelta(minutes=45)).isoformat()
    )
    assert car.readings["charging_complete_time"]["captured"] == stamp


def test_newest_vehicle_capture_keeps_older_climate_age_visible():
    car, co, now = context()
    car.readings.update(
        stateOfCharge={"value": 77, "job": "charging", "captured": now.isoformat()},
        climatisationState={
            "value": "off",
            "job": "climatisation",
            "captured": (now - timedelta(hours=3)).isoformat(),
        },
    )
    age = V3StatusSensor(co, car, "age")
    assert age.native_value == 0
    assert age.unique_id == VIN.lower() + "_sensor_vehicle_data_age"
    assert age.extra_state_attributes["vehicle_age_minutes"] == 0
    assert age.extra_state_attributes["oldest_observed_age_minutes"] >= 180
    sensor = V3StatusSensor(co, car, "freshness")
    assert sensor.native_value == "partial"
    assert (
        sensor.extra_state_attributes["job_capture_coverage"]["climatisation"][
            "oldest_minutes"
        ]
        >= 180
    )


def test_age_sensor_explains_source_and_partial_freshness():
    car, co, now = context()
    car.readings["stateOfCharge"] = {
        "value": 80,
        "captured": (now - timedelta(hours=4)).isoformat(),
        "job": "charging",
    }
    car.readings["climatisationState"] = {
        "value": "off",
        "captured": now.isoformat(),
        "observed": now.isoformat(),
        "job": "climatisation",
    }
    age = V3StatusSensor(co, car, "age")
    attrs = age.extra_state_attributes
    assert age.native_value == attrs["vehicle_age_minutes"] == 0
    assert attrs["source_attribute"] == "climatisationState"
    assert attrs["source_job"] == "climatisation"
    assert attrs["vehicle_last_update"] == now.isoformat()
    assert attrs["source_observed_at"] == now.isoformat()
    assert attrs["oldest_observed_age_minutes"] >= 240
    assert attrs["job_capture_coverage"]["charging"]["oldest_minutes"] >= 240
    assert attrs["cloud_last_successful_poll"] == now.isoformat()
    car.readings.clear()
    assert age.native_value is None
    assert age.extra_state_attributes["source_attribute"] is None


def test_native_controls_share_reported_capture_attributes():
    from custom_components.audiconnect.v3.entities import (
        V3ChargeModeSelect,
        V3ChargeTargetNumber,
        V3ClimateSettingSwitch,
        V3PreheaterSwitch,
    )

    car, co, now = context()
    captured = (now - timedelta(hours=2)).isoformat()
    row = {
        "value": True,
        "captured": captured,
        "observed": now.isoformat(),
        "status": "readable_but_stale",
    }
    car.readings.update(
        climatisationState={**row, "value": "off"},
        doorLockStatus={**row, "value": "locked"},
        preferredChargeMode={**row, "value": "manual"},
        targetstateOfCharge={**row, "value": 80},
        preheater_active=row,
        climatisationWithoutExternalPower=row,
    )
    entities = (
        V3ClimateQuickSwitch(co, car),
        V3LockEntity(co, car),
        V3ChargeModeSelect(co, car),
        V3ChargeTargetNumber(co, car),
        V3PreheaterSwitch(co, car),
        V3ClimateSettingSwitch(
            co,
            car,
            (
                "climatisation_without_external_power",
                "climatisationWithoutExternalPower",
                "climatisationWithoutExternalPower",
            ),
        ),
    )
    for entity in entities:
        attrs = entity.extra_state_attributes
        assert attrs["vehicle_captured"] == captured
        assert attrs["cloud_observed"] == now.isoformat()
        assert attrs["age_minutes"] >= 120
        assert attrs["vehicle_freshness"] in ("stale", "stale_last_known")
        assert attrs["verification"] == "readable_but_stale"
        assert {
            "state_source",
            "last_reported_state",
            "command_status",
            "command_action",
            "command_backend_result",
            "command_http_status",
            "control_actions",
        } <= attrs.keys()
        assert attrs["command_status"] is None
        assert attrs["control_actions"]


def test_derived_alias_and_eta_keep_original_observation_and_invalidity():
    car, co, now = context()
    source = {
        "value": 45,
        "captured": now.isoformat(),
        "observed": now.isoformat(),
        "status": "verified",
        "job": "charging",
        "family": "cariad",
    }
    car.readings["remainingChargingTime"] = source
    car.readings["chargeType"] = {**source, "value": "ac"}
    observe_derived(car, NS(), {}, now + timedelta(minutes=30), _accept_observation)
    assert car.readings["charging_complete_time"]["observed"] == now.isoformat()
    assert car.readings["charging_type"]["observed"] == now.isoformat()
    car.readings["chargeType"] = {
        **source,
        "value": None,
        "status": "invalid_value",
        "reason": "vendor_sentinel",
    }
    observe_derived(car, NS(), {}, now + timedelta(minutes=31), _accept_observation)
    assert car.readings["charging_type"]["status"] == "invalid_value"
    assert car.readings["charging_type"]["value"] is None


def test_lock_remains_visible_while_command_is_accepted():
    from custom_components.audiconnect.v3.command_journal import CommandRecord
    from custom_components.audiconnect.v3.command_readback import configure_readback

    car, co, now = context()
    car.readings["doorLockStatus"] = {
        "value": "unlocked",
        "captured": (now - timedelta(minutes=2)).isoformat(),
        "status": "verified",
    }
    row = CommandRecord.begin("access", "lock", "route", now.timestamp() - 1)
    configure_readback(row, {})
    row.observe_http(200)
    co.engine.profiles = {VIN.lower(): NS(command_journal=[row])}
    co.engine.control_enabled = lambda *args: False
    entity = V3LockEntity(co, car)
    assert entity.available
    assert not entity.is_locking
    assert entity.is_locked is True
    assert entity.extra_state_attributes["command_status"] == "accepted_unconfirmed"
    assert entity.extra_state_attributes["command_requested_state"] == "locked"
    assert entity.extra_state_attributes["state_is_optimistic"] is True
    assert entity.extra_state_attributes["last_reported_state"] == "unlocked"
    assert entity.extra_state_attributes["lock_enabled"] is False


def test_control_metadata_scopes_commands_to_relevant_field_and_action():
    from custom_components.audiconnect.v3.command_journal import CommandRecord
    from custom_components.audiconnect.v3.command_readback import configure_readback
    from custom_components.audiconnect.v3.entities import (
        V3ClimateEntity,
        V3ChargeTargetNumber,
        V3OperationalSwitch,
    )

    car, co, now = context()
    car.readings["climatisationState"] = {"value": "off"}
    car.readings["chargingState"] = {"value": "off"}
    climate = CommandRecord.begin("climate", "start", "route", now.timestamp() - 2)
    configure_readback(climate, {})
    climate.observe_http(200)
    charging = CommandRecord.begin("charging", "start", "route", now.timestamp() - 1)
    configure_readback(charging, {})
    charging.observe_http(403)
    co.engine.profiles = {VIN.lower(): NS(command_journal=[climate, charging])}
    for entity in (V3ClimateEntity(co, car), V3ClimateQuickSwitch(co, car)):
        attrs = entity.extra_state_attributes
        assert attrs["command_status"] == "accepted_unconfirmed"
        assert attrs["command_action"] == "start"
        assert attrs["command_http_status"] == 200
    attrs = V3OperationalSwitch(co, car, "charging").extra_state_attributes
    assert attrs["command_status"] == "rejected"
    assert attrs["command_http_status"] == 403
    assert (
        V3ChargeTargetNumber(co, car).extra_state_attributes["command_status"] is None
    )


def test_position_entity_explicitly_overrides_ha_tracker_diagnostic_default():
    from custom_components.audiconnect.v3.entities import V3ParkedTracker

    car, co, _ = context()
    tracker = V3ParkedTracker(co, car)
    assert tracker.entity_category is None


def test_operational_entities_keep_metadata_findings_in_engineering():
    from custom_components.audiconnect.v3.entities import (
        V3HealthSensor,
        V3IntegrationProblem,
    )
    from custom_components.audiconnect.v3.integration_health import IntegrationHealth

    car, co, _ = context()
    car.model = ""
    co.engine.health = IntegrationHealth()
    co.engine.last_cloud_poll_succeeded = True
    co.engine.health.observe_inventory(co.engine, car)
    co.engine.status = NS(
        data_act_poll_status=lambda vehicle: {
            "connection_state": "connected",
            "result": "dataset_received",
            "last_attempt": None,
            "last_success": None,
            "retry_at": None,
            "next_poll_at": None,
            "rate_limit_streak": 0,
        }
    )
    health = V3HealthSensor(co, car, "integration_status")
    assert health.native_value == "operational"
    assert not V3IntegrationProblem(co, car).is_on
    assert V3HealthSensor(co, car, "last_error").native_value == "none"
    assert "active_findings" not in health.extra_state_attributes
    data_act = V3HealthSensor(co, car, "data_act_status")
    assert data_act.native_value == "connected"
    assert data_act.extra_state_attributes["result"] == "dataset_received"
    assert data_act.extra_state_attributes["next_poll_at"] is None
    assert data_act.extra_state_attributes["rate_limit_streak"] == 0
    assert co.engine.health.snapshot(co.engine, car)["active_finding_count"] == 1


def test_generic_audi_tyre_warning_is_positive_evidence_not_health_claim():
    from custom_components.audiconnect.v3.structured_details import observe_structured

    car, co, now = context()
    service = V3LocalServiceSensor(co, car, "service_overview")
    for index, (warning, expected) in enumerate(
        (
            ({"type": "stoWarning", "text": "Loss of pressure: check all tyres"}, True),
            ({"type": "stoWarning", "text": "Reifendruck prüfen"}, True),
            ({"type": "tyrePressure"}, True),
            ({"type": "stoWarning", "text": "Check entire Fahrstreifen"}, None),
            ({"type": "stoWarning", "text": "Unknown warning"}, None),
            (None, None),
        )
    ):
        stamp = now + timedelta(seconds=index)
        observe_structured(
            car,
            {
                "vehicleHealthWarnings": {
                    "warningLights": {
                        "value": {
                            "carCapturedTimestamp": stamp.isoformat(),
                            "warningLights": [warning] if warning is not None else [],
                        }
                    }
                }
            },
            stamp,
            _accept_observation,
        )
        evidence = service.extra_state_attributes["health_warning_evidence"]
        assert evidence["data"]["tyre_warning_reported"] is expected
        assert evidence["vehicle_captured"] == stamp.isoformat()


def test_warning_lights_reuses_health_evidence_and_does_not_invent_zero():
    from custom_components.audiconnect.v3.entities import V3WarningLightsSensor
    from custom_components.audiconnect.v3.structured_details import observe_structured

    car, co, now = context()
    sensor = V3WarningLightsSensor(co, car)
    assert sensor.unique_id == VIN.lower() + "_sensor_warning_lights"
    assert sensor.native_value is None

    def observe(value, seconds):
        stamp = now + timedelta(seconds=seconds)
        observe_structured(
            car,
            {
                "vehicleHealthWarnings": {
                    "warningLights": {
                        "value": {**value, "carCapturedTimestamp": stamp.isoformat()}
                    }
                }
            },
            stamp,
            _accept_observation,
        )

    observe({"warningLights": [{"text": "Test warning", "icon": "encoded-icon"}]}, 0)
    assert sensor.native_value == 1
    assert sensor.extra_state_attributes["texts"] == ["Test warning"]
    assert sensor.extra_state_attributes["warnings"] == [{"text": "Test warning"}]
    observe_structured(car, {}, now + timedelta(seconds=1), _accept_observation)
    assert sensor.native_value == 1
    observe({"warningLights": []}, 2)
    assert sensor.native_value == 0
    assert sensor.extra_state_attributes["warnings"] == []
    observe({}, 3)
    assert sensor.native_value is None
    assert not sensor.available
