"""CARIAD-only fields from the standalone Audi connector become HA values."""

from __future__ import annotations

from types import SimpleNamespace as NS

from custom_components.audiconnect.audi_connect_account import AudiConnectVehicle
from custom_components.audiconnect.audi_models import VehicleDataResponse
from custom_components.audiconnect.sensor import SENSOR_DESCRIPTIONS


def parsed(data):
    return {x["name"]: x["value"] for x in VehicleDataResponse(data).states}


def test_modern_charging_settings_and_readiness():
    data = {
        "charging": {
            "chargingSettings": {
                "value": {
                    "carCapturedTimestamp": "2026-11-10T15:00:00Z",
                    "maxChargeCurrentAC_A": 12,
                    "maxChargeCurrentAC": "reduced",
                    "autoUnlockPlugWhenChargedAC": "on",
                }
            }
        },
        "readiness": {
            "readinessStatus": {
                "value": {"connectionState": {"isOnline": True, "isActive": False}}
            }
        },
    }
    s = parsed(data)
    assert s["chargingCurrentLimitA"] == 12
    assert s["chargingCurrentLimitMode"] == "reduced"
    assert s["chargingPlugAutoUnlock"] == "on"
    assert s["vehicleReportedOnline"] is True
    assert s["vehicleReportedActive"] is False
    car = AudiConnectVehicle(None, NS(vin="FAKEVIN", state=s, fields={}))
    # The wrapper initializes fresh state at construction, matching live setup.
    car._vehicle.state.update(s)
    assert car.charging_current_limit_a == 12
    assert car.charging_current_limit_mode == "reduced"
    assert car.charging_plug_auto_unlock == "enabled"
    assert car.vehicle_reported_online == "online"
    assert car.vehicle_reported_active == "inactive"
    keys = {d.key for d in SENSOR_DESCRIPTIONS}
    assert {
        "charging_current_limit_a",
        "charging_current_limit_mode",
        "charging_plug_auto_unlock",
        "vehicle_reported_online",
        "vehicle_reported_active",
    } <= keys


def test_unknown_values_are_not_assumed_false():
    s = parsed(
        {
            "readiness": {
                "readinessStatus": {
                    "value": {
                        "connectionState": {"isOnline": None, "isActive": "unknown"}
                    }
                }
            }
        }
    )
    assert "vehicleReportedOnline" not in s
    assert "vehicleReportedActive" not in s
    car = AudiConnectVehicle(None, NS(vin="FAKEVIN", state={}, fields={}))
    assert car.vehicle_reported_online is None
    assert car.charging_plug_auto_unlock is None
    assert car.charging_current_limit_a is None


def test_newer_explicit_battery_range_updates_bev_without_converting_units():
    from copy import deepcopy
    from datetime import timedelta

    from tests.fixture_q8_etron import PAYLOAD

    payload = deepcopy(PAYLOAD)
    battery = payload["charging"]["batteryStatus"]["value"]
    battery["carCapturedTimestamp"] += timedelta(minutes=5)
    battery["cruisingRangeElectric_km"] = 330
    parsed = VehicleDataResponse(payload)
    states = {row["name"]: row for row in parsed.states}
    fields = {field.name: field for field in parsed.data_fields}
    assert fields["TOTAL_RANGE"].value == 330
    assert fields["TOTAL_RANGE"].measure_time == battery["carCapturedTimestamp"]
    assert states["primaryEngineRange"]["value"] == 330
    assert (
        states["primaryEngineRange"]["measure_time"] == battery["carCapturedTimestamp"]
    )
    assert states["hybridRange"]["value"] == 330

    # A PHEV's battery range is not its combined range.
    payload["fuelStatus"]["rangeStatus"]["value"]["carType"] = "hybrid"
    parsed = VehicleDataResponse(payload)
    states = {row["name"]: row for row in parsed.states}
    fields = {field.name: field for field in parsed.data_fields}
    assert fields["TOTAL_RANGE"].value == 300
    assert states["hybridRange"]["value"] == 300
    assert states["primaryEngineRange"]["value"] == 330


def test_older_battery_range_never_replaces_newer_range_status():
    from copy import deepcopy
    from datetime import timedelta

    from tests.fixture_q8_etron import PAYLOAD

    payload = deepcopy(PAYLOAD)
    battery = payload["charging"]["batteryStatus"]["value"]
    battery["carCapturedTimestamp"] -= timedelta(minutes=5)
    battery["cruisingRangeElectric_km"] = 250
    report = VehicleDataResponse(payload)
    assert next(f.value for f in report.data_fields if f.name == "TOTAL_RANGE") == 300
    assert (
        next(s["value"] for s in report.states if s["name"] == "primaryEngineRange")
        == 300
    )
