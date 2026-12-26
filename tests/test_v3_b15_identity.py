from types import SimpleNamespace as NS

import pytest
from custom_components.audiconnect.v3.vehicle import V3Vehicle
from custom_components.audiconnect.v3.identity_cache import (
    capture_identity,
    apply_cached_identity,
)
from custom_components.audiconnect.v3.command_policy import eligible_operation


def test_cached_identity_is_private_last_known_not_new_drivetrain():
    car = V3Vehicle(
        "wauzzz4m0md123456",
        "Audi Q8",
        "Audi Q8",
        "q8",
        "DE",
        model_year="2022",
        model_source="audi_long_name",
        car_type="phev",
        identity_observed_at="2026-11-12T14:00:00+00:00",
    )
    row = capture_identity(car)
    new = V3Vehicle(car.vin, "Audi vehicle", "", "", "DE")
    apply_cached_identity(new, row)
    assert new.model == "Audi Q8" and new.model_year == "2022" and new.identity_restored
    assert new.car_type == "" and not capture_identity(new)
    other = V3Vehicle(car.vin, "Audi vehicle", "", "", "BE")
    apply_cached_identity(other, row)
    assert not other.model


def test_cached_identity_cannot_authorize_remote_engine():
    car = V3Vehicle(
        "wauzzz4m0md123456",
        "Audi A4",
        "Audi A4",
        "a4",
        "DE",
        car_type="combustion",
        identity_restored=True,
    )
    car.advertised_capabilities.add("remoteEngineStart")
    assert (
        eligible_operation(
            car, NS(uses_auth0=True, service=NS(_spin="1234")), "remote", "engine_start"
        )
        is None
    )


@pytest.mark.parametrize(
    "label", ["Audi", "Audi vehicle", "unknown", "WAUZZZ4M0MD123456"]
)
def test_cached_identity_rejects_labels_invalid_for_live_inventory(label):
    from custom_components.audiconnect.v3.identity_cache import validate_identity

    vin = "WAUZZZ4M0MD123456"
    row = {
        "model": label,
        "source": "audi_long_name",
        "region": "DE",
        "observed_at": "2026-11-12T14:00:00+00:00",
    }
    assert not validate_identity(row, "DE", vin)
    assert not V3Vehicle.from_graphql(
        {"vin": vin, "vehicle": {"media": {"longName": label}}}, "DE"
    ).model


def test_cached_identity_fills_only_missing_fields_of_matching_model():
    from custom_components.audiconnect.v3.transport import GARAGE_OPERATION

    vin = "WAUZZZ4M0MD123456"
    row = {
        "model": "Audi Q8",
        "source": "audi_long_name",
        "region": "DE",
        "observed_at": "2026-11-12T14:00:00+00:00",
        "year": "2022",
        "year_operation": GARAGE_OPERATION,
    }
    fresh = V3Vehicle(vin, "Audi Q8", "Audi Q8", "q8", "DE")
    apply_cached_identity(fresh, row)
    assert fresh.model_year == "2022" and fresh.year_operation == GARAGE_OPERATION
    assert not fresh.identity_restored and fresh.identity_observed_at is None
    fresh.model_year = "2025"
    apply_cached_identity(fresh, row)
    assert fresh.model_year == "2025"
    conflicting = V3Vehicle(vin, "Audi Q5", "Audi Q5", "q5", "DE")
    apply_cached_identity(conflicting, row)
    assert not conflicting.model_year


def test_malformed_retained_identity_operation_does_not_break_restore():
    from custom_components.audiconnect.v3.identity_cache import validate_identity
    from custom_components.audiconnect.v3.transport import INVENTORY_OPERATION

    row = {
        "model": "Audi Q8",
        "source": "audi_long_name",
        "region": "DE",
        "observed_at": "2026-11-12T14:00:00+00:00",
        "year": "2022",
        "operation": [],
        "year_operation": {},
    }
    result = validate_identity(row, "DE")
    assert result["operation"] == INVENTORY_OPERATION
    assert result["year_operation"] == INVENTORY_OPERATION


def test_legacy_year_provenance_is_not_invented():
    from custom_components.audiconnect.v3.identity_cache import validate_identity

    row = {
        "model": "Audi Q8",
        "source": "audi_long_name",
        "region": "DE",
        "observed_at": "2026-11-12T14:00:00+00:00",
        "year": "2022",
    }
    assert "year_observed_at" not in validate_identity(row, "DE")
    row["year_observed_at"] = "2026-11-13T14:00:00"
    assert "year_observed_at" not in validate_identity(row, "DE")


