"""Source-format tests, not proof of a live authorized Q8 session."""

from datetime import UTC, datetime, timedelta
import io
import json
import zipfile

import pytest

from custom_components.audiconnect.v3.attribute_runtime import (
    data_act_observations,
    observe_data_act,
    record_observation,
)
from custom_components.audiconnect.v3.data_act import (
    DataActUnavailable,
    decode_dataset,
)
from custom_components.audiconnect.v3.development_profiles import DevelopmentProfile
from custom_components.audiconnect.v3.freshness import reading_freshness_attributes
from custom_components.audiconnect.v3.registry import CapabilityRegistry
from custom_components.audiconnect.v3.runtime import catalog_path
from custom_components.audiconnect.v3.vehicle import V3Vehicle

VIN = "WAUZZZ4M0MD123456"
SOC = "506cb83e-f99f-3af3-bbeb-0429b69a78d9"


def sample(value, timestamp=None, key=SOC):
    return {
        "key": key,
        "dataFieldName": "battery_state_report.soc",
        "value": value,
        "timestampUtc": timestamp,
    }


def archive(payload, name="vehicle.json"):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as output:
        output.writestr(name, json.dumps(payload))
    return raw.getvalue()


def test_exact_soc_field_and_no_inherited_capture_time():
    now = datetime.now(UTC)
    payload = {
        "vin": VIN,
        "Data": [
            sample("52"),
            sample("99", now.isoformat(), "7bddd5e7-43a4-3878-bd63-9502782f77a5"),
            {"dataFieldName": "car_captured_time", "value": now.isoformat()},
        ],
    }
    decoded = decode_dataset(archive(payload), VIN)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    assert data_act_observations(decoded, now, registry).get("stateOfCharge") == {
        "value": 52,
        "captured": None,
        "path": SOC,
    }
    payload["Data"].append(sample("40"))
    assert not data_act_observations(payload, now, registry)


@pytest.mark.parametrize("name", ["../vehicle.json", "/vehicle.json", "vehicle.txt"])
def test_archive_rejects_unexpected_paths(name):
    with pytest.raises(DataActUnavailable):
        decode_dataset(archive({"vin": VIN, "Data": []}, name), VIN)


def test_archive_rejects_wrong_vehicle():
    with pytest.raises(DataActUnavailable):
        decode_dataset(archive({"vin": "WAUZZZ4M0MD123457", "Data": []}), VIN)


def test_data_act_fallback_reuses_same_vehicle_reading_and_freshness():
    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    old = now - timedelta(days=2)
    payload = {"vin": VIN, "Data": [sample("52", old.isoformat())]}
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    row = car.readings["stateOfCharge"]
    assert row["family"] == "eu_data_act" and row["value"] == 52
    attributes = reading_freshness_attributes(row, allow_last_known=True, now=now)
    assert attributes["vehicle_freshness"] == "stale_last_known"
    assert attributes["age_minutes"] == 2880
    assert attributes["delivered_at"] == now.isoformat()
    assert not profile.attribute_evidence and not profile.attribute_routes
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.entities import V3ReadOnlySensor
    from custom_components.audiconnect.v3.historical_catalog import ATTRIBUTES

    entity = V3ReadOnlySensor(SimpleNamespace(), car, ATTRIBUTES["stateOfCharge"])
    unique_id = entity.unique_id
    assert entity.native_value == 52
    assert entity.available
    assert record_observation(
        car,
        profile,
        "stateOfCharge",
        80,
        now.isoformat(),
        now,
        "native",
        "charging",
        "cariad",
        fresh=True,
        operation="cariad.climate.status.batch",
        persist_evidence=False,
    )
    assert not observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings["stateOfCharge"]["family"] == "cariad"
    assert car.readings["stateOfCharge"]["value"] == 80
    assert entity.unique_id == unique_id
    assert entity.native_value == 80


@pytest.mark.asyncio
async def test_portal_reader_is_bounded_and_never_refetches_old_delivery():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    now = datetime.now(UTC)
    latest = {"name": "new.zip", "createdOn": now.isoformat()}
    older = {
        "name": "old.zip",
        "createdOn": (now - timedelta(days=1)).isoformat(),
    }
    empty = {"name": "new_no_content_found.zip", "createdOn": now.isoformat()}
    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            {"Identifier": "existing"},
            [older, latest, empty],
            {"Identifier": "existing"},
            [older],
            {"Identifier": "existing"},
            [latest],
        ]
    )
    client._get = AsyncMock(return_value=archive({"vin": VIN, "Data": [sample("52")]}))
    result = await client.latest(VIN)
    assert result[1] == now.isoformat()
    assert not client._last_file
    client.acknowledge(VIN, result[2])
    assert client._get.await_count == 1
    assert client._get.call_args.kwargs["headers"]["filename"] == "new.zip"
    assert await client.latest(VIN) is None
    assert await client.latest(VIN) is None
    assert client._get.await_count == 1
    assert client._json.await_count == 6


@pytest.mark.asyncio
async def test_portal_empty_notices_preserve_acknowledged_delivery_provenance():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    now = datetime.now(UTC)
    created = now - timedelta(days=2)
    real = {"name": "real.zip", "createdOn": created.isoformat()}
    empty = {"name": "new_no_content_found.zip", "createdOn": now.isoformat()}
    old = {
        "name": "old_no_content_found.zip",
        "createdOn": (created - timedelta(days=1)).isoformat(),
    }
    equal = {"name": "equal_no_content_found.zip", "createdOn": created.isoformat()}
    future = {
        "name": "future_no_content_found.zip",
        "createdOn": (now + timedelta(days=1)).isoformat(),
    }
    invalid = {"name": "../invalid_no_content_found.zip", "createdOn": now.isoformat()}
    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            {"Identifier": "existing"},
            [real, empty, empty, old, equal, future, invalid],
            {"Identifier": "existing"},
            [empty, old],
            None,
        ]
    )
    client._get = AsyncMock(return_value=archive({"vin": VIN, "Data": [sample("52")]}))
    result = await client.latest(VIN)
    assert client.delivery_diagnostics == {}
    client.acknowledge(VIN, result[2])
    expected = {
        "portal_file_created": created.isoformat(),
        "newer_empty_portal_files": 1,
    }
    assert client.delivery_diagnostics[VIN] == expected
    assert await client.latest(VIN) is None
    assert client.delivery_diagnostics[VIN] == expected
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    other = V3Vehicle("WAUZZZ4M0MD123457", "Audi", "Q5", "q5", "DE")
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car, other.vin.lower(): other},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    report = status.data_act_poll_status(car)
    assert {key: report[key] for key in expected} == expected
    report = status.data_act_poll_status(other)
    assert report["portal_file_created"] is None
    assert report["newer_empty_portal_files"] is None
    client.authorization_required = True
    assert status.data_act_poll_status(car)["portal_file_created"] is None
    client.authorization_required = False
    client._get.assert_awaited_once()
    assert await client.latest(VIN) is None
    assert client.delivery_diagnostics == {}
    assert client.delivery_states[VIN] == "subscription_unavailable"


@pytest.mark.asyncio
async def test_empty_or_unauthorized_subscription_does_not_download():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client._json = AsyncMock(side_effect=[{"Identifier": "existing"}, []])
    client._get = AsyncMock()
    assert await client.latest(VIN) is None
    client._get.assert_not_awaited()
    client = DataActClient(None)
    client._json = AsyncMock(return_value={})
    client._get = AsyncMock()
    assert await client.latest(VIN) is None
    client._get.assert_not_awaited()


@pytest.mark.asyncio
async def test_data_act_rate_limit_is_independent_of_native_quota():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.quota import NativeQuota

    native = NativeQuota()
    native.observe(
        200,
        {"Vcf-Remaining-Calls": "50"},
        datetime.now(UTC),
        family="cariad",
        read_only=False,
    )
    session = MagicMock()
    response = SimpleNamespace(status=429, headers={"Retry-After": "7200"})
    session.get.return_value.__aenter__.return_value = response
    client = DataActClient(session)
    with pytest.raises(DataActUnavailable):
        await client._get("/test", limit=100)
    assert client.quota.retry_at > datetime.now(UTC) + timedelta(minutes=119)
    with pytest.raises(DataActUnavailable):
        await client._get("/test", limit=100)
    assert session.get.call_count == 1
    assert native.remaining == 50 and native.retry_for("cariad") is None


@pytest.mark.asyncio
async def test_optional_family_uses_existing_status_cadence_and_auth():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.quota import RateLimit
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    auth = SimpleNamespace(data_act_client=None)
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=auth,
        transport=lambda: None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    now = datetime.now(UTC)
    await status._poll_data_act(now)
    assert status.data_act_poll_status()["result"] == "not_configured"
    client = SimpleNamespace(
        authorization_required=False,
        quota=RateLimit(),
        latest=AsyncMock(return_value=None),
    )
    auth.data_act_client = client
    await status._poll_data_act(now)
    await status._poll_data_act(now + timedelta(minutes=15))
    assert client.latest.await_count == 1
    await status._poll_data_act(now + timedelta(minutes=30))
    assert client.latest.await_count == 2
    client.quota.retry_at = now + timedelta(hours=3)
    await status._poll_data_act(now + timedelta(hours=1))
    assert status.data_act_poll_status()["result"] == "rate_limited"
    assert client.latest.await_count == 2
    client.authorization_required = True
    await status._poll_data_act(now + timedelta(hours=4))
    assert status.data_act_poll_status()["result"] == "authorization_required"
    assert client.latest.await_count == 2


@pytest.mark.asyncio
async def test_independent_family_reads_overlap_and_publish_through_shared_writer():
    from custom_components.audiconnect.v3.data_act import DataActClient

    import asyncio
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    published_cloud_results = []
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=DataActClient(None)),
        transport=lambda: SimpleNamespace(remaining_calls=50),
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=lambda: True,
        operation_request=None,
        api_record=None,
        notify=lambda **kwargs: published_cloud_results.append(
            status.last_cloud_poll_succeeded
        ),
    )
    status.last_cloud_poll_succeeded = True
    native_started = asyncio.Event()
    optional_started = asyncio.Event()
    now = datetime.now(UTC)

    async def native():
        native_started.set()
        await optional_started.wait()
        # Force Data Act to publish during the still-in-flight native poll.
        await status._data_act_task
        record_observation(
            car,
            profile,
            "stateOfCharge",
            80,
            now.isoformat(),
            now,
            "native",
            "charging",
            "cariad",
            fresh=True,
            operation="cariad.climate.status.batch",
            persist_evidence=False,
        )
        status.last_cloud_poll_succeeded = True

    async def optional():
        optional_started.set()
        await native_started.wait()
        payload = {"vin": VIN, "Data": [sample("52", now.isoformat())]}
        return [(car, profile, payload, now, now.isoformat(), (now, "test.zip", True))]

    status._poll_native_status = native
    status._poll_data_act = optional
    await asyncio.wait_for(status.poll(), timeout=2)
    await asyncio.wait_for(status._data_act_task, timeout=2)
    assert car.readings["stateOfCharge"]["family"] == "cariad"
    assert car.readings["stateOfCharge"]["value"] == 80
    assert status.last_cloud_poll_succeeded
    assert published_cloud_results == [True]


