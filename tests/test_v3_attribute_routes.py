"""Per-vehicle read-only alternate route selection requires evidence."""

from __future__ import annotations
import pytest
from custom_components.audiconnect.v3.attribute_routes import (
    read_variants,
    get_read_variant,
    read_activation_block_reason,
    validate_custom_read_route,
)


def test_read_attribute_has_shared_and_targeted_variants():
    choices = read_variants("stateOfCharge", {})
    assert {r["id"] for r in choices} == {
        "cariad.selectivestatus.batch",
        "cariad.selectivestatus.targeted",
        "mbb.charger.readonly",
    }
    assert choices[1]["path"].endswith("jobs=charging")
    assert (
        get_read_variant("stateOfCharge", choices[0]["id"], {})["kind"]
        == "shared_batch"
    )


@pytest.mark.parametrize(
    "path",
    [
        "https://example.com/{VIN}",
        "/vehicle/v1/vehicles/X/fake",
        "/vehicle/v1/vehicles/{VIN}/../x",
        "/vehicle/v1/vehicles/{VIN}/selectivestatus?jobs={EVIL}",
        "/vehicle/v1/vehicles/{VIN}/%2e%2e/abc",
    ],
)
def test_reject_unsafe_custom_paths(path):
    with pytest.raises(ValueError):
        validate_custom_read_route(
            {
                "id": "user.read.my_route",
                "attribute": "stateOfCharge",
                "family": "cariad",
                "method": "GET",
                "path": path,
                "response_path": "charging.batteryStatus.value.currentSOC_pct",
            }
        )


def test_safe_new_mapping_can_be_added_without_updating_python_implementation():
    data = {
        "id": "user.read.my_route",
        "attribute": "stateOfCharge",
        "family": "cariad",
        "method": "GET",
        "path": "/vehicle/v1/vehicles/{VIN}/selectivestatus?jobs=charging",
        "response_path": "charging.batteryStatus.value.currentSOC_pct",
    }
    validated = validate_custom_read_route(data)
    assert validated == data
    choices = read_variants("stateOfCharge", {data["id"]: validated})
    assert len(choices) == 4
    assert choices[-1]["response_paths"] == [data["response_path"]]


@pytest.mark.parametrize(
    ("family", "auth", "legacy_cariad", "outcome", "last_known", "allowed"),
    [
        ("cariad", "auth0", False, "verified", False, True),
        ("cariad", "auth0", False, "readable_but_stale", False, False),
        ("cariad", "auth0", False, "readable_but_stale", True, True),
        ("cariad", "auth0", False, "not_tested", True, False),
        ("cariad", "auth0", False, None, False, False),
        ("mbb", "legacy", False, "readable_but_stale", False, True),
        ("mbb", "legacy", False, "invalid_value", False, False),
        ("mbb", "auth0", False, "verified", False, False),
        ("cariad", "legacy", False, "verified", False, False),
        ("cariad", "legacy", True, "verified", False, True),
    ],
)
def test_read_activation_uses_one_vehicle_and_evidence_policy(
    family, auth, legacy_cariad, outcome, last_known, allowed
):
    route = {"family": family, "allow_last_known": last_known}
    reason = read_activation_block_reason(route, outcome, auth, legacy_cariad)
    assert (reason is None) is allowed
