"""The warning lamps the car shows reach Home Assistant as a sensor.

vehicleHealthWarnings has been queried on every poll and never parsed, so a
lamp such as "Please add washer fluid" was visible in myAudi and nowhere in
Home Assistant. The sensor's state is the number of lamps; the lamps
themselves are attributes, minus the base64 SVG icon each one carries.

The case that matters most is the lamp going out. The API then sends an
empty ``value``. Vehicle states are only ever overwritten, so if that were
treated as "no data" the warning would stay active forever.
"""

from __future__ import annotations

import copy
import datetime

from custom_components.audiconnect.audi_connect_account import AudiConnectVehicle
from custom_components.audiconnect.audi_models import VehicleDataResponse
from custom_components.audiconnect.sensor import (
    SENSOR_DESCRIPTIONS,
    AudiSensor,
)

from tests.fixture_q8_etron import PAYLOAD

CAPTURED = datetime.datetime(2026, 12, 15, 16, 30, 0, tzinfo=datetime.UTC)
WASHER = {
    "text": "Please add washer fluid",
    "category": "LIGHTING",
    "priority": "1",
    "icon": "data:image/svg+xml;base64,PHN2ZyB4bWxucz0i",
}


def with_warnings(value):
    p = copy.deepcopy(PAYLOAD)
    p["vehicleHealthWarnings"] = {"warningLights": {"value": value}}
    return p


def state_of(payload):
    states = {s["name"]: s for s in VehicleDataResponse(payload).states}
    return states.get("warningLights")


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
    desc = next(d for d in SENSOR_DESCRIPTIONS if d.key == "warning_lights")
    return AudiSensor(_Coordinator(), desc, vehicle(state))


# --- parsing --------------------------------------------------------------------


def test_an_active_lamp_is_parsed_without_its_icon():
    s = state_of(
        with_warnings({"carCapturedTimestamp": CAPTURED, "warningLights": [WASHER]})
    )
    assert s["value"] == [
        {"text": "Please add washer fluid", "category": "LIGHTING", "priority": "1"}
    ]
    assert s["measure_time"] == CAPTURED


def test_an_empty_value_means_no_warnings_not_no_data():
    """The fixture's own shape: a car with nothing to report."""
    s = state_of(copy.deepcopy(PAYLOAD))
    assert s["value"] == []
    assert s["measure_time"] is None


def test_an_errored_job_keeps_the_last_known_list():
    p = copy.deepcopy(PAYLOAD)
    p["vehicleHealthWarnings"] = {"warningLights": {"error": {"message": "boom"}}}
    assert state_of(p) is None


def test_a_missing_job_keeps_the_last_known_list():
    p = copy.deepcopy(PAYLOAD)
    del p["vehicleHealthWarnings"]
    assert state_of(p) is None


def test_a_lamp_going_out_clears_the_state():
    """Two polls through the same state dict, as the account does it."""
    v = vehicle({})
    for payload, expected in (
        (with_warnings({"warningLights": [WASHER]}), 1),
        (with_warnings({}), 0),
    ):
        for s in VehicleDataResponse(payload).states:
            v._vehicle.state[s["name"]] = s["value"]
        assert len(v.warning_lights) == expected


# --- the vehicle's view -----------------------------------------------------------


def test_warning_lights_is_unsupported_until_the_car_has_said_something():
    assert vehicle({}).warning_lights_supported is False
    assert vehicle({}).warning_lights is None


def test_an_empty_list_is_supported():
    assert vehicle({"warningLights": []}).warning_lights_supported is True


# --- the entity --------------------------------------------------------------------


def test_the_sensor_counts_the_lamps_and_lists_their_texts():
    lamp = {k: v for k, v in WASHER.items() if k != "icon"}
    s = sensor({"warningLights": [lamp]})
    assert s.native_value == 1
    assert s.extra_state_attributes == {
        "warnings": [lamp],
        "texts": ["Please add washer fluid"],
    }


def test_the_sensor_reads_zero_when_the_car_reports_nothing():
    s = sensor({"warningLights": []})
    assert s.native_value == 0
    assert s.extra_state_attributes == {"warnings": [], "texts": []}


def test_the_sensor_is_unknown_before_any_report():
    assert sensor({}).native_value is None


def test_an_unreadable_lamp_list_keeps_the_last_known_list():
    """A non-list is not "no warnings"; clearing on it would hide a real lamp."""
    assert state_of(with_warnings({"warningLights": {"text": "odd"}})) is None


# --- the outage guards ---------------------------------------------------------


def test_an_empty_warning_list_does_not_turn_an_outage_into_data():
    """{} is this job's normal value, so it can come back while every other job
    errors. It must not make the update look successful and clear the list."""
    outage = {
        "access": {"accessStatus": {"error": {"message": "Bad Gateway"}}},
        "measurements": {"odometerStatus": {"error": {"message": "Bad Gateway"}}},
        "vehicleHealthWarnings": {"warningLights": {"value": {}}},
    }
    response = VehicleDataResponse(outage)
    assert response.all_jobs_errored is True
    assert response.has_readings is False


def test_warning_lights_alongside_real_data_still_count_as_readings():
    response = VehicleDataResponse(copy.deepcopy(PAYLOAD))
    assert response.has_readings is True
    assert response.all_jobs_errored is False