def test_sparse_q8_shape_maps_known_information_only():
    """Synthetic values and VIN; field IDs are from the public dictionary."""
    now = datetime.now(UTC)
    stamp = (now - timedelta(hours=35)).isoformat()
    registry = CapabilityRegistry.from_json_file(catalog_path())
    fields = [
        ("ae0294b4-1286-3e98-a818-1485b8d88430", "state_of_charge", "64"),
        ("41c0805c-43e5-313e-9dfb-356cb8d20f7c", "mileage", "12345"),
        ("1503760b-5570-3001-8ffc-1bb6f464948e", "fuel_level_current_level", "80"),
        ("153e8c40-4c6c-3c17-a11b-0ecc35d55b81", "cruising_range_combined", "620"),
        (
            "55e0d40b-38ed-3cb5-9dcd-6193df6fc493",
            "cruising_range_primary_engine",
            "590",
        ),
        (
            "3dedefab-8ded-3f5a-907f-d5e9970720bf",
            "cruising_range_secondary_engine",
            "30",
        ),
        ("a3368611-8c63-3b7d-9d19-148a464c7a7b", "oil_level_actual_level", "95"),
        ("cf28f7d9-6201-30b8-82e5-a461968d30dc", "remaining_charging_time", "65535"),
        (
            "1c62bf0a-8088-332c-9399-3b8cb0573099",
            "remaining_climatisation_time",
            "-256",
        ),
        ("60bc0937-f5a7-3809-9535-9a7942e5dd94", "lock_state", "unlocked"),
    ]
    payload = {
        "vin": VIN,
        "Data": [
            {"key": key, "dataFieldName": field, "value": value, "timestampUtc": stamp}
            for key, field, value in fields
        ],
    }
    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(registry, car.context)
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    assert {
        key: row["value"]
        for key, row in car.readings.items()
        if row["value"] is not None
    } == {
        "stateOfCharge": 64,
        "UTC_TIME_AND_KILOMETER_STATUS": 12345,
        "TANK_LEVEL_IN_PERCENTAGE": 80,
        "TOTAL_RANGE": 620,
        "primaryEngineRange": 590,
        "secondaryEngineRange": 30,
        "OIL_LEVEL_DIPSTICKS_PERCENTAGE": 95,
        "plugLockState": "unlocked",
    }
    assert all(row["captured"] == stamp for row in car.readings.values())
    for ident in ("remainingChargingTime", "remainingClimatisationTime"):
        assert car.readings[ident]["status"] == "invalid_value"
        assert car.readings[ident]["value"] is None
    assert not profile.attribute_evidence and not profile.attribute_routes
    payload["Data"][1]["value"] = "65535"
    assert (
        data_act_observations(payload, now, registry)["UTC_TIME_AND_KILOMETER_STATUS"][
            "value"
        ]
        == 65535
    )
    for invalid in ("4294967295", "2147483647", "-1", "123.5"):
        payload["Data"][1]["value"] = invalid
        assert (
            data_act_observations(payload, now, registry)[
                "UTC_TIME_AND_KILOMETER_STATUS"
            ]["value"]
            is None
        )


@pytest.mark.asyncio
async def test_slow_optional_family_does_not_delay_native_publish():
    from custom_components.audiconnect.v3.data_act import DataActClient

    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    started, finish = asyncio.Event(), asyncio.Event()
    notify = Mock()
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=DataActClient(None)),
        transport=lambda: SimpleNamespace(remaining_calls=50),
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=lambda: True,
        operation_request=None,
        api_record=None,
        notify=notify,
    )

    async def optional():
        started.set()
        await finish.wait()
        now = datetime.now(UTC)
        return [
            (
                car,
                profile,
                {"vin": VIN, "Data": [sample("53", now.isoformat())]},
                now,
                now.isoformat(),
                (now, "test.zip", True),
            )
        ]

    async def native():
        status.last_cloud_poll_succeeded = True

    status._poll_data_act = optional
    status._poll_native_status = native
    await asyncio.wait_for(status.poll(), timeout=1)
    await asyncio.wait_for(started.wait(), timeout=1)
    task = status._data_act_task
    assert not task.done()
    await status.poll()
    assert status._data_act_task is task
    assert status.last_cloud_poll_succeeded
    assert "stateOfCharge" not in car.readings
    finish.set()
    await asyncio.wait_for(task, timeout=1)
    assert car.readings["stateOfCharge"]["value"] == 53
    notify.assert_called_once()
    await status.async_stop_data_act()


@pytest.mark.asyncio
async def test_portal_auth_rejection_is_terminal_and_no_native_reauth():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import (
        DataActAuthorizationRequired,
        DataActClient,
    )

    login = AsyncMock(side_effect=DataActAuthorizationRequired("denied"))
    client = DataActClient(None, login=login)
    for _ in range(2):
        with pytest.raises(DataActUnavailable):
            await client.latest(VIN)
    login.assert_awaited_once()
    assert client.authorization_required


@pytest.mark.parametrize(
    "action",
    [
        "https://untrusted.invalid/login/authenticate",
        "/signin-service/v1/oauth/consent",
        "https://eu-data-act.drivesomethinggreater.com/login",
        "https://eu-data-act.vwgroup-datahub.com/login",
    ],
)
def test_portal_credentials_never_submit_to_other_destinations(action):
    from custom_components.audiconnect.v3.data_act_auth import _form

    html = (
        f'<form action="{action}">'
        '<input type="hidden" name="hmac" value="fake">'
        '<input type="hidden" name="_csrf" value="fake">'
        "</form>"
    )
    with pytest.raises(DataActUnavailable):
        _form(
            html, "https://identity.vwgroup.io/signin-service/v1/login", "authenticate"
        )


def test_portal_password_form_uses_only_reviewed_fields():
    from custom_components.audiconnect.v3.data_act_auth import _form

    html = (
        '<form action="/signin-service/v1/audi/login/authenticate">'
        '<input type="hidden" name="hmac" value="example">'
        '<input type="hidden" name="_csrf" value="example">'
        '<input type="hidden" name="consent" value="accept">'
        "</form>"
    )
    target, fields = _form(
        html, "https://identity.vwgroup.io/signin-service/v1/login", "authenticate"
    )
    assert target.endswith("/login/authenticate")
    assert fields == {"hmac": "example", "_csrf": "example"}


def test_data_act_enum_and_temperature_mappings_do_not_invent_state():
    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    stamp = (now - timedelta(hours=35)).isoformat()

    def item(key, name, value):
        return {
            "key": key,
            "dataFieldName": name,
            "value": value,
            "timestampUtc": stamp,
        }

    payload = {
        "vin": VIN,
        "Data": [
            item(
                "6810b781-e54a-35e8-af98-fcdefb54bac6",
                "outside_temperature",
                "2812",
            ),
            item(
                "60a4f436-5534-32f4-b4cc-b5a88a9d4b91",
                "state_front_left_door_window_lifter",
                "3",
            ),
            item(
                "5fcf7d27-6b76-3de0-9ce9-f207370cdaff",
                "state_front_right_door_window_lifter",
                "1",
            ),
            item(
                "60bc0937-f5a7-3809-9535-9a7942e5dd94",
                "lock_state",
                "locked",
            ),
        ],
    }
    rows = data_act_observations(payload, now, registry)
    assert rows["outdoor_temperature"]["value"] == 8.05
    assert rows["left_front_window_open"]["value"] is False
    assert rows["right_front_window_open"]["value"] is None
    assert rows["plugLockState"]["value"] == "locked"
    assert "doorLockStatus" not in rows
    assert "any_door_unlocked" not in rows
    assert all(row["captured"] == stamp for row in rows.values())


@pytest.mark.asyncio
async def test_vehicle_denial_is_scoped_and_not_retried():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import (
        DataActClient,
        DataActVehicleDenied,
    )

    client = DataActClient(None)
    client._json = AsyncMock(side_effect=DataActVehicleDenied("denied"))
    with pytest.raises(DataActVehicleDenied):
        await client.latest(VIN)
    assert await client.latest(VIN) is None
    client._json.assert_awaited_once()
    assert not client.authorization_required
    assert client.denied_vins == {VIN}
    assert client.delivery_states[VIN] == "vehicle_access_denied"
    other = "WAUZZZ4M0MD123457"
    client._json = AsyncMock(return_value={})
    assert await client.latest(other) is None
    client._json.assert_awaited_once()


def test_revoked_family_restores_native_without_replaying_old_data():
    from custom_components.audiconnect.v3.attribute_runtime import (
        remove_family_observations,
    )

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    earlier = now - timedelta(hours=3)
    assert record_observation(
        car,
        profile,
        "stateOfCharge",
        80,
        earlier.isoformat(),
        earlier,
        "native",
        "charging",
        "cariad",
        fresh=True,
        operation="cariad.climate.status.batch",
        persist_evidence=False,
    )
    assert observe_data_act(
        car,
        profile,
        {"vin": VIN, "Data": [sample("52", now.isoformat())]},
        now,
        now.isoformat(),
    )
    assert car.readings["stateOfCharge"]["family"] == "eu_data_act"
    assert remove_family_observations(car, profile, "eu_data_act", now)
    assert car.readings["stateOfCharge"]["family"] == "cariad"
    assert car.readings["stateOfCharge"]["value"] == 80
    assert "eu_data_act" not in car.family_readings["stateOfCharge"]


def test_data_act_vehicle_capture_provenance_uses_real_observation_clock():
    from custom_components.audiconnect.v3.freshness import vehicle_capture_summary

    now = datetime.now(UTC)
    captured = (now - timedelta(hours=35)).isoformat()
    delivered = (now - timedelta(minutes=10)).isoformat()
    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    assert observe_data_act(
        car, profile, {"vin": VIN, "Data": [sample("52", captured)]}, now, delivered
    )
    summary = vehicle_capture_summary(car, now)
    assert summary["source_family"] == "eu_data_act"
    assert summary["source_delivered_at"] == delivered
    assert summary["source_observed_at"] == now.isoformat()
    assert summary["vehicle_age_minutes"] == 2100
    assert summary["vehicle_freshness"] == "stale"


@pytest.mark.asyncio
async def test_intermediate_success_does_not_reset_portal_reauthentication_guard():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    session = MagicMock()
    response = SimpleNamespace(status=200, headers={}, content_length=2)
    response.content = MagicMock()

    async def chunks(_size):
        yield b"{}"

    response.content.iter_chunked = chunks
    session.get.return_value.__aenter__.return_value = response
    login = AsyncMock()
    client = DataActClient(session, login=login)
    client._logged_in = True
    other = "WAUZZZ4M0MD123457"
    client._identifiers = {VIN: "existing", other: "other"}

    async def listing(path, **kwargs):
        response.status = 200
        assert await client._get(path, limit=100) == b"{}"
        if "/metadata/" in path:
            return {"Identifier": "other" if other in path else "existing"}
        if other in path:
            return []
        response.status = 401
        return [{"name": "new.zip", "createdOn": datetime.now(UTC).isoformat()}]

    client._json = listing
    # The established session expires at the final delivery request.
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert not client.authorization_required
    assert not client._logged_in
    client.quota.retry_at = None
    # Renew once, even if another VIN happens to succeed before the failed VIN.
    assert await client.latest(other) is None
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert client.authorization_required
    login.assert_awaited_once()
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    login.assert_awaited_once()


@pytest.mark.asyncio
async def test_portal_delivery_states_and_future_delivery_guard():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    now = datetime.now(UTC)
    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            None,
            {"Identifier": "existing"},
            [{"name": "future.zip", "createdOn": "2099-01-01T00:00:00+00:00"}],
            {"Identifier": "existing"},
            [{"name": "new_no_content_found.zip", "createdOn": now.isoformat()}],
            {"Identifier": "existing"},
            [{"name": "real.zip", "createdOn": now.isoformat()}],
            {"Identifier": "existing"},
            [{"name": "real.zip", "createdOn": now.isoformat()}],
        ]
    )
    client._get = AsyncMock(return_value=archive({"vin": VIN, "Data": [sample("52")]}))
    for expected in (
        "subscription_unavailable",
        "no_nonempty_dataset",
        "no_nonempty_dataset",
    ):
        assert await client.latest(VIN) is None
        assert client.delivery_states[VIN] == expected
    client._get.assert_not_awaited()
    result = await client.latest(VIN)
    assert result is not None
    client.acknowledge(VIN, result[2])
    assert client.delivery_states[VIN] == "dataset_received"
    assert await client.latest(VIN) is None
    assert client.delivery_states[VIN] == "no_new_dataset"
    client._get.assert_awaited_once()


