"""Workbench contract through the native HA dispatcher, not source text."""

from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from homeassistant.auth.models import User
from homeassistant.auth.permissions import PermissionLookup
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.audiconnect.v3 import dashboard
from custom_components.audiconnect.v3.transport import V3Response
from test_v3_clean_runtime import VIN, engine_for, status


async def test_read_mapping_lifecycle_and_permissions(ha_contract, monkeypatch):
    """Discover, save, test, activate and disable through the public API."""
    engine, transport, _ = engine_for(
        status(),
        status(value="heating"),
        V3Response(202, {}, datetime.now(UTC)),
        V3Response(503, {}, datetime.now(UTC)),
    )
    await engine.poll()
    hass, connect = ha_contract
    entry = NS(
        domain="audiconnect",
        options={"runtime_version": "v3_climate", "v3_development_workbench": True},
        state=ConfigEntryState.LOADED,
        runtime_data=NS(v3=engine),
    )
    hass.config_entries = NS(
        async_get_entry=lambda ident: entry if ident == "account" else None
    )
    hass.http = NS(async_register_static_paths=AsyncMock())
    monkeypatch.setattr(dashboard.panel_custom, "async_register_panel", AsyncMock())
    lookup = PermissionLookup(
        entity_registry=er.async_get(hass), device_registry=dr.async_get(hass)
    )
    resident = User(name="Resident", perm_lookup=lookup, is_active=True)
    owner = User(name="Owner", perm_lookup=lookup, is_active=True, is_owner=True)
    await dashboard.async_setup_vehicle_dashboard(hass)
    connection, send = connect(resident)
    attribute = "climatisationState"
    operation = "user.read.climate"
    definition = {
        "id": operation,
        "attribute": attribute,
        "family": "cariad",
        "method": "GET",
        "path": "/vehicle/v1/vehicles/{VIN}/selectivestatus?jobs=climatisation",
        "response_path": "climatisation.climatisationStatus.value.climatisationState",
    }

    async def request(command, **fields):
        return await send(
            "audiconnect/v3/" + command, entry_id="account", vin=VIN, **fields
        )

    async def read_routes():
        response = await request("attribute_routes", attribute=attribute)
        assert response["success"]
        return response["result"]

    async def change(action, **fields):
        return await request(action, attribute=attribute, **fields)

    before = len(transport.calls)
    denied_requests = (
        ("attribute_routes", {"attribute": attribute}),
        ("attribute_add", {"definition": definition}),
        *(
            (action, {"attribute": attribute, "operation": operation})
            for action in ("attribute_test", "attribute_save", "attribute_activate")
        ),
        ("attribute_disable", {"attribute": attribute}),
        ("control_routes", {"capability": "climate", "action": "start"}),
        (
            "control_test",
            {
                "capability": "climate",
                "action": "start",
                "operation": "cariad.climate.start.stored",
                "approval": "non_spin",
            },
        ),
        ("control_disable", {"capability": "climate", "action": "start"}),
    )
    for action, fields in denied_requests:
        denied = await request(action, **fields)
        assert not denied["success"] and denied["error"]["code"] == "unauthorized"
    assert len(transport.calls) == before

    connection.user = owner
    initial = await read_routes()
    control = {"capability": "climate", "action": "start"}
    control_operation = "cariad.climate.start.stored"

    async def control_route():
        result = await request("control_routes", **control)
        assert result["success"]
        return next(
            r for r in result["result"]["routes"] if r["id"] == control_operation
        )

    async def select_control():
        return await request(
            "select", capability="climate", aspect="start", operation=control_operation
        )

    route = await control_route()
    assert not route["activation_allowed"] and route["activation_reason"]
    assert not (await select_control())["success"]
    for approval, expected_error in (
        ({}, "invalid_format"),
        ({"approval": "spin"}, "v3_control_test_failed"),
        ({"approval": ""}, "invalid_format"),
    ):
        denied = await request(
            "control_test",
            **control,
            operation="cariad.climate.start.stored",
            **approval,
        )
        assert not denied["success"] and denied["error"]["code"] == expected_error
    # The protected group is independently checked, not inferred from the UI.
    for approval in ("non_spin", "spin"):
        denied = await request(
            "control_test",
            capability="access",
            action="unlock",
            operation="cariad.access.unlock",
            approval=approval,
        )
        assert not denied["success"]
    obsolete = await request("test", **control, operation=control_operation)
    assert not obsolete["success"] and obsolete["error"]["code"] == "unknown_command"
    assert len(transport.calls) == before
    disabled = await request("control_disable", **control)
    assert disabled["success"] and disabled["result"]["disabled"]
    enabled = await request("control_disable", **control, disabled=False)
    assert enabled["success"] and not enabled["result"]["disabled"]
    for state, enabled, runtime in (
        (ConfigEntryState.NOT_LOADED, True, "v3_climate"),
        (ConfigEntryState.LOADED, False, "v3_climate"),
        (ConfigEntryState.LOADED, True, "v2"),
    ):
        entry.state = state
        entry.options.update(runtime_version=runtime, v3_development_workbench=enabled)
        denied = await change("attribute_routes")
        assert not denied["success"]
    entry.state = ConfigEntryState.LOADED
    entry.options.update(runtime_version="v3_climate", v3_development_workbench=True)
    unsafe = await request("attribute_add", definition={**definition, "method": "POST"})
    assert not unsafe["success"]
    added = await request("attribute_add", definition=definition)
    assert added["success"] and added["result"]["activated"] is False
    saved = await change("attribute_save", operation=operation)
    assert saved["success"] and saved["result"]["activated"] is False
    routes = await read_routes()
    assert routes["draft"] == operation and routes["active"] == initial["active"]
    assert not next(r for r in routes["routes"] if r["id"] == operation)[
        "activation_allowed"
    ]
    denied = await change("attribute_activate", operation=operation)
    assert not denied["success"]
    assert len(transport.calls) == before

    tested = await change("attribute_test", operation=operation)
    assert tested["success"] and tested["result"]["result"] == "verified"
    assert tested["result"]["value"] == "heating"
    assert engine.require_vehicle(VIN).climate_state == "off"
    routes = await read_routes()
    assert routes["active"] == initial["active"]
    assert next(r for r in routes["routes"] if r["id"] == operation)[
        "activation_allowed"
    ]
    assert transport.calls[-1][1] == "GET"
    assert len(transport.calls) == before + 1

    activated = await change("attribute_activate", operation=operation)
    assert activated["success"]
    assert (await read_routes())["active"] == operation
    disabled = await change("attribute_disable")
    assert disabled["success"] and (await read_routes())["disabled"]
    enabled = await change("attribute_disable", disabled=False)
    assert enabled["success"] and not (await read_routes())["disabled"]
    assert len(transport.calls) == before + 1

    # A real runtime command with an uncertain synthetic OEM response.
    # Establish the route through its supported discovery/review lifecycle.
    tested_control = await request(
        "control_test", **control, operation=control_operation, approval="non_spin"
    )
    assert tested_control["success"]
    assert not (await control_route())["activation_allowed"]
    assert not (await select_control())["success"]
    reviewed = await request(
        "review", sequence=tested_control["result"]["sequence"], result="worked"
    )
    assert reviewed["success"]
    route = await control_route()
    assert route["activation_allowed"] and route["activation_reason"] is None
    before_selection = len(transport.calls)
    disabled = await request("control_disable", **control)
    assert disabled["success"]
    route = await control_route()
    assert not route["activation_allowed"]
    assert route["activation_reason"] == "Action is disabled"
    assert not (await select_control())["success"]
    enabled = await request("control_disable", **control, disabled=False)
    assert enabled["success"]
    assert (await select_control())["success"]
    assert len(transport.calls) == before_selection
    with pytest.raises(RuntimeError, match="uncertain"):
        await engine.send_control(VIN, "start")
    report = await request("status")
    assert report["success"], report
    warnings = report["result"]["unresolved_commands"]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning["state"] == "uncertain" and warning["review_required"] is False
    assert warning["capability"] == "climate"
    command_id = warning["command_id"]
    before_review = len(transport.calls)
    connection.user = resident
    denied = await request("review_normal_command", command_id=command_id)
    assert not denied["success"] and denied["error"]["code"] == "unauthorized"
    connection.user = owner
    reviewed = await request("review_normal_command", command_id=command_id)
    assert reviewed["success"]
    report = await request("status")
    assert report["success"] and not report["result"]["unresolved_commands"]
    assert report["result"]["normal_command"]["state"] == "reviewed"
    assert len(transport.calls) == before_review
