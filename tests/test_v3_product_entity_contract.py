"""Canonical product identity and read-only source projection regression."""

import json
from pathlib import Path
from types import SimpleNamespace as NS

from custom_components.audiconnect.v3.product_contract import (
    product_inventory,
    projection_descriptor,
    projection_reading,
    retired_pilot_entity,
    entity_key,
    entity_projection_report,
)
from custom_components.audiconnect.v3.historical_catalog import ATTRIBUTES

ROOT = Path(__file__).resolve().parents[1]
VIN = "wauzzz4m0md123456"


def test_product_contract_covers_v2_plus_only_deliberate_extensions():
    baseline = json.loads((ROOT / "governance/V2_V3_PARITY_BASELINE.json").read_text())
    historical = {row["id"] for row in baseline["entities"]}
    inventory = product_inventory()
    assert set(inventory["entities"]) == historical | {
        "sensor.discovery_coverage",
        "sensor.last_trip",
        "button.v3_refresh_cloud",
        "switch.climate_quick_control",
        "switch.charging",
        "switch.window_heating",
        "sensor.last_trip_distance",
        "sensor.last_trip_duration",
        "sensor.last_trip_average_speed",
        "sensor.last_trip_average_fuel_consumption",
        "sensor.last_trip_average_electric_consumption",
        "sensor.last_trip_fuel_consumption",
        "sensor.last_trip_electric_consumption",
        "sensor.longterm_trip_distance",
        "sensor.longterm_trip_duration",
        "sensor.longterm_trip_average_speed",
        "sensor.longterm_trip_average_fuel_consumption",
        "sensor.longterm_trip_average_electric_consumption",
        "sensor.longterm_trip_fuel_consumption",
        "sensor.longterm_trip_electric_consumption",
        "sensor.shortterm_trip_distance",
        "sensor.shortterm_trip_duration",
        "sensor.shortterm_trip_average_speed",
        "sensor.shortterm_trip_average_fuel_consumption",
        "sensor.shortterm_trip_average_electric_consumption",
        "sensor.shortterm_trip_fuel_consumption",
        "sensor.shortterm_trip_electric_consumption",
        "sensor.last_trip_zero_emission_distance",
        "sensor.shortterm_trip_zero_emission_distance",
        "sensor.longterm_trip_zero_emission_distance",
        "sensor.trip_history",
        "sensor.integration_status",
        "sensor.data_act_status",
        "sensor.last_error",
        "binary_sensor.integration_problem",
        "binary_sensor.safelock_active",
        "sensor.charge_power_limitation_reason",
        "sensor.door_status",
        "sensor.window_status",
        "sensor.parked_in",
        "sensor.parking_address",
    }
    assert all(
        "sensor." + key not in historical for key in inventory["retired_v3_sensors"]
    )
    for key in inventory["retired_v3_sensors"]:
        assert retired_pilot_entity(VIN + "_sensor_" + key)
    assert not retired_pilot_entity(VIN + "_sensor_charging_mode")
    assert retired_pilot_entity(VIN + "_binary_sensor_charging_ready")
    assert "binary_sensor.charging_ready" not in historical
    assert (
        entity_key(VIN + "_binary_sensor_charging_ready", "example")
        == "binary_sensor.charging_ready"
    )
    assert not retired_pilot_entity(VIN + "_binary_sensor_plug_lock_state")
    for key in ("start_climate_car_settings", "stop_climate"):
        assert retired_pilot_entity(VIN + "_button_" + key)
        assert entity_key(VIN + "_button_" + key, "example") == "button." + key
    assert not retired_pilot_entity(VIN + "_button_start_charging_modern")


def test_actual_and_preferred_charging_modes_never_share_a_sensor():
    assert projection_descriptor(ATTRIBUTES["preferredChargeMode"]) is None
    descriptor = projection_descriptor(ATTRIBUTES["chargeMode"])
    car = NS(
        readings={
            "preferredChargeMode": {"value": "timer"},
            "chargeMode": {"value": "manual"},
        }
    )
    assert projection_reading(car, descriptor)[1]["value"] == "manual"
    car.readings.pop("chargeMode")
    assert projection_reading(car, descriptor)[1] is None