def test_data_act_status_counts_only_canonical_observations():
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    row = {"family": "eu_data_act", "value": 52}
    car.family_readings["stateOfCharge"] = {"eu_data_act": row}
    car.readings["stateOfCharge"] = row
    car.readings["last_update_time"] = row
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=None),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    result = status.data_act_poll_status()
    assert result["mapped_observations"] == result["selected_readings"] == 1
    car.readings["stateOfCharge"] = {"family": "cariad", "value": 53}
    result = status.data_act_poll_status()
    assert result["mapped_observations"] == 1
    assert result["selected_readings"] == 0


def test_data_act_account_status_is_derived_from_channel_state():
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    client = DataActClient(None)
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    assert status.data_act_poll_status()["result"] == "initializing"
    status._data_act_attempt_at = datetime.now(UTC)
    for delivery, expected in (
        ("dataset_received", "dataset_received"),
        ("vehicle_access_denied", "vehicle_access_denied"),
        ("subscription_unavailable", "subscription_unavailable"),
        ("unavailable", "unavailable"),
    ):
        client.delivery_states[VIN] = delivery
        report = status.data_act_poll_status()
        assert report["result"] == expected
        assert report["delivery_states"] == {delivery: 1}
    client.authorization_required = True
    assert status.data_act_poll_status()["result"] == "authorization_required"


@pytest.mark.asyncio
async def test_delivery_is_retried_until_status_acknowledges_it():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    now = datetime.now(UTC)
    listing = [{"name": "new.zip", "createdOn": now.isoformat()}]
    client = DataActClient(None)
    client._json = AsyncMock(side_effect=[{"Identifier": "existing"}, listing] * 3)
    client._get = AsyncMock(return_value=archive({"vin": VIN, "Data": [sample("52")]}))
    first = await client.latest(VIN)
    second = await client.latest(VIN)
    assert first == second
    assert client._get.await_count == 2
    client.acknowledge(VIN, second[2])
    assert await client.latest(VIN) is None


@pytest.mark.asyncio
async def test_optional_status_only_update_is_published_without_registry_migration():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    client = DataActClient(None)
    notify = Mock()
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        notify=notify,
    )

    async def poll():
        client.delivery_states[VIN] = "subscription_unavailable"
        return []

    status._poll_data_act = poll
    await status._collect_data_act()
    notify.assert_called_once_with(reconcile_registry=False)
    await status._collect_data_act()
    notify.assert_called_once()


@pytest.mark.asyncio
async def test_portal_identity_only_enriches_owned_missing_fields():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.engine import V3Engine
    from custom_components.audiconnect.v3.identity_cache import capture_identity
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi vehicle", "", "", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    client = DataActClient(None)
    client._json = AsyncMock(
        return_value={
            "vehicles": [
                {
                    "vin": VIN,
                    "modelName": "Audi Q8",
                    "modelYear": 2021,
                    "vehicleNickname": "Not the model",
                },
                {"vin": "WAUZZZ4M0MD123457", "modelName": "Audi A8"},
            ]
        }
    )
    engine = SimpleNamespace(
        _rebind_identity_context=Mock(),
        health=SimpleNamespace(observe_inventory=Mock()),
    )
    storage = SimpleNamespace(async_save=AsyncMock())
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=storage,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        apply_identity=lambda *args, **kwargs: V3Engine._apply_identity_candidate(
            engine, *args, **kwargs
        ),
    )
    assert await status._enrich_data_act_identity(client)
    assert car.model == "Audi Q8"
    assert car.model_year == "2021"
    assert car.identity_operation == "eu_data_act.identity.vehicles"
    assert capture_identity(car)["operation"] == car.identity_operation
    assert profile.manufacturer_identity["source"] == "eu_data_act_modelName"
    schema = profile.job_schema["eu_data_act.identity.vehicles"]
    assert schema["outcome"] == "matched_vehicle"
    assert any(field["path"] == "modelName" for field in schema["fields"])
    assert VIN not in str(schema)
    assert "Audi Q8" not in str(schema)
    assert not await status._enrich_data_act_identity(client)
    client._json.assert_awaited_once()
    storage.async_save.assert_awaited_once()
    status._update_capture_projection()
    assert car.readings["model"]["family"] == "eu_data_act"


@pytest.mark.parametrize(
    "row",
    [
        {"vehicleNickname": "Audi Q8"},
        {"modelName": "vehicle"},
        {"modelName": "unknown"},
    ],
)
def test_portal_identity_does_not_promote_nickname_or_placeholder(row):
    candidate = V3Vehicle.from_data_act(
        {"vin": VIN, **row}, "BE", CapabilityRegistry.from_json_file(catalog_path())
    )
    assert not candidate.model
    assert not candidate.model_family


def test_data_act_discovery_reuses_schema_inventory_without_raw_values():
    from custom_components.audiconnect.v3.read_discovery import (
        data_act_discovery,
        record_data_act_fields,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle(VIN, "Audi vehicle", "", "", "BE")
    profile = DevelopmentProfile(registry, car.context)
    unknown = {
        "key": "00000000-0000-0000-0000-000000000001",
        "dataFieldName": "unmapped_signal",
        "value": "private raw data",
        "timestampUtc": now.isoformat(),
    }
    payload = {"vin": VIN, "Data": [sample("52", now.isoformat()), unknown]}
    assert record_data_act_fields(profile, payload, now)
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    report = data_act_discovery(car, profile, include_fields=True)
    assert report["fields_observed"] == 2
    assert report["fields_mapped"] == report["fields_normalized"] == 1
    assert report["fields_unmapped"] == 1
    assert report["fields"][1]["status"] == "mapping_missing"
    assert "private raw data" not in json.dumps(profile.job_schema)
    assert VIN not in json.dumps(profile.job_schema)
    assert not record_data_act_fields(profile, {"Data": []}, now)
    assert data_act_discovery(car, profile)["fields_observed"] == 2
    assert not profile.attribute_routes and not profile.attribute_evidence
    from custom_components.audiconnect.v3.capability_status import build_status_report

    sources = build_status_report(car, profile)["family_discovery"]
    source = next(item for item in sources if item["id"] == "eu_data_act")
    assert source["fields_observed"] == 2
    assert source["fields_mapped"] == source["normalized"] == source["selected"] == 1
    assert source["fresh"] == 1
    assert not source["read_scan"]
    assert "private raw data" not in str(source)


@pytest.mark.asyncio
async def test_missing_subscription_removes_only_optional_readings():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    earlier = now - timedelta(minutes=10)
    record_observation(
        car,
        profile,
        "stateOfCharge",
        80,
        earlier.isoformat(),
        now,
        "native",
        "charging",
        "cariad",
        fresh=True,
        operation="cariad.climate.status.batch",
        persist_evidence=False,
    )
    observe_data_act(
        car,
        profile,
        {"vin": VIN, "Data": [sample("52", now.isoformat())]},
        now,
        now.isoformat(),
    )
    client = DataActClient(None)
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        notify=Mock(),
    )

    async def poll():
        client.delivery_states[VIN] = "subscription_unavailable"
        return []

    status._poll_data_act = poll
    await status._collect_data_act()
    assert car.readings["stateOfCharge"]["value"] == 80
    assert "eu_data_act" not in car.family_readings["stateOfCharge"]
    assert status.data_act_poll_status()["result"] == "subscription_unavailable"


def test_data_act_duration_and_hood_enrichment_rejects_sentinels():
    from datetime import UTC, datetime
    from custom_components.audiconnect.v3.attribute_runtime import data_act_observations

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    payload = {
        "Data": [
            {
                "key": "cf28f7d9-6201-30b8-82e5-a461968d30dc",
                "dataFieldName": "remaining_charging_time",
                "value": "42",
                "timestampUtc": now.isoformat(),
            },
            {
                "key": "1c62bf0a-8088-332c-9399-3b8cb0573099",
                "dataFieldName": "remaining_climatisation_time",
                "value": "-1",
                "timestampUtc": now.isoformat(),
            },
            {
                "key": "d48ccd21-a39f-33eb-989b-d81bd23fa766",
                "dataFieldName": "state_of_hood",
                "value": "3",
                "timestampUtc": now.isoformat(),
            },
        ]
    }
    result = data_act_observations(payload, now, registry)
    assert result["remainingChargingTime"]["value"] == 42
    assert result["remainingClimatisationTime"]["value"] is None
    assert result["hood_open"]["value"] is False


def test_optional_identity_withdrawal_preserves_native_telemetry_and_history():
    from custom_components.audiconnect.v3.identity_cache import (
        capture_identity,
        withdraw_optional_identity,
        without_optional_identity,
    )

    now = datetime.now(UTC)
    car = V3Vehicle.from_data_act(
        {"vin": VIN, "modelName": "Audi Q8", "modelYear": 2021},
        "BE",
        CapabilityRegistry.from_json_file(catalog_path()),
    )
    car.identity_observed_at = now.isoformat()
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    profile.manufacturer_identity = capture_identity(car)
    assert profile.manufacturer_identity
    assert not without_optional_identity(profile.manufacturer_identity)
    car.readings["stateOfCharge"] = {"value": 80, "family": "cariad"}
    car.trip_history.append({"startMileage": 1, "overallMileage": 2})
    assert withdraw_optional_identity(car, profile)
    assert not car.model and not car.model_year and not profile.manufacturer_identity
    assert car.readings["stateOfCharge"]["value"] == 80
    assert len(car.trip_history) == 1
    assert not withdraw_optional_identity(car, profile)

    car = V3Vehicle(VIN, "Audi Q8", "Audi Q8", "q8", "BE")
    car.model_source = "audi_long_name"
    car.identity_operation = "graphql.inventory.vehicleList"
    car.identity_observed_at = now.isoformat()
    car.model_year = "2021"
    car.year_operation = "eu_data_act.identity.vehicles"
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    profile.manufacturer_identity = capture_identity(car)
    assert withdraw_optional_identity(car, profile)
    assert car.model == "Audi Q8" and not car.model_year
    assert profile.manufacturer_identity["model"] == "Audi Q8"
    assert not profile.manufacturer_identity["year"]


@pytest.mark.asyncio
async def test_native_and_portal_share_a_bounded_response_reader():
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.data_act import read_bounded
    from custom_components.audiconnect.v3.transport import read_bounded_body

    async def chunks(_size):
        yield b"ab"
        yield b"cd"

    response = SimpleNamespace(
        content_length=None, content=SimpleNamespace(iter_chunked=chunks)
    )
    assert await read_bounded_body(response, 4) == b"abcd"
    with pytest.raises(ValueError, match="size limit"):
        await read_bounded_body(response, 3)
    with pytest.raises(DataActUnavailable, match="too large"):
        await read_bounded(response, 3)
    response.content_length = 10
    with pytest.raises(ValueError, match="size limit"):
        await read_bounded_body(response, 4)


def test_portal_duration_projects_eta_only_from_selected_source():
    from custom_components.audiconnect.v3.derived_values import project_charging_eta

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": "cf28f7d9-6201-30b8-82e5-a461968d30dc",
                "dataFieldName": "remaining_charging_time",
                "value": "30",
                "timestampUtc": now.isoformat(),
            }
        ],
    }
    observe_data_act(car, profile, payload, now, now.isoformat())
    project_charging_eta(car, profile, now)
    assert (
        car.readings["charging_complete_time"]["value"]
        == (now + timedelta(minutes=30)).isoformat()
    )
    assert car.readings["charging_complete_time"]["family"] == "eu_data_act"
    assert "charging_complete_time" not in car.family_readings
    from custom_components.audiconnect.v3.attribute_runtime import (
        remove_family_observations,
    )

    remove_family_observations(car, profile, "eu_data_act", now)
    project_charging_eta(car, profile, now)
    assert "charging_complete_time" not in car.readings