def test_native_year_survives_optional_model_withdrawal_and_restore():
    from custom_components.audiconnect.v3.data_act import IDENTITY_OPERATION
    from custom_components.audiconnect.v3.identity_cache import (
        validate_identity,
        withdraw_optional_identity,
        without_optional_identity,
    )
    from custom_components.audiconnect.v3.transport import INVENTORY_OPERATION

    stamp = "2026-11-28T12:00:00+00:00"
    car = V3Vehicle(
        "WAUZZZ4M0MD123456",
        "Audi Q8",
        "Audi Q8",
        "q8",
        "DE",
        model_year="2022",
        model_source="eu_data_act_modelName",
        identity_operation=IDENTITY_OPERATION,
        identity_observed_at=stamp,
        year_operation=INVENTORY_OPERATION,
        year_observed_at=stamp,
    )
    profile = NS(manufacturer_identity=capture_identity(car))
    profile.rebind_context = lambda context: None
    retained = without_optional_identity(profile.manufacturer_identity)
    assert retained["year"] == "2022"
    assert retained["year_operation"] == INVENTORY_OPERATION
    assert not retained["model"]
    assert withdraw_optional_identity(car, profile)
    assert not car.model and car.model_year == "2022"
    assert profile.manufacturer_identity == retained == capture_identity(car)
    restored = V3Vehicle(car.vin, "Audi vehicle", "", "", "DE")
    apply_cached_identity(restored, validate_identity(retained, "DE", car.vin))
    assert restored.model_year == "2022"
    assert restored.year_operation == INVENTORY_OPERATION
    assert restored.year_observed_at == stamp
    assert not restored.model and not restored.identity_restored
    assert not restored.car_type
    assert without_optional_identity(retained) == retained
    assert not without_optional_identity(
        {**retained, "year_operation": IDENTITY_OPERATION}
    )


@pytest.mark.parametrize("operation", [None, "unknown", "graphql.vehicle.images"])
def test_year_only_cache_requires_explicit_provenance(operation):
    from custom_components.audiconnect.v3.identity_cache import validate_identity

    assert not validate_identity(
        {
            "region": "DE",
            "year": "2022",
            "year_operation": operation,
            "year_observed_at": "2026-11-28T12:00:00+00:00",
        },
        "DE",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("already_loaded", [False, True])
async def test_partial_native_inventory_persists_year_with_restored_model(
    already_loaded,
):
    from unittest.mock import AsyncMock

    from custom_components.audiconnect.v3.development_profiles import DevelopmentProfile
    from custom_components.audiconnect.v3.engine import V3Engine
    from custom_components.audiconnect.v3.registry import CapabilityRegistry
    from custom_components.audiconnect.v3.runtime import catalog_path
    from custom_components.audiconnect.v3.transport import INVENTORY_OPERATION

    vin = "WAUZZZ4M0MD123456"
    key = vin.lower()
    stamp = "2026-11-12T14:00:00+00:00"
    original = V3Vehicle(
        vin,
        "Audi Q8",
        "Audi Q8",
        "q8",
        "DE",
        model_source="audi_long_name",
        identity_operation=INVENTORY_OPERATION,
        identity_observed_at=stamp,
    )
    saved = capture_identity(original)
    catalog = CapabilityRegistry.from_json_file(catalog_path())

    async def load_profiles(registry, contexts):
        profiles = {
            key: DevelopmentProfile(registry, context)
            for key, context in contexts.items()
        }
        profiles[key].manufacturer_identity = saved.copy()
        return profiles

    storage = NS(
        async_identity=AsyncMock(return_value=saved.copy()),
        async_load=load_profiles,
        async_save=AsyncMock(),
    )
    transport = NS(
        discover_vehicles=AsyncMock(
            return_value=[{"vin": vin, "vehicle": {"core": {"modelYear": 2022}}}]
        )
    )
    engine = V3Engine(
        None,
        NS(entry_id="identity-test", data={}, options={}),
        catalog,
        auth=NS(country="DE", uses_auth0=True),
        transport=transport,
        storage=storage,
    )
    if already_loaded:
        car = V3Vehicle(vin, "Audi vehicle", "", "", "DE")
        apply_cached_identity(car, saved)
        engine.vehicles[key] = car
        engine.profiles.update(await load_profiles(catalog, {key: car.context}))
    await engine.discover()
    car = engine.vehicles[key]
    identity = engine.profiles[key].manufacturer_identity
    assert car.model == "Audi Q8" and car.identity_restored
    assert car.identity_observed_at == stamp == identity["observed_at"]
    assert car.model_year == "2022" == identity["year"]
    assert identity["year_operation"] == INVENTORY_OPERATION
    assert identity["year_observed_at"] == car.year_observed_at
    assert identity["year_observed_at"] != stamp
    storage.async_save.assert_awaited_once()
    restored = V3Vehicle(vin, "Audi vehicle", "", "", "DE")
    apply_cached_identity(restored, identity)
    assert restored.model_year == "2022"
    assert restored.identity_restored and restored.identity_observed_at == stamp
    assert not restored.car_type
    transport.discover_vehicles.return_value = [{"vin": vin}]
    storage.async_save.reset_mock()
    await engine.discover()
    storage.async_save.assert_not_awaited()
    assert engine.profiles[key].manufacturer_identity == identity


def test_model_sensor_preserves_year_without_inventing_model():
    from custom_components.audiconnect.v3.entities import V3ModelSensor
    from custom_components.audiconnect.v3.transport import INVENTORY_OPERATION

    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi vehicle", "", "", "DE")
    sensor = V3ModelSensor(NS(async_add_listener=lambda cb: None), car)
    assert not sensor.available and sensor.native_value is None
    car.model_year = "2022"
    car.year_operation = INVENTORY_OPERATION
    car.year_observed_at = "2026-11-28T12:00:00+00:00"
    assert sensor.available and sensor.native_value is None
    attributes = sensor.extra_state_attributes
    assert attributes["model_year"] == "2022"
    assert attributes["year_operation"] == INVENTORY_OPERATION
    assert attributes["year_observed_at"] == car.year_observed_at
    assert attributes["presentation_source"] is None
    assert sensor.device_info.get("model") is None
    car.inventory_present = False
    assert not sensor.available