def test_historical_range_alias_resolves_same_identity_from_newest_capture():
    raw = ATTRIBUTES["TOTAL_RANGE"]
    assert projection_descriptor(ATTRIBUTES["range"])["id"] == raw["id"]
    car = NS(
        readings={
            "range": {"value": 600, "captured": "2026-01-01T12:00:00Z"},
            "TOTAL_RANGE": {"value": 590, "captured": "2026-01-01T11:00:00Z"},
        }
    )
    assert projection_reading(car, raw)[0] == "range"
    assert projection_reading(car, raw)[1]["value"] == 600


def test_registry_diagnostics_does_not_export_identifiers_or_values(monkeypatch):
    from homeassistant.helpers import entity_registry as er

    entries = [
        NS(
            unique_id=VIN + "_sensor_state_of_charge",
            entity_id="sensor.private_vehicle",
            domain="sensor",
            disabled_by=None,
        ),
        NS(
            unique_id=VIN + "_button_v3_climate_legacy",
            entity_id="button.private_name",
            domain="button",
            disabled_by=None,
        ),
    ]
    monkeypatch.setattr(er, "async_get", lambda _: NS())
    monkeypatch.setattr(er, "async_entries_for_config_entry", lambda *_: entries)
    engine = NS(
        projected_entities={"sensor": {entries[0].unique_id}},
        entry=NS(entry_id="secret"),
        hass=NS(data={}, states=NS(get=lambda _: NS(state="75"))),
    )
    report = entity_projection_report(engine)
    assert report["registered"] == 2 and report["projected"] == 1
    assert report["counts"] == {"projected": 1, "registered_not_projected": 1}
    data = json.dumps(report)
    for private in (VIN, "private_vehicle", "private_name", "secret", '"75"'):
        assert private not in data
    assert (
        entity_key(VIN + "_number_charge_profile_42_target_soc", "secret")
        == "number.charge_profile_{profile_id}_target_soc"
    )
    assert (
        entity_key("secret_api_requests_remaining", "secret")
        == "sensor.api_requests_remaining"
    )


def test_canonical_category_resolves_from_shared_metadata_and_product_contract():
    from custom_components.audiconnect.v3.product_contract import (
        canonical_entity_category,
    )
    from custom_components.audiconnect.v3.attribute_contracts import binary_contracts

    for key in binary_contracts():
        assert canonical_entity_category("binary_sensor." + key) is None
    for key in (
        "number.target_state_of_charge",
        "number.active_charging_profile_target_soc",
        "number.charge_profile_{profile_id}_target_soc",
        "select.charge_mode",
    ):
        assert canonical_entity_category(key) == "config"


def test_product_diagnostic_allowlist_is_explicit_and_vehicle_properties_are_not_diagnostics():
    from custom_components.audiconnect.v3.product_contract import (
        canonical_entity_category,
    )

    keys = product_inventory()["entities"]
    assert {k for k in keys if canonical_entity_category(k) == "diagnostic"} == {
        "sensor.discovery_coverage",
        "sensor.api_requests_remaining",
        "sensor.cloud_last_successful_poll",
        "sensor.vehicle_data_age",
        "sensor.vehicle_data_freshness",
        "button.v3_refresh_cloud",
        "sensor.integration_status",
        "sensor.data_act_status",
        "sensor.last_error",
        "binary_sensor.integration_problem",
        "binary_sensor.safelock_active",
        "sensor.charge_power_limitation_reason",
    }
    assert canonical_entity_category("device_tracker.position") is None
    assert canonical_entity_category("button.refresh_vehicle_data") is None


def test_every_builtin_product_identity_has_clean_functional_label():
    from custom_components.audiconnect.v3.product_contract import canonical_entity_name
    import re

    for key in product_inventory()["entities"]:
        label = canonical_entity_name(key)
        assert label, key
        assert not re.search(
            r"\(|\)|\b(cariad|mbb|compatibility|experimental|legacy|pilot|v2|v3)\b",
            label,
            re.I,
        ), (key, label)
        assert label[0].isupper(), (key, label)
    assert canonical_entity_name("sensor.last_trip") == "Last trip"
    assert (
        canonical_entity_name("sensor.next_climatisation_timer_local")
        == "Next climate timer"
    )
    assert canonical_entity_name("sensor.hybrid_range") == "Combined range"