def test_data_act_observed_charging_and_parking_fields_use_shared_contract():
    from custom_components.audiconnect.v3.attribute_runtime import data_act_observations

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    rows = [
        {
            "key": "9da735bb-c5d5-39f8-bf53-0fa2a367aa8f",
            "dataFieldName": "charging_state",
            "value": "charging",
            "timestampUtc": now.isoformat(),
        },
        {
            "key": "c17ead4f-09b8-357f-ac2b-38c448ab88c4",
            "dataFieldName": "parking_lights",
            "value": "2",
            "timestampUtc": now.isoformat(),
        },
    ]
    result = data_act_observations({"Data": rows}, now, registry)
    assert result["chargingState"]["value"] == "charging"
    assert result["parking_light"]["value"] is False
    rows[0]["value"] = "unsupported"
    rows[1]["value"] = "1"
    assert all(
        row["value"] is None
        for row in data_act_observations({"Data": rows}, now, registry).values()
    )


def test_portal_identity_uses_declared_paths_and_never_role_or_nickname():
    registry = CapabilityRegistry.from_json_file(catalog_path())
    registry.families["eu_data_act"]["identity_mappings"][
        "eu_data_act.identity.vehicles"
    ] = {
        "model": "oem.model",
        "model_year": "oem.year",
    }
    row = {"vin": VIN, "modelName": "Audi Q8", "role": "owner", "nickName": "Audi Q8"}
    car = V3Vehicle.from_data_act(row, "BE", registry)
    assert not car.model and not car.model_year
    row["oem"] = {"model": "Audi A6", "year": 2022}
    car = V3Vehicle.from_data_act(row, "BE", registry)
    assert car.model == "Audi A6"
    assert car.model_year == "2022"
    assert car.model_source == "eu_data_act_oem.model"
    from custom_components.audiconnect.v3.identity_cache import (
        capture_identity,
        apply_cached_identity,
        without_optional_identity,
    )

    car.identity_observed_at = datetime.now(UTC).isoformat()
    identity = capture_identity(car)
    assert identity["source"] == "eu_data_act_oem.model"
    restored = V3Vehicle(VIN, "Audi vehicle", "", "", "BE")
    apply_cached_identity(restored, identity)
    assert restored.model == "Audi A6" and restored.identity_restored
    assert not without_optional_identity(identity)


def test_observed_portal_inventory_has_exact_declared_destinations():
    """The 84 observed structural fields must never silently lose a mapping."""
    from pathlib import Path

    from custom_components.audiconnect.v3.historical_catalog import ATTRIBUTES

    registry = CapabilityRegistry.from_json_file(catalog_path())
    inventory = json.loads(
        (
            Path(__file__).parent / "fixtures/v3_data_act_observed_fields.json"
        ).read_text()
    )
    mappings = registry.families["eu_data_act"]["observations"]
    assert len(inventory) == 84
    for row in inventory:
        mapping = mappings[row["key"]]
        assert mapping["field"] == row["name"]
        assert mapping["attribute"] in ATTRIBUTES or (
            mapping.get("detail") and mapping["attribute"].endswith("_detail")
        )


def test_portal_read_only_details_use_existing_observation_lifecycle():
    from custom_components.audiconnect.v3.attribute_runtime import (
        remove_family_observations,
    )
    from custom_components.audiconnect.v3.capability_status import build_status_report

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": "f8bbe94d-06e1-3311-bf8f-c0c99cc67d48",
                "dataFieldName": "parking_brake",
                "value": "1",
                "timestampUtc": now.isoformat(),
            },
            {
                "key": "c4a26fd6-c08f-3921-bb8c-23fab6751c54",
                "dataFieldName": "tyre_pressure_actual_front_left",
                "value": "2.8",
                "timestampUtc": now.isoformat(),
            },
            {
                "key": "0f43f2e7-3556-36a9-8271-a60bc54afad8",
                "dataFieldName": "echo",
                "value": "private-value",
                "timestampUtc": now.isoformat(),
            },
        ],
    }
    observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings["parking_brake_detail"]["value"] is True
    assert car.readings["parking_brake_detail"]["detail"] is True
    assert car.readings["tyre_pressure_actual_front_left_detail"]["value"] == 2.8
    assert car.readings["echo_detail"]["value"] is True
    source = next(
        row
        for row in build_status_report(car, profile)["family_discovery"]
        if row["id"] == "eu_data_act"
    )
    assert source["normalized_details"] == 3
    assert source["normalized"] == 0
    assert any(
        row["attribute"] == "parking_brake_detail"
        and row["capability"] == "vehicle_status"
        for row in source["details"]
    )
    assert "private-value" not in str(source)
    remove_family_observations(car, profile, "eu_data_act", now)
    assert "parking_brake_detail" not in car.readings


def test_timestamped_data_act_rejection_withdraws_only_its_own_value():
    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    earlier = (now - timedelta(minutes=10)).isoformat()
    record_observation(
        car,
        profile,
        "stateOfCharge",
        40,
        earlier,
        now,
        "native",
        "charging",
        "cariad",
        fresh=True,
        operation="cariad.climate.status.batch",
    )
    payload = {"vin": VIN, "Data": [sample("52", now.isoformat())]}
    observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings["stateOfCharge"]["value"] == 52
    # Missing field is not invalidation; an older invalid value cannot replace it.
    for incoming in ([], [sample(None, now.isoformat())], [sample("-1", earlier)]):
        observe_data_act(
            car, profile, {"vin": VIN, "Data": incoming}, now, now.isoformat()
        )
        assert car.readings["stateOfCharge"]["value"] == 52
    payload["Data"].append(sample("53", now.isoformat()))
    observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings["stateOfCharge"]["value"] == 40
    assert (
        car.family_readings["stateOfCharge"]["eu_data_act"]["status"] == "invalid_value"
    )
    from custom_components.audiconnect.v3.capability_status import build_status_report

    source = next(
        row
        for row in build_status_report(car, profile)["family_discovery"]
        if row["id"] == "eu_data_act"
    )
    assert source["priority"] == 30
    assert "stateOfCharge" in source["declared_attributes"]
    assert source["normalized"] == source["selected"] == 0
    observation = next(
        row for row in source["observations"] if row["attribute"] == "stateOfCharge"
    )
    assert observation["valid"] is False
    assert observation["status"] == "invalid_value"


def test_data_act_health_is_vehicle_scoped():
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    other = "WAUZZZ4M0MD123457"
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    denied = V3Vehicle(other, "Audi", "Q5", "q5", "DE")
    client = DataActClient(None)
    client.delivery_states.update(
        {VIN: "dataset_received", other: "vehicle_access_denied"}
    )
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car, other.lower(): denied},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    assert status.data_act_poll_status()["result"] == "dataset_received"
    assert status.data_act_poll_status(car)["result"] == "dataset_received"
    report = status.data_act_poll_status(denied)
    assert report["result"] == "vehicle_access_denied"
    assert report["delivery_states"] == {"vehicle_access_denied": 1}


@pytest.mark.parametrize(
    "change",
    [
        {"attribute": "nonexistent"},
        {"min": 100, "max": 0},
        {"values": {"x": True}},
        {"scale": 2},
        {"detail": True},
    ],
)
def test_registry_rejects_malformed_source_mappings(change):
    from custom_components.audiconnect.v3.registry import RegistryError

    raw = json.loads(catalog_path().read_text())
    raw["api_families"]["eu_data_act"]["observations"][SOC].update(change)
    with pytest.raises(RegistryError):
        CapabilityRegistry(raw)


def test_data_act_connection_state_distinguishes_delivery_from_configuration():
    from custom_components.audiconnect.v3.status_engine import data_act_connection_state

    cases = (
        ("not_configured", {}, "not_configured"),
        ("initializing", {}, "awaiting_data"),
        ("no_new_dataset", {"no_nonempty_dataset": 1}, "awaiting_data"),
        ("no_new_dataset", {"empty_dataset": 1}, "awaiting_data"),
        ("dataset_received", {"dataset_received": 1}, "connected"),
        ("no_new_dataset", {"no_new_dataset": 1}, "connected"),
        (
            "dataset_received",
            {"dataset_received": 1, "vehicle_access_denied": 1},
            "partial",
        ),
        (
            "authorization_required",
            {"dataset_received": 1},
            "authorization_required",
        ),
        ("rate_limited", {"dataset_received": 1}, "rate_limited"),
        (
            "subscription_unavailable",
            {"subscription_unavailable": 1},
            "subscription_unavailable",
        ),
    )
    for result, deliveries, expected in cases:
        assert data_act_connection_state(result, deliveries) == expected


