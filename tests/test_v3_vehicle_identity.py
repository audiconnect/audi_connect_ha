"""Manufacturer model and powertrain are different evidence, never nickname guesses."""

from datetime import UTC, datetime
from types import SimpleNamespace as NS
import pytest
from custom_components.audiconnect.v3.vehicle import (
    V3Vehicle,
    powertrain_identity,
    normalize_powertrain,
)
from custom_components.audiconnect.v3.trips import observe_cariad_trip
from custom_components.audiconnect.v3.derived_values import observe_derived
from custom_components.audiconnect.v3.attribute_runtime import _accept_observation
from custom_components.audiconnect.v3.entities import V3ReadOnlySensor
from custom_components.audiconnect.v3.historical_catalog import ATTRIBUTES
from custom_components.audiconnect.v3.ha_platforms import setup

VIN = "WAUZZZ4M0MD123456"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("PHEV", "phev"),
        ("hybrid", "hybrid"),
        ("BEV", "electric"),
        ("gasoline", "combustion"),
        ("diesel", "combustion"),
        ("invalid", None),
        (True, None),
        ("Q8", None),
    ],
)
def test_explicit_powertrain_enums(raw, expected):
    assert normalize_powertrain(raw) == expected


def test_trip_and_measurements_classify_without_inventing_a_model():
    car = V3Vehicle.from_graphql(
        {"vin": VIN, "nickname": "Q8", "vehicle": {"media": None}}, "DE"
    )
    now = datetime.now(UTC)
    observe_cariad_trip(
        car,
        "cariad.mobility.status.lastTrip",
        {
            "data": {
                "tripEndTimestamp": now.isoformat(),
                "vehicleType": "hybrid",
                "tripType": "shortTerm",
                "mileage_km": 16,
            }
        },
    )
    assert car.model == "" and car.model_family == ""
    assert powertrain_identity(car) == {
        "value": "hybrid",
        "sources": {"last_trip": "hybrid"},
        "conflict": False,
    }
    observe_derived(
        car,
        NS(),
        {
            "measurements": {
                "fuelLevelStatus": {
                    "value": {
                        "carCapturedTimestamp": now.isoformat(),
                        "carType": "hybrid",
                        "primaryEngineType": "gasoline",
                        "secondaryEngineType": "electric",
                    }
                }
            }
        },
        now,
        _accept_observation,
    )
    identity = powertrain_identity(car)
    assert identity["sources"]["fuel_level_status"] == "hybrid"
    assert identity["sources"]["engine_roles"] == "hybrid"
    assert car.readings["primary_engine_type"]["value"] == "gasoline"
    assert car.readings["secondary_engine_type"]["value"] == "electric"
    offered = []
    engine = NS(vehicles={VIN.lower(): car}, profiles={})
    co = NS(engine=engine, async_add_listener=lambda cb: None)
    entry = NS(
        entry_id="entry",
        runtime_data=NS(v3=engine, coordinator=co),
        async_on_unload=lambda cb: None,
    )
    setup("sensor", entry, offered.extend)
    matches = [e for e in offered if e.unique_id == VIN.lower() + "_sensor_car_type"]
    assert (
        len(matches) == 1
        and matches[0].native_value == "hybrid"
        and matches[0].available
    )


def test_specific_inventory_phev_is_consistent_with_generic_hybrid_and_conflict_is_unknown():
    car = V3Vehicle(VIN, "Audi", "Audi Q8", "q8", "DE", car_type="phev")
    car.readings["carType"] = {"value": "hybrid", "status": "verified"}
    assert powertrain_identity(car)["value"] == "phev"
    car.readings["carType"]["value"] = "electric"
    assert powertrain_identity(car)["conflict"]
    assert powertrain_identity(car)["value"] is None
    sensor = V3ReadOnlySensor(
        NS(async_add_listener=lambda cb: None), car, ATTRIBUTES["carType"]
    )
    assert sensor.native_value is None and not sensor.available


def test_incomplete_identity_retries_are_bounded():
    from custom_components.audiconnect.v3.status_engine import identity_refresh_due

    incomplete = V3Vehicle(
        VIN, "Audi", "", "", "DE", car_type="phev", model_year="2024"
    )
    complete = V3Vehicle(
        VIN, "Audi", "Q8 TFSI e", "q8", "DE", car_type="phev", model_year="2024"
    )
    complete.image_url = "https://mediaservice.audi.com/render/example.png"
    vehicles = {"a": incomplete, "b": complete}
    assert not identity_refresh_due(vehicles, 3599)
    assert identity_refresh_due(vehicles, 3600)
    assert identity_refresh_due(vehicles, 3600)
    incomplete.inventory_present = False
    assert not identity_refresh_due(vehicles, 1800)
    assert identity_refresh_due(vehicles, 86400)


