"""Workbench must not mislabel MBB evidence as CARIAD."""

from custom_components.audiconnect.v3.capability_status import build_status_report
from custom_components.audiconnect.v3.development_profiles import DevelopmentProfile
from custom_components.audiconnect.v3.registry import CapabilityRegistry
from custom_components.audiconnect.v3.runtime import catalog_path
from custom_components.audiconnect.v3.vehicle import V3Vehicle


def test_mbb_legacy_reading_has_correct_family_and_vehicle_scope():
    model = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle(
        vin="WAUZZZ4M0MD123456",
        name="Audi",
        model="A4",
        model_family="",
        country="DE",
        auth_family="legacy",
    )
    profile = DevelopmentProfile(model, car.context)
    profile.attribute_evidence["stateOfCharge"] = {
        "status": "readable_but_stale",
        "source": "mbb.legacy",
        "path": "charger.status.batteryStatusData.stateOfCharge.content",
        "job": "charging",
        "timestamp_present": False,
    }
    report = build_status_report(car, profile)
    rows = [
        r
        for r in report["rows"]
        if r.get("attribute") == "stateOfCharge"
        and r.get("source") == "v3_historical_evidence"
    ]
    assert len(rows) == 1
    assert rows[0]["api_family"] == "mbb"
    assert rows[0]["status"] == "not_observed"
    assert not rows[0]["selected"]


def test_manual_family_is_visible_but_not_a_vehicle_data_source():
    model = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi", "Q8", "", "DE")
    profile = DevelopmentProfile(model, car.context)
    report = build_status_report(car, profile)
    family = next(
        item for item in report["family_discovery"] if item["id"] == "ownersmanual"
    )
    assert family["read_scan"] is True
    assert family["operations"] == 1
    assert family["tested_operations"] == 0
    assert family["observations"] == []
    operation = next(
        item
        for item in report["operations"]
        if item["operation"] == "ownersmanual.session.entry"
    )
    assert operation["applicability"] == "applicable"
    assert not operation["active"]


def test_discovery_eligibility_matches_reviewed_read_plan():
    model = CapabilityRegistry.from_json_file(catalog_path())
    car = V3Vehicle("WAUZZZ4M0MD123456", "Audi", "Q8", "", "DE")
    profile = DevelopmentProfile(model, car.context)
    report = build_status_report(car, profile)
    operations = {item["operation"]: item for item in report["operations"]}
    for ident in (
        "cariad.status.batteryHealthState",
        "cariad.status.chargingTimers",
        "cariad.status.climatisationTimers",
        "graphql.inventory.images",
        "ownersmanual.session.entry",
    ):
        assert operations[ident]["discovery_testable"]
    assert operations["ownersmanual.session.entry"]["capabilities"] == [
        "vehicle_identity"
    ]
    assert not operations["graphql.inventory.webOrdered"]["discovery_testable"]
    assert not operations["cariad.charging.stop"]["discovery_testable"]