def test_diagnostics_exposes_capture_sources_without_vehicle_values():
    from types import SimpleNamespace as NS

    from custom_components.audiconnect.v3.capability_status import (
        diagnostic_capability_summary,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(registry, car.context)
    captured = (now - timedelta(minutes=20)).isoformat()
    observe_data_act(
        car,
        profile,
        {"vin": VIN, "Data": [sample("52", captured)]},
        now,
        now.isoformat(),
    )
    report = diagnostic_capability_summary(car, profile, registry, NS(uses_auth0=True))
    row = next(
        row for row in report["capture_evidence"] if row["attribute"] == "stateOfCharge"
    )
    assert row["family"] == "eu_data_act"
    assert row["captured"] == captured
    assert row["selected"] and row["valid"]
    assert "value" not in row and "path" not in row


def test_newer_stopped_charging_suppresses_older_eta_without_erasing_duration():
    from custom_components.audiconnect.v3.derived_values import project_charging_eta

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle(VIN, "Audi", "", "", "BE")
    profile = DevelopmentProfile(registry, car.context)
    duration = {
        "value": 30,
        "captured": (now - timedelta(minutes=10)).isoformat(),
        "family": "eu_data_act",
    }
    car.readings["remainingChargingTime"] = duration
    car.readings["chargingState"] = {
        "value": "charging",
        "captured": now.isoformat(),
    }
    project_charging_eta(car, profile, now)
    assert "charging_complete_time" in car.readings
    car.readings["chargingState"]["value"] = "readyForCharging"
    project_charging_eta(car, profile, now)
    assert "charging_complete_time" not in car.readings
    assert car.readings["remainingChargingTime"] == duration
    car.readings["chargingState"]["captured"] = (
        now - timedelta(minutes=20)
    ).isoformat()
    project_charging_eta(car, profile, now)
    assert "charging_complete_time" in car.readings


def test_data_act_adaptive_backoff_and_restart_checkpoint():
    from custom_components.audiconnect.v3.data_act import DataActClient

    now = datetime.now(UTC)
    quota = DataActClient(None).quota
    quota.observe(429, {}, now)
    assert quota.retry_at == now + timedelta(minutes=15)
    restored = DataActClient(None).quota
    restored.restore_rate_limit(quota.rate_limit_checkpoint())
    with pytest.raises(RuntimeError):
        restored.authorize(now + timedelta(minutes=14))
    due = restored.retry_at
    restored.authorize(due)
    restored.observe(429, {}, due)
    assert restored.retry_at == due + timedelta(minutes=30)
    due = restored.retry_at
    restored.authorize(due)
    restored.observe(429, {"Retry-After": "86400"}, due)
    assert restored.retry_at == due + timedelta(days=1)
    due = restored.retry_at
    restored.authorize(due)
    restored.observe(302, {}, due, allow_redirect=True)
    assert restored.retry_at is None


@pytest.mark.asyncio
async def test_portal_rate_limit_keeps_delivery_and_avoids_false_unavailable():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client.delivery_states[VIN] = "dataset_received"

    async def limited(_vin):
        client.quota.observe(429, {}, datetime.now(UTC))
        raise DataActUnavailable("Data Act read unavailable")

    client._latest = limited
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert client.delivery_states[VIN] == "dataset_received"
    assert client.quota.rate_limit_streak == 1
    client.quota.retry_at = None
    client._latest = AsyncMock(return_value=None)
    await client.latest(VIN)
    assert client.quota.rate_limit_streak == 0


def test_data_act_due_time_slows_when_no_new_data():
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    client = DataActClient(None)
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    now = datetime.now(UTC)
    status._data_act_attempt_at = now
    client.delivery_states[VIN] = "dataset_received"
    assert status._data_act_due_at(client) == now + timedelta(minutes=30)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    status.vehicles[VIN.lower()] = car
    car.family_readings["stateOfCharge"] = {
        "eu_data_act": {
            "value": 52,
            "captured": (now - timedelta(days=1)).isoformat(),
        }
    }
    # An older capture in a newly delivered dataset does not imply idle delivery.
    assert status._data_act_due_at(client) == now + timedelta(minutes=30)
    car.family_readings["stateOfCharge"]["eu_data_act"]["captured"] = now.isoformat()
    assert status._data_act_due_at(client) == now + timedelta(minutes=30)
    client.delivery_states[VIN] = "no_new_dataset"
    assert status._data_act_due_at(client) == now + timedelta(hours=1)
    client.quota.observe(429, {}, now)
    assert status._data_act_due_at(client) == now + timedelta(minutes=15)
    client.quota.observe(429, {"Retry-After": "10800"}, now)
    assert status._data_act_due_at(client) == now + timedelta(hours=3)
    assert status.data_act_poll_status()["result"] == "rate_limited"
    client.quota.rate_limit_streak = 0
    client._reauth_path = "/expired"
    assert status.data_act_poll_status()["result"] == "session_refresh_pending"


@pytest.mark.asyncio
async def test_data_act_restored_cooldown_skips_portal_requests():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    client = DataActClient(None)
    client.latest = AsyncMock()
    now = datetime.now(UTC)
    checkpoint = {
        "retry_at": (now + timedelta(hours=4)).isoformat(),
        "streak": 2,
    }
    storage = SimpleNamespace(
        async_load_api_backoff=AsyncMock(return_value=checkpoint),
        async_save_api_backoff=AsyncMock(),
    )
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    notify = Mock()
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=storage,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        notify=notify,
    )
    await status._collect_data_act()
    await status._collect_data_act()
    storage.async_load_api_backoff.assert_awaited_once()
    storage.async_save_api_backoff.assert_not_awaited()
    client.latest.assert_not_awaited()
    notify.assert_called_once_with(reconcile_registry=False)
    report = status.data_act_poll_status()
    assert report["result"] == "rate_limited"
    assert report["next_poll_at"] == checkpoint["retry_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("resource", ["metadata", "list"])
async def test_empty_subscription_after_throttle_clears_recovery(resource):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    session = MagicMock()
    session.get.return_value.__aenter__.return_value = SimpleNamespace(
        status=404, headers={}
    )
    client = DataActClient(session)
    if resource == "list":
        real_json = client._json

        async def metadata_then_list(path, **kwargs):
            if "/metadata/" in path:
                return {"Identifier": "existing"}
            return await real_json(path, **kwargs)

        client._json = metadata_then_list
    now = datetime.now(UTC)
    client.quota.observe(429, {"Retry-After": "0"}, now - timedelta(seconds=1))
    if resource == "list":
        with pytest.raises(DataActUnavailable):
            await client.latest(VIN)
        assert client.delivery_states[VIN] == "unavailable"
        assert client.failures[VIN]["reason"] == "listing_unavailable"
    else:
        assert await client.latest(VIN) is None
        assert client.delivery_states[VIN] == "subscription_unavailable"
    assert client.quota.retry_at is None
    assert client.quota.rate_limit_streak == 0
    assert client.quota.rate_limit_checkpoint() == {}
    assert session.get.call_count == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.vwgroup-datahub.com/login",
        "https://eu-data-act.vwgroup-datahub.com.evil.invalid/login",
        "https://eu-data-act.vwgroup-datahub.com@evil.invalid/login",
        "http://eu-data-act.vwgroup-datahub.com/login",
        "https://eu-data-act.vwgroup-datahub.com:444/login",
    ],
)
def test_portal_migration_does_not_widen_host_allowlist(url):
    from custom_components.audiconnect.v3.data_act_auth import _host

    with pytest.raises(DataActUnavailable):
        _host(url)


def _classic_portal_authorize(state):
    from urllib.parse import urlencode

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import IDENTITY

    return (
        IDENTITY
        + "/oidc/v1/authorize?"
        + urlencode(
            {
                "client_id": "synthetic-client",
                "response_type": "code",
                "redirect_uri": PORTAL + "/login",
                "state": state,
            }
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_hop", [False, True])
@pytest.mark.parametrize("marketing", ["none", "skip", "repeat", "missing", "foreign"])
async def test_portal_migration_login_callback_and_credentials(legacy_hop, marketing):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from urllib.parse import parse_qs, urlsplit

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        CALLBACK,
        IDENTITY,
        DataActPortalLogin,
    )

    session = MagicMock()
    login = DataActPortalLogin(session, "synthetic@example.invalid", "secret", "BE")
    identifier = IDENTITY + "/signin-service/v1/audi/login/identifier"
    authenticate = IDENTITY + "/signin-service/v1/audi/login/authenticate"
    landing = PORTAL + "/login?state=" + login.state
    legacy = "https://eu-data-act.drivesomethinggreater.com/login?state=" + login.state

    def reply(status, *, location=None, html="", cookies=None):
        async def chunks(_size):
            yield html.encode()

        response = SimpleNamespace(
            status=status,
            headers={"Location": location} if location else {},
            cookies=cookies or {},
            content_length=len(html),
            content=SimpleNamespace(iter_chunked=chunks),
        )
        context = MagicMock()
        context.__aenter__.return_value = response
        return context

    def form(action):
        return (
            f'<form action="{action}">'
            '<input type="hidden" name="hmac" value="example">'
            '<input type="hidden" name="_csrf" value="example">'
            "</form>"
        )

    marketing_page = IDENTITY + "/v2/login/ui/marketing-consent"
    marketing_url = marketing_page + "?relayState=example&state=opaque"
    marketing_skip = marketing_page + "/skip"
    initial_landing = legacy if legacy_hop else landing
    if marketing in ("skip", "repeat"):
        initial_landing = marketing_url
    elif marketing == "missing":
        initial_landing = marketing_page + "?relayState=example"
    elif marketing == "foreign":
        initial_landing = marketing_url.replace("identity.vwgroup.io", "evil.invalid")
    responses = [
        reply(302, location=_classic_portal_authorize(login.state)),
        reply(200, html=form(identifier)),
        reply(200, html=form(authenticate)),
        reply(302, location=initial_landing),
    ]
    if marketing in ("skip", "repeat", "missing"):
        responses.append(reply(200, html="<form>Not now</form>"))
    if marketing == "skip":
        responses.append(reply(302, location=legacy if legacy_hop else landing))
    elif marketing == "repeat":
        responses.extend(
            [reply(302, location=marketing_url), reply(200, html="Not now")]
        )
    if legacy_hop:
        responses.append(reply(301, location=landing))
    responses.extend(
        [
            reply(302, location=PORTAL + CALLBACK),
            reply(302, cookies={"access_token": "synthetic"}),
        ]
    )
    session.request.side_effect = responses
    if marketing in ("repeat", "missing", "foreign"):
        with pytest.raises(DataActUnavailable):
            await login.authenticate(MagicMock())
        posts = [
            call for call in session.request.call_args_list if call.args[0] == "POST"
        ]
        assert len(posts) == (3 if marketing == "repeat" else 2)
        assert all("evil.invalid" not in call.args[1] for call in posts)
        return
    await login.authenticate(MagicMock())
    calls = session.request.call_args_list
    assert parse_qs(urlsplit(calls[1].args[1]).query)["redirect_uri"] == [
        "https://eu-data-act.vwgroup-datahub.com/login"
    ]
    assert calls[-1].args == ("GET", PORTAL + CALLBACK)
    assert all(call.kwargs["allow_redirects"] is False for call in calls)
    for call in calls:
        if call.args[0] == "POST":
            assert call.args[1] in (identifier, authenticate, marketing_skip)
            if call.args[1] == marketing_skip:
                assert call.kwargs["data"] == {
                    "relayState": "example",
                    "state": "opaque",
                }
                assert call.kwargs["headers"] == {
                    "Origin": IDENTITY,
                    "Referer": marketing_url,
                }
        else:
            assert call.kwargs["data"] is None
            assert "Origin" not in (call.kwargs["headers"] or {})
    assert sum(call.args[1] == marketing_skip for call in calls) == (
        1 if marketing == "skip" else 0
    )


@pytest.mark.asyncio
async def test_portal_migration_data_reads_use_new_host_and_refuse_redirect():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    session = MagicMock()
    session.get.return_value.__aenter__.return_value = SimpleNamespace(
        status=302, headers={"Location": "https://evil.invalid/"}
    )
    client = DataActClient(session)
    with pytest.raises(DataActUnavailable):
        await client._get("/proxy_api/test", limit=100)
    session.get.assert_called_once_with(
        "https://eu-data-act.vwgroup-datahub.com/proxy_api/test",
        headers={"User-Agent": "HA_audiconnect"},
        allow_redirects=False,
    )


def test_portal_soc_is_not_latched_or_released_by_other_fields():
    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    earlier = (now - timedelta(hours=1)).isoformat()
    primary = {
        "key": "ae0294b4-1286-3e98-a818-1485b8d88430",
        "dataFieldName": "state_of_charge",
        "value": "55",
        "timestampUtc": earlier,
    }
    observe_data_act(
        car, profile, {"vin": VIN, "Data": [primary]}, now, now.isoformat()
    )
    assert car.readings["stateOfCharge"]["value"] == 55
    rejected_mileage = {
        "key": "41c0805c-43e5-313e-9dfb-356cb8d20f7c",
        "dataFieldName": "mileage",
        "value": "-1",
        "timestampUtc": now.isoformat(),
    }
    observe_data_act(
        car, profile, {"vin": VIN, "Data": [rejected_mileage]}, now, now.isoformat()
    )
    assert car.readings["stateOfCharge"]["captured"] == earlier
    payload = {
        "vin": VIN,
        "Data": [sample("74", now.isoformat()), primary, rejected_mileage],
    }
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    row = car.readings["stateOfCharge"]
    assert row["value"] == 74 and row["captured"] == now.isoformat()
    assert row["path"] == SOC


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("manual", "manual"), ("timer", "timer"), ("42", None), ("other", None)],
)
def test_data_act_charge_mode_requires_known_preference(raw, expected):
    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": "97c7b448-13e7-3266-a6be-7487caf1a354",
                "dataFieldName": "charging_mode",
                "value": raw,
                "timestampUtc": now.isoformat(),
            }
        ],
    }
    row = data_act_observations(payload, now, registry)["preferredChargeMode"]
    assert row["value"] == expected
    if expected is None:
        assert row["reason"] == "invalid_source_value"
        payload["Data"][0]["timestampUtc"] = None
        assert "preferredChargeMode" not in data_act_observations(
            payload, now, registry
        )


def test_unknown_dated_data_act_charge_mode_cannot_displace_native_preference():
    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    ident = "preferredChargeMode"
    assert record_observation(
        car,
        profile,
        ident,
        "manual",
        None,
        now,
        "charging.chargeMode.value.preferredChargeMode",
        "charging",
        "cariad",
        fresh=False,
        operation="cariad.climate.status.batch",
        persist_evidence=False,
    )
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": "97c7b448-13e7-3266-a6be-7487caf1a354",
                "dataFieldName": "charging_mode",
                "value": "unreviewed_mode",
                "timestampUtc": now.isoformat(),
            }
        ],
    }
    observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings[ident]["value"] == "manual"
    assert car.readings[ident]["family"] == "cariad"
    assert car.family_readings[ident]["eu_data_act"]["status"] == "invalid_value"
    assert not profile.attribute_evidence and not profile.attribute_routes