def test_oem_render_selection_only_accepts_public_audi_cdn():
    from custom_components.audiconnect.v3.vehicle import select_vehicle_image

    good = "https://mediaservice.audi.com/render/example.png"
    assert (
        select_vehicle_image(
            {
                "renderPictures": [
                    {
                        "mediaType": "MS_MYP3",
                        "url": "https://other.example/vehicle.png",
                    },
                    {
                        "mediaType": "MS_MYP3",
                        "url": "https://mediaservice.audi.com/render?token=private",
                    },
                    {
                        "mediaType": "MS_MYP3",
                        "url": "https://mediaservice.audi.com/" + VIN,
                    },
                    {"mediaType": "MS_MYP3", "url": good},
                ]
            },
            VIN,
        )
        == good
    )
    assert (
        select_vehicle_image(
            {
                "renderPictures": [
                    {
                        "mediaType": "MS_MYP3",
                        "url": "http://mediaservice.audi.com/render.png",
                    }
                ]
            },
            VIN,
        )
        is None
    )


def test_render_selection_prefers_large_side_over_icon():
    from custom_components.audiconnect.v3.vehicle import select_vehicle_image

    side = "https://mediaservice.audi.com/render/side.png"
    assert (
        select_vehicle_image(
            {
                "renderPictures": [
                    {
                        "mediaType": "MS_MYP3",
                        "url": "https://mediaservice.audi.com/render/icon.png",
                    },
                    {"mediaType": "MYAPN8NB", "url": side},
                ]
            },
            VIN,
        )
        == side
    )


@pytest.mark.parametrize(
    "nested_vin,accepted",
    [
        (VIN, True),
        (VIN.lower(), True),
        (None, True),
        ("WAUZZZ4M0MD654321", False),
        ("", False),
        (17, False),
    ],
)
def test_graphql_nested_vin_binds_identity_and_media(nested_vin, accepted):
    from custom_components.audiconnect.v3.transport import (
        V3Response,
        selected_identity_response,
    )
    from custom_components.audiconnect.v3.vehicle import select_vehicle_image

    url = "https://mediaservice.audi.com/render/example.png"
    row = {
        "vin": VIN,
        "nickname": "Local car",
        "vehicle": {
            "core": {"vin": nested_vin, "modelYear": 2025},
            "media": {"longName": "Audi Q8"},
            "classification": {"driveTrain": "PHEV"},
            "renderPictures": [{"mediaType": "MYAPN8NB", "url": url}],
        },
    }
    car = V3Vehicle.from_graphql(row, "DE")
    assert car.vin == VIN
    assert car.name == "Local car"
    assert car.inventory_present
    assert car.model == ("Audi Q8" if accepted else "")
    assert car.model_year == ("2025" if accepted else "")
    assert car.car_type == ("phev" if accepted else "")
    assert select_vehicle_image(row["vehicle"], VIN) == (url if accepted else None)
    response = V3Response(200, {"data": {"userVehicles": [row]}}, datetime.now(UTC))
    selected = selected_identity_response(response, VIN)
    vehicle = selected.data["data"]["userVehicles"][0]["vehicle"]
    if accepted:
        assert vehicle["core"] == {"modelYear": 2025}
    else:
        assert vehicle is None


@pytest.mark.parametrize(
    "url,duplicate,expected",
    [
        ("https://mediaservice.audi.com/render/example.png", False, True),
        ("https://example.com/render.png", False, False),
        ("https://mediaservice.audi.com/render/example.png", True, False),
    ],
)
def test_reviewed_image_candidate_is_scoped_and_preserves_identity(
    url, duplicate, expected
):
    from custom_components.audiconnect.v3.engine import V3Engine
    from custom_components.audiconnect.v3.transport import V3Response
    from custom_components.audiconnect.v3.identity_cache import capture_identity

    car = V3Vehicle.from_graphql(
        {
            "vin": VIN,
            "vehicle": {"media": {"longName": "Audi Q8"}, "core": {"modelYear": 2025}},
        },
        "DE",
    )
    now = datetime.now(UTC)
    car.identity_observed_at = now.isoformat()
    car.identity_operation = "graphql.inventory.vehicleList"
    car.identity_restored = True
    profile = NS(manufacturer_identity=capture_identity(car, retain_model=True))
    before = (
        car.model,
        car.model_year,
        car.identity_observed_at,
        car.identity_restored,
        car.context,
    )
    row = {
        "vin": VIN,
        "vehicle": {"renderPictures": [{"mediaType": "MYAPN8NB", "url": url}]},
    }
    reply = V3Response(
        200, {"data": {"userVehicles": [row, row] if duplicate else [row]}}, now
    )
    selected, candidate = V3Engine._identity_candidate(
        reply, car, "graphql.inventory.images"
    )
    assert url not in str(selected.data)
    assert (
        V3Engine._apply_identity_candidate(
            None, car, profile, candidate, "graphql.inventory.images", now
        )
        is expected
    )
    assert (
        car.model,
        car.model_year,
        car.identity_observed_at,
        car.identity_restored,
        car.context,
    ) == before
    assert car.image_url == (url if expected else None)
    assert profile.manufacturer_identity.get("image_url") == (url if expected else None)