def test_unavailable_reason_distinguishes_missing_trip_parking_and_stale_capture():
    from datetime import UTC, datetime, timedelta
    from custom_components.audiconnect.v3.product_contract import (
        entity_availability_reason,
    )
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle(VIN, "Audi", "Test", "q8", "DE")
    engine = NS(vehicles={VIN.lower(): car})

    def reason(key):
        return entity_availability_reason(
            engine, VIN + "_example", key, "projected_unavailable", True
        )

    assert reason("sensor.last_trip_distance") == "trip_snapshot_missing"
    assert reason("button.flash_lights") == "parking_position_missing"
    car.readings["chargingState"] = {
        "value": "charging",
        "status": "readable_but_stale",
        "captured": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
    }
    assert reason("sensor.charging_state") == "vehicle_capture_stale"
    car.readings["chargingState"]["status"] = "invalid_value"
    assert reason("sensor.charging_state") == "invalid_vehicle_value"


def test_product_control_descriptors_reference_reviewed_catalog():
    from custom_components.audiconnect.v3.command_payloads import CLIMATE_FIELDS
    from custom_components.audiconnect.v3.historical_catalog import ATTRIBUTES
    from custom_components.audiconnect.v3.product_contract import (
        climate_switches,
        control_buttons,
    )
    from custom_components.audiconnect.v3.registry import CapabilityRegistry
    from custom_components.audiconnect.v3.runtime import catalog_path

    registry = CapabilityRegistry.from_json_file(catalog_path())
    buttons = control_buttons()
    switches = climate_switches()
    assert len(buttons) == 9
    assert len(switches) == 6
    for key, name, icon, capability, aspect in buttons:
        assert name and icon
        assert registry.operations_for(capability, aspect)
        assert "button." + key in product_inventory()["entities"]
    for key, attribute, field in switches:
        assert attribute in ATTRIBUTES
        assert field in CLIMATE_FIELDS
        assert "switch." + key in product_inventory()["entities"]


def test_historical_aliases_are_covered_by_product_sources():
    from custom_components.audiconnect.v3.historical_catalog import ALIAS_OF, ATTRIBUTES

    for alias, canonical in ALIAS_OF.items():
        attribute = ATTRIBUTES[canonical]
        key = f"{attribute['platform']}.{attribute['entity_key']}"
        sources = product_inventory()["entities"][key]["source_attributes"]
        assert alias in sources and canonical in sources


def test_missing_entity_reason_uses_native_sources_without_private_values():
    from custom_components.audiconnect.v3.product_contract import (
        entity_availability_reason,
    )
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle(VIN, "Audi", "Test", "q8", "DE")
    engine = NS(vehicles={VIN.lower(): car})

    def reason(key):
        return entity_availability_reason(
            engine, VIN + "_example", key, "registered_not_projected", False
        )

    assert reason("sensor.shortterm_reset") == "trip_snapshot_missing"
    assert reason("sensor.remaining_charging_time") == "source_not_observed"
    car.readings["remainingClimatisationTime"] = {
        "value": None,
        "status": "invalid_value",
        "reason": "negative_duration",
    }
    assert reason("sensor.remaining_climatisation_time") == "negative_duration"


def test_alias_projection_uses_same_family_preference_as_observation_writer():
    from datetime import UTC, datetime, timedelta

    from custom_components.audiconnect.v3.registry import CapabilityRegistry
    from custom_components.audiconnect.v3.runtime import catalog_path

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    car = NS(
        readings={
            "TOTAL_RANGE": {
                "family": "eu_data_act",
                "value": 700,
                "captured": now.isoformat(),
            },
            "measuredTotalRange": {
                "family": "cariad",
                "value": 690,
                "captured": (now - timedelta(minutes=10)).isoformat(),
            },
        }
    )
    descriptor = ATTRIBUTES["TOTAL_RANGE"]
    assert projection_reading(car, descriptor, registry=registry, now=now)[0] == (
        "TOTAL_RANGE"
    )
    car.readings["measuredTotalRange"]["captured"] = (
        now - timedelta(hours=3)
    ).isoformat()
    assert projection_reading(car, descriptor, registry=registry, now=now)[0] == (
        "TOTAL_RANGE"
    )