@pytest.mark.parametrize(
    ("optional_value", "minutes_older", "expected"),
    [(-15300, 0, False), (15300, 0, True), (-15300, 15, None), (0, 0, True)],
)
def test_reviewed_maintenance_sign_reconciles_without_hiding_conflicts(
    optional_value, minutes_older, expected
):
    from custom_components.audiconnect.v3.capability_status import diagnostic_telemetry

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    registry = CapabilityRegistry.from_json_file(catalog_path())
    profile = DevelopmentProfile(registry, car.context)
    ident = "MAINTENANCE_INTERVAL_DISTANCE_TO_INSPECTION"
    assert record_observation(
        car,
        profile,
        ident,
        15300,
        now.isoformat(),
        now,
        "vehicleHealthInspection.maintenanceStatus.value.inspectionDue_km",
        "vehicleHealthInspection",
        "cariad",
        fresh=True,
        operation="cariad.selectivestatus.batch",
        persist_evidence=False,
    )
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": "ac86e00b-7fa1-3a59-b481-aa7cfc49b0d9",
                "dataFieldName": "maintenance_interval_distance_until_inspection",
                "value": optional_value,
                "timestampUtc": (now - timedelta(minutes=minutes_older)).isoformat(),
            }
        ],
    }
    observe_data_act(car, profile, payload, now, now.isoformat())
    before = dict(car.readings[ident])
    telemetry = diagnostic_telemetry(car, registry)
    row = next(item for item in telemetry["attributes"] if item["attribute"] == ident)
    assert row["same_capture_disagreement"] is expected
    assert row["selected_family"] == "cariad"
    assert row["selected"]["value"] == 15300
    assert car.family_readings[ident]["eu_data_act"]["value"] == -optional_value
    assert car.readings[ident] == before


@pytest.mark.parametrize("delivered", ["dataset_received", "no_new_dataset"])
@pytest.mark.parametrize(
    "failed", ["unavailable", "subscription_unavailable", "vehicle_access_denied"]
)
def test_mixed_data_act_delivery_reports_partial_account_health(delivered, failed):
    from types import SimpleNamespace

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    other = "WAUZZZ4M0MD123457"
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    affected = V3Vehicle(other, "Audi", "Q5", "q5", "DE")
    client = DataActClient(None)
    client.delivery_states.update({VIN: delivered, other: failed})
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car, other.lower(): affected},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    report = status.data_act_poll_status()
    assert report["result"] == delivered
    assert report["connection_state"] == "partial"
    assert report["delivery_states"] == {delivered: 1, failed: 1}
    assert status.data_act_poll_status(car)["connection_state"] == "connected"
    assert status.data_act_poll_status(affected)["connection_state"] == failed
    status._data_act_processing_failed = True
    assert status.data_act_poll_status()["connection_state"] == "unavailable"
    client.authorization_required = True
    assert status.data_act_poll_status()["connection_state"] == "authorization_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("has_data", [False, True])
async def test_acknowledged_zip_retains_content_state_on_repeat_and_recovery(has_data):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    now = datetime.now(UTC)
    listing = [{"name": "dataset.zip", "createdOn": now.isoformat()}]
    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            {"Identifier": "existing"},
            listing,
            {"Identifier": "existing"},
            listing,
            DataActUnavailable("temporary failure"),
            {"Identifier": "existing"},
            listing,
        ]
    )
    data = [sample("52")] if has_data else []
    client._get = AsyncMock(return_value=archive({"vin": VIN, "Data": data}))
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=SimpleNamespace(data_act_client=client),
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
    )
    status._data_act_attempt_at = now
    result = await client.latest(VIN)
    client.acknowledge(VIN, result[2])
    expected = "connected" if has_data else "awaiting_data"
    assert status.data_act_poll_status(car)["connection_state"] == expected
    assert await client.latest(VIN) is None
    assert status.data_act_poll_status(car)["connection_state"] == expected
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert status.data_act_poll_status(car)["connection_state"] == "unavailable"
    assert await client.latest(VIN) is None
    assert status.data_act_poll_status(car)["connection_state"] == expected
    assert client.delivery_diagnostics[VIN]["portal_file_created"] == now.isoformat()
    assert client._get.await_count == 1


def test_reviewed_additional_data_act_fields_preserve_capture_and_read_only_authority():
    from custom_components.audiconnect.v3.attribute_runtime import (
        remove_family_observations,
    )

    now = datetime.now(UTC)
    old = (now - timedelta(minutes=5)).isoformat()
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    fields = [
        ("b6ea5ae8-53ff-386d-8415-1baa0602bbb6", "outdoor_temperature", "15.5"),
        (
            "9185af4f-0ef9-3e85-a533-340303acb264",
            "battery_care_mode.charge_bcam_threshold",
            "80",
        ),
        (
            "90bf5833-6b80-3517-8b6b-6eee0abc1076",
            "setting_climatisation_at_unlock",
            "false",
        ),
        (
            "7a9942b3-4865-3b98-a8f6-b4fd4a67ccf6",
            "climatisation_settings.climatisation_without_hv_power",
            "true",
        ),
    ]
    payload = {
        "vin": VIN,
        "Data": [
            {"key": key, "dataFieldName": field, "value": value, "timestampUtc": old}
            for key, field, value in fields
        ],
    }
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    for ident, expected in {
        "outdoor_temperature": 15.5,
        "battery_care_threshold_detail": 80,
        "climate_at_unlock_detail": False,
        "climate_without_external_power_detail": True,
    }.items():
        row = car.readings[ident]
        assert row["value"] == expected
        assert row["captured"] == old
        assert row["family"] == "eu_data_act"
    assert not profile.attribute_evidence and not profile.attribute_routes
    assert remove_family_observations(car, profile, "eu_data_act", now)
    assert not car.readings


@pytest.mark.parametrize("raw", [-100, 0, 100])
def test_all_four_service_intervals_convert_signed_remaining_amount(raw):
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_observations,
        status_snapshot,
    )

    registry = CapabilityRegistry.from_json_file(catalog_path())
    now = datetime.now(UTC)
    mappings = registry.families["eu_data_act"]["observations"]
    fields = {
        key: mapping
        for key, mapping in mappings.items()
        if mapping["field"]
        in (
            "maintenance_interval_distance_until_inspection",
            "maintenance_interval_distance_until_oil_change",
            "maintenance_interval__time_until_inspection",
            "maintenance_interval__time_until_oil_change",
        )
    }
    assert len(fields) == 4
    payload = {
        "vin": VIN,
        "Data": [
            {
                "key": key,
                "dataFieldName": mapping["field"],
                "value": raw,
                "timestampUtc": now.isoformat(),
            }
            for key, mapping in fields.items()
        ],
    }
    observations = data_act_observations(payload, now, registry)
    assert set(observations) == {mapping["attribute"] for mapping in fields.values()}
    assert all(sample["value"] == -raw for sample in observations.values())
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(registry, car.context)
    observe_data_act(car, profile, payload, now, now.isoformat())
    assert not status_snapshot(car.readings)


def test_indexed_data_act_uses_existing_status_and_preserves_slot_semantics():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_indexed_details,
        remove_family_observations,
    )

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )

    def row(name, value, number):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": name,
            "value": value,
            "timestampUtc": now.isoformat(),
        }

    payload = {
        "vin": VIN,
        "Data": [
            row("doors.[0].open", "false", 1),
            row("doors[1].position", "FIRST_ROW_RIGHT", 2),
            row("doors.1.open", True, 3),
            row("doors.[1].state", "VALID", 4),
            row("profile_state_report.profiles.[2].target_soc", "80", 5),
            row("profile_state_report.profiles.[3].target_soc", "90", 6),
            row(
                "profile_state_report.profiles.[2].timers.[0].activation_state",
                False,
                7,
            ),
            row(
                "profile_state_report.profiles.[2].preferred_charging_times.[0].start_time",
                "22:15",
                8,
            ),
            row("plug_states.[0].lock_state", "PLUG_LOCK_STATE_LOCKED", 9),
            row("battery_state_report.cruising_ranges.[0].range", "101", 10),
            row("consumption_values.[1].consumption", "12.5", 11),
            row("profile_state_report.profiles.[2].minimum_soc", "17", 12),
            row("doors.[999].open", "true", 13),
            row("open", "true", 14),
        ],
    }
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    assert car.readings["right_front_door_open"]["value"] is True
    assert "left_front_door_open" not in car.readings
    assert "targetstateOfCharge" not in car.readings
    detail = data_act_indexed_details(car)
    assert detail["doors.index_0.open"]["value"] is False
    assert detail["profile_state_report.profiles.index_2.target_soc"]["value"] == 80
    assert detail["profile_state_report.profiles.index_3.target_soc"]["value"] == 90
    assert detail["profile_state_report.profiles.index_2.minimum_soc"]["value"] is None
    assert detail["consumption_values.index_1.consumption"]["value"] == 12.5
    assert all("999" not in name for name in detail)
    remove_family_observations(car, profile, "eu_data_act", now)
    assert not data_act_indexed_details(car)
    assert "right_front_door_open" not in car.readings


def test_indexed_access_duplicate_positions_do_not_select_an_incomplete_slot():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_observations,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())

    def row(name, value, number):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": name,
            "value": value,
            "timestampUtc": now.isoformat(),
        }

    for domain in ("door", "window"):
        rows = [
            row(f"{domain}s.[0].position", "FIRST_ROW_RIGHT", 1),
            row(f"{domain}s.[0].open", "true", 2),
        ]
        target = f"right_front_{domain}_open"
        assert (
            data_act_observations({"Data": rows}, now, registry)[target]["value"]
            is True
        )
        duplicate = row(f"{domain}s.[1].position", "FIRST_ROW_RIGHT", 3)
        for extra in (
            [],
            [row(f"{domain}s.[1].open", "invalid", 4)],
            [row(f"{domain}s.[1].open", "false", 4)],
        ):
            result = data_act_observations(
                {"Data": rows + [duplicate] + extra}, now, registry
            )
            assert target not in result
            assert result[f"data_act_indexed.{domain}s.index_0.open"]["value"] is True


def test_indexed_data_act_projects_only_unambiguous_dated_ranges_and_plug():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_observations,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())

    def row(name, value, number, stamp=now):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": name,
            "value": value,
            "timestampUtc": stamp.isoformat(),
        }

    rows = [
        row("battery_state_report.cruising_ranges.[2].range", 92, 1),
        row(
            "battery_state_report.cruising_ranges.[2].engine_type",
            "ENGINE_TYPE_TYPE_IS_ELECTRIC",
            2,
        ),
        row("battery_state_report.cruising_ranges.[2].unit", "RANGE_UNIT_KM", 3),
        row("plug_states.[0].plug_position", "PLUGPOSITION_REARRIGHT1", 4),
        row(
            "plug_states.[0].plug_connection_state",
            "PLUG_CONNECTION_STATE_DISCONNECTED",
            5,
        ),
        row("plug_states.[0].lock_state", "PLUG_LOCK_STATE_LOCKED", 6),
    ]

    def project(items):
        return data_act_observations({"Data": items}, now, registry)

    result = project(rows)
    assert result["measuredElectricRange"]["value"] == 92
    assert result["plugState"]["value"] == "disconnected"
    assert result["plugLockState"]["value"] == "locked"
    assert "primaryEngineRange" not in result
    assert "TOTAL_RANGE" not in result
    for engine in ("ENGINE_TYPE_PETROL_GASOLINE", "ENGINE_TYPE_PETROL_DIESEL"):
        fuel = project(
            [
                rows[0],
                row("battery_state_report.cruising_ranges.[2].engine_type", engine, 2),
            ]
            + rows[2:]
        )
        assert fuel["measuredFuelRange"]["value"] == 92
        assert "measuredElectricRange" not in fuel
    unknown = project(
        [
            rows[0],
            row("battery_state_report.cruising_ranges.[2].engine_type", "UNKNOWN", 2),
        ]
        + rows[2:]
    )
    assert "measuredFuelRange" not in unknown
    assert "measuredElectricRange" not in unknown
    assert "measuredElectricRange" not in project(rows[1:])
    assert "plugState" not in project(rows[:3] + rows[4:])
    assert "plugState" not in project(
        rows + [row("plug_states.[1].plug_position", "PLUGPOSITION_FRONT", 7)]
    )
    assert "measuredElectricRange" not in project(
        rows[:2]
        + [row("battery_state_report.cruising_ranges.[2].unit", "RANGE_UNIT_MI", 3)]
        + rows[3:]
    )
    assert "measuredElectricRange" not in project(
        rows[:2]
        + [
            row(
                "battery_state_report.cruising_ranges.[2].unit",
                "RANGE_UNIT_KM",
                3,
                now - timedelta(seconds=1),
            )
        ]
        + rows[3:]
    )


