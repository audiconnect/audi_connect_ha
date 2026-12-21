"""Electric range from charging.batteryStatus reaches Home Assistant (#931).

The existing range sensors read fuelStatus.rangeStatus, which the car only
refreshes now and then, above all while charging: state of charge climbs and
range stays put for an hour. charging.batteryStatus.cruisingRangeElectric_km
arrives with every charging update, next to currentSOC_pct, and is the figure
the myAudi app shows. It has also stayed in kilometres on a US account whose
rangeStatus.totalRange_km has at times carried miles.
"""

from __future__ import annotations

import copy
import datetime

from homeassistant.const import UnitOfLength

from custom_components.audiconnect.audi_connect_account import AudiConnectVehicle
from custom_components.audiconnect.audi_models import VehicleDataResponse
from custom_components.audiconnect.sensor import SENSOR_DESCRIPTIONS, AudiSensor

from tests.fixture_q8_etron import PAYLOAD

CHARGING_UPDATE = datetime.datetime(2026, 12, 17, 13, 45, 0, tzinfo=datetime.UTC)


def states_of(payload):
    return {s["name"]: s for s in VehicleDataResponse(payload).states}


class _Stub:
    vin = "WAUZZZ00000000000"


def vehicle(state: dict):
    v = AudiConnectVehicle(audi_service=object(), vehicle=_Stub())
    v._vehicle.state.update(state)
    return v


class _Coordinator:
    last_update_success = True

    def async_add_listener(self, *a, **k):
        return lambda: None


def sensor(state: dict):
    desc = next(d for d in SENSOR_DESCRIPTIONS if d.key == "electric_range")
    return AudiSensor(_Coordinator(), desc, vehicle(state))


def test_battery_status_range_is_parsed_with_its_own_timestamp():
    s = states_of(copy.deepcopy(PAYLOAD))["electricRange"]
    assert s["value"] == 300
    assert s["measure_time"] == datetime.datetime(
        2026, 8, 18, 21, 9, 17, tzinfo=datetime.UTC
    )


def test_a_charging_update_moves_electric_range_while_range_status_lags():
    """The case in #931: batteryStatus is newer than rangeStatus."""
    p = copy.deepcopy(PAYLOAD)
    p["charging"]["batteryStatus"]["value"].update(
        {
            "carCapturedTimestamp": CHARGING_UPDATE,
            "currentSOC_pct": 75,
            "cruisingRangeElectric_km": 330,
        }
    )
    states = states_of(p)
    assert states["electricRange"]["value"] == 330
    assert states["electricRange"]["measure_time"] == CHARGING_UPDATE
    assert states["hybridRange"]["value"] == 300


def test_a_car_without_battery_status_gets_no_reading():
    p = copy.deepcopy(PAYLOAD)
    del p["charging"]["batteryStatus"]
    assert "electricRange" not in states_of(p)


def test_electric_range_is_unsupported_until_reported():
    assert vehicle({}).electric_range_supported is False
    assert vehicle({}).electric_range is None


def test_the_sensor_reports_kilometres():
    s = sensor({"electricRange": 330})
    assert s.native_value == 330
    assert s.native_unit_of_measurement == UnitOfLength.KILOMETERS