def test_alias_projection_considers_all_cached_families_and_ignores_removed():
    from datetime import UTC, datetime, timedelta

    from custom_components.audiconnect.v3.registry import CapabilityRegistry
    from custom_components.audiconnect.v3.runtime import catalog_path

    now = datetime.now(UTC)
    registry = CapabilityRegistry.from_json_file(catalog_path())
    older = (now - timedelta(hours=2)).isoformat()
    native = {"family": "cariad", "value": 690, "captured": older}
    fallback = {"family": "eu_data_act", "value": 700, "captured": now.isoformat()}
    invalid = {
        "family": "eu_data_act",
        "value": None,
        "captured": now.isoformat(),
        "status": "invalid_value",
    }
    car = NS(
        readings={"TOTAL_RANGE": fallback, "measuredTotalRange": invalid},
        family_readings={"TOTAL_RANGE": {"cariad": native, "eu_data_act": fallback}},
    )
    # Canonical wins the equal-time alias tie within Data Act.
    descriptor = ATTRIBUTES["TOTAL_RANGE"]
    assert (
        projection_reading(car, descriptor, registry=registry, now=now)[1] == fallback
    )
    invalid["captured"] = (now + timedelta(seconds=1)).isoformat()
    assert projection_reading(car, descriptor, registry=registry, now=now)[1] == native
    car.readings.pop("TOTAL_RANGE")
    assert projection_reading(car, descriptor, registry=registry, now=now)[1] == invalid


def test_native_product_description_uses_ha_translation_and_english_fallback():
    from custom_components.audiconnect.v3.entities import _product_description

    description = _product_description("sensor.last_trip")
    assert description.name == "Last trip"
    assert description.translation_key == "v3_last_trip"
    profile = _product_description(
        "number.charge_profile_{profile_id}_target_soc", profile_id=42
    )
    assert profile.name == "Profile 42 charge target"
    assert profile.translation_key == "v3_charge_profile_target_soc"
    assert profile.translation_placeholders == {"profile_id": "42"}
    local = _product_description(
        "sensor.v3_custom_example", local=True, fallback="My field"
    )
    assert local.name == "My field"
    assert local.translation_key is None


def test_native_entity_translations_match_product_contract():
    from pathlib import Path
    from custom_components.audiconnect.v3.product_contract import (
        canonical_entity_name,
        canonical_entity_translation_key,
    )

    root = Path(__file__).parents[1] / "custom_components" / "audiconnect"
    keys = product_inventory()["entities"]
    english = json.loads((root / "strings.json").read_text())["entity"]
    for key in keys:
        platform = key.split(".")[0]
        translation = canonical_entity_translation_key(key)
        assert english[platform][translation]["name"] == canonical_entity_name(key)
    for locale in ("en", "de", "nl", "fr"):
        localized = json.loads((root / "translations" / f"{locale}.json").read_text())[
            "entity"
        ]
        for platform, descriptions in english.items():
            for translation, description in descriptions.items():
                name = localized[platform][translation]["name"]
                assert name
                assert ("{profile_id}" in name) == (
                    "{profile_id}" in description["name"]
                )


def test_product_presentation_and_categories_have_one_contract():
    from custom_components.audiconnect.v3.entities import _product_description
    from custom_components.audiconnect.v3.product_contract import (
        canonical_entity_category,
        canonical_entity_presentation,
    )

    for key in product_inventory()["entities"]:
        kwargs = {"profile_id": 42} if "{profile_id}" in key else {}
        description = _product_description(key, **kwargs)
        label, translation = canonical_entity_presentation(key)
        assert description.name == label.format(**kwargs)
        assert description.translation_key == translation
        assert description.entity_category == canonical_entity_category(key)

    car = NS(readings={"primary_engine_type": {"value": "electric"}})
    assert canonical_entity_presentation("sensor.primary_engine_range", car) == (
        "Electric range",
        "v3_electric_range",
    )