def test_indexed_data_act_service_requires_type_unit_and_consistent_capture():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_observations,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())

    def row(slot, field, value, number):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": f"service_maintenances.[{slot}].{field}",
            "value": value,
            "timestampUtc": now.isoformat(),
        }

    rows = [
        row(1, "service_type", "SERVICE_TYPE_INSPECTION", 1),
        row(1, "due_in_time.current_value", 140, 2),
        row(1, "due_in_time.unit", "UNIT_TIME_DAY", 3),
        row(1, "due_in_time.state", "VALID", 4),
        row(2, "service_type", "SERVICE_TYPE_OIL", 5),
        row(2, "due_in_distance.current_value", -250, 6),
        row(2, "due_in_distance.unit", "UNIT_DISTANCE_KM", 7),
    ]

    def project(items):
        return data_act_observations({"Data": items}, now, registry)

    inspection = "MAINTENANCE_INTERVAL_TIME_TO_INSPECTION"
    oil = "MAINTENANCE_INTERVAL_DISTANCE_TO_OIL_CHANGE"
    result = project(rows)
    assert result[inspection]["value"] == 140
    assert result[oil]["value"] == -250
    assert inspection not in project(rows[1:])
    assert inspection not in project(rows[:2] + rows[3:])
    assert inspection not in project(
        rows[:3] + [row(1, "due_in_time.state", "INVALID", 4)] + rows[4:]
    )
    assert oil not in project(
        rows[:-1] + [row(2, "due_in_distance.unit", "UNIT_DISTANCE_MILES", 7)]
    )
    assert oil not in project(
        rows
        + [
            row(3, "service_type", "SERVICE_TYPE_OIL", 8),
            row(3, "due_in_distance.current_value", 100, 9),
            row(3, "due_in_distance.unit", "UNIT_DISTANCE_KM", 10),
        ]
    )


def test_indexed_profile_ids_and_schedule_times_are_typed_read_only():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_observations,
    )

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())

    def row(name, value, number):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": name,
            "value": value,
            "timestampUtc": now.isoformat(),
        }

    prefix = "profile_state_report.profiles.[2]."
    rows = [
        row(prefix + "profile_id", "17", 1),
        row(prefix + "profile_type", "PROFILE_TYPE_LOCATION_BASED", 2),
        row(prefix + "timers.[0].timer_id", "1.5", 3),
        row(
            prefix + "timers.[0].single.departure_date_time",
            "2027-01-03T08:30:00+01:00",
            4,
        ),
        row(prefix + "profile_options.smart_charging_enabled", False, 5),
        row("timers.[0].single.departure_date_time", "2027-01-03T08:30:00", 6),
        row("consumption_values.[0].speed_threshold_index", "2.5", 7),
    ]
    forged = row(prefix + "target_soc", 90, 8)
    forged["key"] = next(iter(registry.families["eu_data_act"]["observations"]))
    result = data_act_observations({"Data": rows + [forged]}, now, registry)
    base = "data_act_indexed.profile_state_report.profiles.index_2."
    assert result[base + "profile_id"]["value"] == 17
    assert type(result[base + "profile_id"]["value"]) is int
    assert result[base + "timers.index_0.timer_id"]["value"] is None
    assert (
        result[base + "timers.index_0.single.departure_date_time"]["value"]
        == "2027-01-03T07:30:00+00:00"
    )
    assert result[base + "profile_options.smart_charging_enabled"]["value"] is False
    assert (
        result["data_act_indexed.timers.index_0.single.departure_date_time"]["value"]
        is None
    )
    assert (
        result["data_act_indexed.consumption_values.index_0.speed_threshold_index"][
            "value"
        ]
        is None
    )
    assert base + "target_soc" not in result
    assert "targetstateOfCharge" not in result
    assert all(sample["detail"] for sample in result.values())


def test_data_act_consumption_bands_use_reported_identity_not_slot():
    from custom_components.audiconnect.v3.attribute_runtime import (
        data_act_consumption_bands,
    )

    now = datetime.now(UTC)
    vehicle = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), vehicle.context
    )

    def row(slot, field, value, number, stamp=now):
        return {
            "key": f"00000000-0000-4000-8000-{number:012d}",
            "dataFieldName": f"consumption_values.[{slot}].{field}",
            "value": value,
            "timestampUtc": stamp.isoformat(),
        }

    rows = [
        row(3, "speed_threshold_index", 7, 1),
        row(3, "consumption", 12.5, 2),
        row(3, "consumption_value_type", "CONSUMPTION_VALUE_TYPE_REAL", 3),
        row(5, "speed_threshold_index", 2, 4),
        row(5, "consumption", 9.5, 5, now - timedelta(seconds=1)),
    ]

    def observe(items):
        observe_data_act(
            vehicle, profile, {"vin": VIN, "Data": items}, now, now.isoformat()
        )

    observe(rows)
    bands = data_act_consumption_bands(vehicle)
    assert set(bands) == {"7"}
    assert bands["7"]["value"] == 12.5
    assert bands["7"]["value_type"] == "CONSUMPTION_VALUE_TYPE_REAL"
    assert "unit" not in bands["7"]
    observe([row(4, "speed_threshold_index", 7, 6)])
    assert data_act_consumption_bands(vehicle) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_replaced_data_act_session_cannot_publish_or_acknowledge_old_delivery(
    fails,
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    now = datetime.now(UTC)
    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    old, new = DataActClient(None), DataActClient(None)
    old.acknowledge = Mock()
    new.acknowledge = Mock()
    auth = SimpleNamespace(data_act_client=old)
    storage = SimpleNamespace(async_save=AsyncMock())
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=auth,
        transport=None,
        storage=storage,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        notify=Mock(),
    )
    payload = {"vin": VIN, "Data": [sample("52", now.isoformat())]}
    assert observe_data_act(car, profile, payload, now, now.isoformat())
    car.readings["mileage"] = {"family": "cariad", "value": 123}

    async def replaced():
        auth.data_act_client = new
        if fails:
            raise RuntimeError("old session closed")
        return [(car, profile, payload, now, now.isoformat(), "old-delivery")]

    status._poll_data_act = replaced
    await status._collect_data_act()
    assert "stateOfCharge" not in car.readings
    assert car.readings["mileage"]["value"] == 123
    old.acknowledge.assert_not_called()
    new.acknowledge.assert_not_called()
    assert status._data_act_attempt_at is None


@pytest.mark.asyncio
async def test_replaced_data_act_session_cannot_apply_old_identity():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.audiconnect.v3.data_act import DataActClient
    from custom_components.audiconnect.v3.status_engine import StatusEngine

    car = V3Vehicle(VIN, "Audi vehicle", "", "", "BE")
    profile = DevelopmentProfile(
        CapabilityRegistry.from_json_file(catalog_path()), car.context
    )
    old, new = DataActClient(None), DataActClient(None)
    auth = SimpleNamespace(data_act_client=old)
    apply = Mock()
    status = StatusEngine(
        hass=None,
        entry=None,
        auth=auth,
        transport=None,
        storage=None,
        vehicles={VIN.lower(): car},
        profiles={VIN.lower(): profile},
        discover=None,
        known_inventory=None,
        operation_request=None,
        api_record=None,
        apply_identity=apply,
    )

    async def replaced(_vins):
        auth.data_act_client = new
        return [{"vin": VIN, "payload": {"modelName": "Audi Q8"}}]

    old.identity_rows = replaced
    assert not await status._enrich_data_act_identity(old)
    apply.assert_not_called()
    assert "eu_data_act.identity.vehicles" not in profile.job_schema


def test_indexed_dictionary_uuid_cannot_be_relabelled_or_define_slot_identity():
    from custom_components.audiconnect.v3.registry import data_act_mapping

    registry = CapabilityRegistry.from_json_file(catalog_path())
    family = registry.families["eu_data_act"]
    target_uuid = "3974d399-7d2c-35f6-b050-10cf4471980a"
    minimum_uuid = "03fc6a1a-29a9-3ec5-af18-40b4fdc4eb9b"
    for slot in (0, 3):
        prefix = f"profile_state_report.profiles.[{slot}]."
        mapping, ident = data_act_mapping(family, target_uuid, prefix + "target_soc")
        assert mapping["detail"]
        assert ident.endswith(f".index_{slot}.target_soc")
        assert data_act_mapping(family, minimum_uuid, prefix + "target_soc") == (
            None,
            None,
        )
        assert data_act_mapping(family, target_uuid, prefix + "minimum_soc") == (
            None,
            None,
        )
    unknown = "00000000-0000-4000-8000-000000000001"
    assert data_act_mapping(
        family, unknown, "profile_state_report.profiles.[1].target_soc"
    )[0]["detail"]


def test_catalog_rejects_duplicate_indexed_dictionary_uuid():
    from custom_components.audiconnect.v3.registry import RegistryError

    raw = json.loads(catalog_path().read_text())
    family = raw["api_families"]["eu_data_act"]["indexed_observations"]
    first = family["profile_state_report.profiles.[*].target_soc"]["known_keys"][0]
    family["profile_state_report.profiles.[*].minimum_soc"]["known_keys"].append(first)
    with pytest.raises(RegistryError, match="Ambiguous observation UUID"):
        CapabilityRegistry(raw)


@pytest.mark.asyncio
async def test_portal_combined_login_uses_only_reviewed_form():
    from unittest.mock import AsyncMock, MagicMock

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        CALLBACK,
        IDENTITY,
        DataActPortalLogin,
    )

    quota = MagicMock()
    login = DataActPortalLogin(
        None, "owner@example.invalid", "synthetic-password", "BE"
    )
    page = (
        '<form method="post" action="/login/authenticate">'
        '<input type="hidden" name="state" value="opaque">'
        '<input type="email" name="username">'
        '<input type="password" name="password">'
        '<input type="hidden" name="marketingConsent" value="true">'
        "</form>"
    )
    login._authorize_target = AsyncMock(
        return_value=_classic_portal_authorize(login.state)
    )
    login._request = AsyncMock(
        side_effect=[(IDENTITY + "/login", page), (PORTAL + CALLBACK, None)]
    )
    await login.authenticate(quota)
    assert login._request.await_count == 2
    login._request.assert_awaited_with(
        "POST",
        IDENTITY + "/login/authenticate",
        quota,
        {
            "state": "opaque",
            "username": "owner@example.invalid",
            "password": "synthetic-password",
        },
        IDENTITY + "/login",
    )


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.invalid/login/authenticate",
        "/signin-service/v1/consent/users/id",
        "/login/identifier",
    ],
)
def test_combined_login_rejects_unreviewed_target(target):
    from custom_components.audiconnect.v3.data_act_auth import IDENTITY, _combined_form

    form = (
        f'<form action="{target}"><input type="hidden" name="state" value="opaque">'
        '<input type="text" name="username"><input type="password" name="password"></form>'
    )
    with pytest.raises(DataActUnavailable):
        _combined_form(form, IDENTITY + "/login")


@pytest.mark.asyncio
async def test_subscription_metadata_rotates_without_native_state_change():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            {
                "items": [
                    {"Identifier": "old", "Frequency": "15mins", "Status": "EXPIRED"},
                    {"Identifier": "first", "Frequency": "15mins"},
                ]
            },
            [],
            [{"Identifier": "second", "Frequency": "15mins"}],
            [],
        ]
    )
    client._get = AsyncMock()
    assert await client.latest(VIN) is None
    assert "/first/list" in client._json.await_args.args[0]
    assert await client.latest(VIN) is None
    assert "/second/list" in client._json.await_args.args[0]
    client._get.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_subscription_and_transport_failure_are_not_missing_request():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client._json = AsyncMock(
        side_effect=[
            [
                {"Frequency": "15mins", "Identifier": "first"},
                {"Frequency": "15mins", "Identifier": "second"},
            ],
            DataActUnavailable(
                "sensitive-example", reason="portal_server_error", http_status=503
            ),
            {"Identifier": "existing"},
            [],
        ]
    )
    for reason, status in (
        ("ambiguous_subscription", None),
        ("portal_server_error", 503),
    ):
        with pytest.raises(DataActUnavailable):
            await client.latest(VIN)
        assert client.delivery_states[VIN] == "unavailable"
        assert client.failures[VIN] == {
            "stage": "metadata",
            "reason": reason,
            "http_status": status,
        }
    assert await client.latest(VIN) is None
    assert VIN not in client.failures


@pytest.mark.asyncio
async def test_active_subscription_missing_listing_retains_delivery_evidence():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    created = datetime.now(UTC)
    client._identifiers[VIN] = "existing"
    client.acknowledge(VIN, (created, "good.zip", True))
    client._json = AsyncMock(side_effect=[{"Identifier": "existing"}, None])
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert client.delivery_states[VIN] == "unavailable"
    assert (
        client.delivery_diagnostics[VIN]["portal_file_created"] == created.isoformat()
    )
    assert client.failures[VIN] == {
        "stage": "listing",
        "reason": "listing_unavailable",
        "http_status": 404,
    }


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"identifier": "legacy"}, "legacy"),
        (
            {"requests": [{"Identifier": "current", "Frequency": "15mins"}]},
            "current",
        ),
        (
            [
                {
                    "Identifier": "past",
                    "Frequency": "15mins",
                    "EndDate": "2000-01-01T00:00:00Z",
                }
            ],
            None,
        ),
        ([{"Identifier": "daily", "Frequency": "24hours"}], None),
        ([], None),
    ],
)
def test_subscription_resolution_uses_reported_expiry_and_frequency(payload, expected):
    from custom_components.audiconnect.v3.data_act import subscription_identifier

    assert subscription_identifier(payload, datetime.now(UTC)) == expected


def test_marketing_callback_never_redirects_to_unknown_destination():
    from urllib.parse import urlencode

    from custom_components.audiconnect.v3.data_act_auth import (
        IDENTITY,
        _marketing_callback,
    )

    target = IDENTITY + "/oidc/v1/oauth/client/callback"
    query = urlencode({"callback": target})
    landing = IDENTITY + "/v2/login/ui/marketing-consent?"
    assert _marketing_callback(landing + query) == target
    assert (
        _marketing_callback(IDENTITY + "/signin-service/v1/consent/users/id?" + query)
        is None
    )
    with pytest.raises(DataActUnavailable):
        _marketing_callback(landing + urlencode({"callback": "https://evil.invalid/"}))


@pytest.mark.asyncio
async def test_null_json_does_not_assert_missing_subscription():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client._get = AsyncMock(return_value=b"null")
    with pytest.raises(DataActUnavailable):
        await client.latest(VIN)
    assert client.delivery_states[VIN] == "unavailable"
    assert client.failures[VIN] == {
        "stage": "metadata",
        "reason": "invalid_schema",
        "http_status": None,
    }


@pytest.mark.asyncio
async def test_removed_subscription_retires_only_its_failed_delivery():
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.data_act import DataActClient

    client = DataActClient(None)
    client._json = AsyncMock(return_value=None)
    other = "WAUZZZ4M0MD123457"
    path = f"/proxy_api/euda-apim/datadelivery/vehicles/{VIN}/old/download"
    client._reauth_path = path
    assert await client.latest(other) is None
    assert client._reauth_path == path
    assert await client.latest(VIN) is None
    assert not client.reauth_pending


@pytest.mark.asyncio
async def test_combined_portal_login_walks_only_approved_requests():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        CALLBACK,
        IDENTITY,
        DataActPortalLogin,
    )
    from custom_components.audiconnect.v3.quota import RateLimit

    session = MagicMock()
    login = DataActPortalLogin(
        session, "owner@example.invalid", "synthetic-password", "BE"
    )

    def reply(status, *, html="", location=None, cookies=None):
        async def chunks(_size):
            yield html.encode()

        response = SimpleNamespace(
            status=status,
            headers={"Location": location} if location else {},
            cookies=cookies or {},
            content_length=len(html),
            content=SimpleNamespace(iter_chunked=chunks),
        )
        context = MagicMock()
        context.__aenter__.return_value = response
        return context

    session.request.side_effect = [
        reply(302, location=_classic_portal_authorize(login.state)),
        reply(
            200,
            html=(
                '<form action="/login/authenticate">'
                '<input type="hidden" name="state" value="opaque">'
                '<input type="text" name="username">'
                '<input type="password" name="password"></form>'
            ),
        ),
        reply(302, location=PORTAL + "/login?state=" + login.state),
        reply(302, location=PORTAL + CALLBACK),
        reply(302, cookies={"access_token": "synthetic"}),
    ]
    await login.authenticate(RateLimit())
    calls = session.request.call_args_list
    assert len(calls) == 5
    assert calls[2].args == ("POST", IDENTITY + "/login/authenticate")
    assert calls[2].kwargs["data"] == {
        "state": "opaque",
        "username": "owner@example.invalid",
        "password": "synthetic-password",
    }
    assert calls[-1].args == ("GET", PORTAL + CALLBACK)
    assert calls[-1].kwargs["headers"]["User-Agent"] == "HA_audiconnect"
    assert all(call.kwargs["allow_redirects"] is False for call in calls)
    assert all(call.kwargs["data"] is None for call in (calls[0], calls[1], *calls[3:]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (200, '{"vehicles": [{"vin": "WAUZZZ4M0MD123456"}]}', None),
        (401, "{}", "session_expired"),
        (403, "{}", "access_denied"),
        (429, "{}", "rate_limited"),
        (200, "<html>Sign in</html>", "invalid_json"),
        (200, '{"error": "anonymous"}', "invalid_schema"),
    ],
)
async def test_portal_callback_without_access_cookie_requires_protected_read(
    status, body, reason
):
    """The actual portal read, not a particular Set-Cookie header, proves access."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        CALLBACK,
        IDENTITY,
        DataActPortalLogin,
    )
    from custom_components.audiconnect.v3.quota import RateLimit

    session = MagicMock()
    quota = RateLimit()
    login = DataActPortalLogin(
        session, "owner@example.invalid", "synthetic-password", "BE"
    )

    def reply(code, *, html="", location=None):
        async def chunks(_size):
            yield html.encode()

        response = SimpleNamespace(
            status=code,
            headers={"Location": location} if location else {},
            cookies={},
            content_length=len(html),
            content=SimpleNamespace(iter_chunked=chunks),
        )
        context = MagicMock()
        context.__aenter__.return_value = response
        return context

    session.request.side_effect = [
        reply(302, location=_classic_portal_authorize(login.state)),
        reply(
            200,
            html=(
                '<form action="/login/authenticate">'
                '<input type="hidden" name="state" value="opaque">'
                '<input type="text" name="username">'
                '<input type="password" name="password"></form>'
            ),
        ),
        reply(302, location=PORTAL + "/login?state=" + login.state),
        reply(302, location=PORTAL + CALLBACK),
        # No access_token on this response; existing cookie jar remains intact.
        reply(302),
    ]
    session.get.return_value = reply(status, html=body)

    if reason is None:
        await login.authenticate(quota)
    else:
        with pytest.raises(DataActUnavailable) as exc:
            await login.authenticate(quota)
        assert type(exc.value) is DataActUnavailable
        assert exc.value.reason == reason
        if status != 200:
            assert exc.value.http_status == status

    session.get.assert_called_once_with(
        PORTAL + "/proxy_api/consent/me/vehicles?viewPosition=FRONT_LEFT",
        headers={"User-Agent": "HA_audiconnect"},
        allow_redirects=False,
    )
    assert session.request.call_count == 5
    assert session.request.call_args_list[2].args == (
        "POST",
        IDENTITY + "/login/authenticate",
    )
    assert session.request.call_args.args == ("GET", PORTAL + CALLBACK)
    assert quota.rate_limit_streak == (1 if status == 429 else 0)
    if status in (401, 429):
        assert quota.retry_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [True, False])
async def test_group_portal_start_preserves_nonce_and_auth0_state(wrapped):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from urllib.parse import urlencode

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        CALLBACK,
        GROUP_IDENTITY,
        DataActPortalLogin,
    )
    from custom_components.audiconnect.v3.quota import RateLimit

    session = MagicMock()
    login = DataActPortalLogin(session, "owner@example.invalid", "synthetic", "BE")
    authorize = (
        GROUP_IDENTITY
        + "/authorize?"
        + urlencode(
            {
                "client_id": "portal-issued-client",
                "response_type": "code",
                "redirect_uri": PORTAL + "/login",
                "state": login.state,
                "nonce": "portal-issued-nonce",
            }
        )
    )
    target = authorize
    if wrapped:
        target = (
            PORTAL
            + "/content/euda/be/en/redirect.html?"
            + urlencode({"redirect": authorize})
        )
    signin = GROUP_IDENTITY + "/u/login?state=opaque-login-state"

    def reply(status, *, html="", location=None, cookies=None):
        async def chunks(_size):
            yield html.encode()

        context = MagicMock()
        context.__aenter__.return_value = SimpleNamespace(
            status=status,
            headers={"Location": location} if location else {},
            cookies=cookies or {},
            content_length=len(html),
            content=SimpleNamespace(iter_chunked=chunks),
        )
        return context

    session.request.side_effect = [
        reply(302, location=target),
        reply(302, location=signin),
        reply(
            200,
            html=(
                '<form method="post"><input type="hidden" name="state" '
                'value="opaque-login-state"><input type="email" name="username">'
                '<input type="password" name="password">'
                '<button name="action" value="default">Continue</button></form>'
            ),
        ),
        reply(302, location=PORTAL + "/login?state=" + login.state),
        reply(302, location=PORTAL + CALLBACK),
        reply(302, cookies={"access_token": "synthetic"}),
    ]
    await login.authenticate(RateLimit())
    calls = session.request.call_args_list
    assert calls[0].args == (
        "GET",
        PORTAL + "/services/redirect/authentication?brand=AUDI&method=login",
    )
    assert calls[0].kwargs["headers"]["Referer"] == PORTAL + "/be/en/login.html"
    assert calls[1].args == ("GET", authorize)
    assert calls[3].args == ("POST", signin)
    assert calls[3].kwargs["data"] == {
        "state": "opaque-login-state",
        "action": "default",
        "username": "owner@example.invalid",
        "password": "synthetic",
    }
    assert calls[-1].args == ("GET", PORTAL + CALLBACK)
    assert all(call.kwargs["allow_redirects"] is False for call in calls)


@pytest.mark.parametrize(
    "change",
    ["foreign", "no_nonce", "foreign_callback", "wrong_brand", "wrong_path"],
)
def test_portal_start_rejects_untrusted_authorization_target(change):
    from urllib.parse import urlencode

    from custom_components.audiconnect.v3.data_act import PORTAL
    from custom_components.audiconnect.v3.data_act_auth import (
        GROUP_IDENTITY,
        _portal_target,
    )

    host = GROUP_IDENTITY
    path = "/authorize"
    params = {
        "client_id": "portal-issued-client",
        "response_type": "code",
        "redirect_uri": PORTAL + "/login",
        "state": "be__en__AUDI",
        "nonce": "portal-nonce",
    }
    if change == "foreign":
        host = "https://evil.invalid"
    elif change == "no_nonce":
        params.pop("nonce")
    elif change == "foreign_callback":
        params["redirect_uri"] = "https://evil.invalid/login"
    elif change == "wrong_brand":
        params["state"] = "be__en__VW"
    elif change == "wrong_path":
        path = "/unreviewed"
    with pytest.raises(DataActUnavailable):
        _portal_target(host + path + "?" + urlencode(params))