def test_parked_in_resolves_local_zone_without_network_or_new_state(monkeypatch):
    from custom_components.audiconnect.v3.entities import V3ParkedInSensor
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle(VIN, "Audi", "Test", "q8", "DE")
    entity = V3ParkedInSensor(NS(), car)
    entity.hass = NS()
    assert not entity.available
    assert entity.native_value is None
    car.position = {"latitude": 0, "longitude": 0}
    monkeypatch.setattr(
        "homeassistant.components.zone.async_active_zone",
        lambda hass, lat, lon: NS(name="Test zone"),
    )
    assert entity.available
    assert entity.native_value == "Test zone"
    assert entity.unique_id == VIN.lower() + "_sensor_parked_in"
    monkeypatch.setattr(
        "homeassistant.components.zone.async_active_zone", lambda *args: None
    )
    assert entity.native_value is None
    car.position = None
    assert entity.native_value is None


def test_timer_sensor_retains_history_but_never_displays_invalid_current_count():
    from datetime import UTC, datetime, timedelta

    from custom_components.audiconnect.v3.entities import V3ReadOnlySensor
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    coordinator = NS(engine=NS(profiles={}), last_update_success=True)
    ident = "charging_timer_enabled_count"
    sensor = V3ReadOnlySensor(coordinator, car, ATTRIBUTES[ident])
    now = datetime.now(UTC)
    known = {
        "value": 0,
        "captured": (now - timedelta(hours=2)).isoformat(),
        "family": "cariad",
        "status": "readable_but_stale",
    }
    car.readings[ident] = known
    assert sensor.available and sensor.native_value == 0
    car.readings[ident] = {
        "value": None,
        "captured": now.isoformat(),
        "family": "cariad",
        "status": "invalid_value",
        "reason": "conflicting_source_values",
        "last_known": known,
    }
    assert not sensor.available
    assert sensor.native_value is None
    attrs = sensor.extra_state_attributes
    assert attrs["last_known_state"] == 0
    assert attrs["last_known_captured"] == known["captured"]
    assert attrs["vehicle_captured"] == now.isoformat()
    assert attrs["vehicle_freshness"] == "unknown"


def test_combustion_range_uses_newer_explicit_fuel_range_not_hybrid_range():
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    old = (now - timedelta(hours=1)).isoformat()
    car = NS(
        car_type="combustion",
        readings={
            "primary_engine_type": {"value": "gasoline", "status": "verified"},
            "TOTAL_RANGE": {"value": 0, "captured": old},
            "measuredFuelRange": {"value": 610, "captured": now.isoformat()},
        },
    )
    descriptor = ATTRIBUTES["TOTAL_RANGE"]
    assert projection_reading(car, descriptor, now=now)[0] == "measuredFuelRange"
    assert projection_reading(car, descriptor, now=now)[1]["value"] == 610
    car.car_type = "phev"
    assert projection_reading(car, descriptor, now=now)[0] == "TOTAL_RANGE"
    car.car_type = "combustion"
    car.readings["secondary_engine_type"] = {"value": "lpg", "status": "verified"}
    assert projection_reading(car, descriptor, now=now)[0] == "TOTAL_RANGE"


def test_remaining_charging_time_uses_reviewed_minute_unit():
    from custom_components.audiconnect.v3.entities import V3ReadOnlySensor
    from custom_components.audiconnect.v3.vehicle import V3Vehicle

    car = V3Vehicle(VIN, "Audi", "Q8", "q8", "DE")
    coordinator = NS(engine=NS(profiles={}), last_update_success=True)
    sensor = V3ReadOnlySensor(coordinator, car, ATTRIBUTES["remainingChargingTime"])
    assert sensor.native_unit_of_measurement == "min"


def test_newer_battery_range_is_total_only_for_confirmed_bev():
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    old = (now - timedelta(hours=1)).isoformat()
    car = NS(
        car_type="electric",
        readings={
            "primary_engine_type": {"value": "electric", "status": "verified"},
            "TOTAL_RANGE": {"value": 182, "captured": old},
            "primaryEngineRange": {"value": 182, "captured": old},
            "batteryElectricRange": {"value": 291, "captured": now.isoformat()},
        },
    )
    total = ATTRIBUTES["TOTAL_RANGE"]
    assert projection_reading(car, total, now=now)[0] == "batteryElectricRange"
    assert projection_reading(car, total, now=now)[1]["value"] == 291
    car.car_type = "phev"
    assert projection_reading(car, total, now=now)[1]["value"] == 182
    car.car_type = None
    assert projection_reading(car, total, now=now)[1]["value"] == 182
