"""Test that experimental V3 HA modules are importable on pinned HA build.

Plain source checks and hassfest do not import the websocket dashboard, so
this catches misspelled imports and unsupported runtime APIs before release.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pathlib import Path


def test_all_clean_v3_modules_import_under_pinned_homeassistant():
    for module in (
        "auth",
        "transport",
        "vehicle",
        "engine",
        "entities",
        "coordinator_clean",
        "profile_store",
        "response_preview",
        "registry_lifecycle",
        "dashboard",
        "vehicle_dashboard",
        "ha_platforms",
        "parking",
        "service_commands",
    ):
        loaded = importlib.import_module(f"custom_components.audiconnect.v3.{module}")
        assert loaded is not None


def test_v3_dashboard_exists_in_package_not_only_in_repo_documentation():
    path = Path(__file__).resolve().parents[1] / (
        "custom_components/audiconnect/v3/frontend/panel.js"
    )
    script = path.read_text(encoding="utf-8")
    assert "customElements.define(" in script
    assert "audiconnect-v3-panel" in script
    for action in ("add_route", "test", "select", "disable", "review"):
        assert action in script


def test_v3_dashboard_cache_key_follows_packaged_script(tmp_path):
    from custom_components.audiconnect.v3.dashboard import _panel_module_url

    script = tmp_path / "panel.js"
    script.write_text("first", encoding="utf-8")
    first = _panel_module_url(tmp_path)
    assert first.startswith("/audiconnect_v3/panel.js?v=")
    assert _panel_module_url(tmp_path) == first

    script.write_text("second", encoding="utf-8")
    assert _panel_module_url(tmp_path) != first


@pytest.mark.parametrize("portal_enabled", [True, False])
@pytest.mark.parametrize("platform_failure", [True, False])
@pytest.mark.parametrize("panel_failure", [True, False])
async def test_v3_setup_keeps_optional_channel_only_after_valid_inventory(
    monkeypatch, portal_enabled, platform_failure, panel_failure
):
    from homeassistant.exceptions import ConfigEntryNotReady

    from custom_components import audiconnect as integration
    from custom_components.audiconnect.v3 import auth, dashboard, registry_lifecycle

    first_failure = ConfigEntryNotReady("native status unavailable")
    first_failure.__cause__ = integration.NativeStatusUnavailable("native poll failed")
    coordinator = SimpleNamespace(
        async_config_entry_first_refresh=AsyncMock(side_effect=first_failure),
        last_update_success=False,
    )
    portal = SimpleNamespace(
        data_act_client=object() if portal_enabled else None,
        async_close_data_act=AsyncMock(),
    )
    engine = SimpleNamespace(
        auth=portal,
        status=SimpleNamespace(async_stop_data_act=AsyncMock()),
        vehicles={"test": SimpleNamespace(inventory_present=True)},
    )
    entry = SimpleNamespace(
        entry_id="test",
        data={integration.CONF_REFRESH_TOKEN: "test-token"},
        options={
            integration.V3_RUNTIME_OPTION: integration.V3_ENABLED,
            "v3_data_act_enabled": portal_enabled,
            "v3_data_act_email": "data-act@example.invalid",
            "v3_data_act_password": "separate-secret",
            "v3_myaudi_enabled": True,
            "v3_myaudi_email": "retired@example.invalid",
            "v3_myaudi_password": "retired-secret",
            "local_dealers": {"test": {"name": "Dealer"}},
        },
        async_on_unload=Mock(),
        add_update_listener=Mock(),
    )
    forward = AsyncMock(
        side_effect=RuntimeError("platform setup failed") if platform_failure else None
    )
    original_data = dict(entry.data)
    expected_options = {
        key: value
        for key, value in entry.options.items()
        if not key.startswith("v3_myaudi_")
    }

    def update_entry(target, *, options):
        target.options = options

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_forward_entry_setups=forward,
            async_update_entry=Mock(side_effect=update_entry),
        ),
        async_add_executor_job=AsyncMock(return_value=object()),
    )
    setup_panel = AsyncMock(
        side_effect=RuntimeError("panel unavailable") if panel_failure else None
    )
    monkeypatch.setattr(dashboard, "async_setup_vehicle_dashboard", setup_panel)
    monkeypatch.setattr(integration, "AudiAccount", Mock())
    monkeypatch.setattr(integration, "V3Engine", Mock(return_value=engine))
    monkeypatch.setattr(
        integration, "V3CleanCoordinator", Mock(return_value=coordinator)
    )
    monkeypatch.setattr(auth, "V3Auth", Mock(return_value=portal))
    monkeypatch.setattr(integration, "_async_cleanup_orphaned_devices", Mock())
    monkeypatch.setattr(integration, "_async_register_services", Mock())
    monkeypatch.setattr(
        registry_lifecycle, "async_apply_v3_entity_visibility", AsyncMock()
    )

    if not portal_enabled:
        with pytest.raises(ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        forward.assert_not_awaited()
    elif platform_failure:
        with pytest.raises(RuntimeError, match="platform setup failed"):
            await integration.async_setup_entry(hass, entry)
        forward.assert_awaited_once()
    else:
        assert await integration.async_setup_entry(hass, entry)
        forward.assert_awaited_once()
        forwarded_entry, platforms = forward.await_args.args
        assert forwarded_entry is entry
        assert len(platforms) == 9
        assert set(platforms) == {
            "climate",
            "sensor",
            "binary_sensor",
            "button",
            "switch",
            "lock",
            "number",
            "select",
            "device_tracker",
        }
        assert not coordinator.last_update_success
        setup_panel.assert_awaited_once_with(hass)

    assert hass.async_add_executor_job.await_args_list[0].args == (
        integration._preload_v3_contracts,
        True,
    )
    hass.config_entries.async_update_entry.assert_called_once_with(
        entry, options=expected_options
    )
    assert entry.options == expected_options
    assert entry.data == original_data

    if not portal_enabled or platform_failure:
        setup_panel.assert_not_awaited()
        engine.status.async_stop_data_act.assert_awaited_once()
        portal.async_close_data_act.assert_awaited_once()
    else:
        portal.async_close_data_act.assert_not_awaited()


@pytest.mark.parametrize("other_change", [None, "options", "data", "v2"])
async def test_local_service_only_update_preserves_v3_runtime(other_change):
    from custom_components import audiconnect as integration

    coordinator = SimpleNamespace(async_update_listeners=Mock())
    original = {integration.V3_RUNTIME_OPTION: integration.V3_ENABLED}
    data = {"region": "DE"}
    runtime = integration.AudiRuntimeData(
        account=None,
        coordinator=coordinator,
        v3=None if other_change == "v2" else object(),
        options_snapshot=original,
        data_snapshot=dict(data),
    )
    options = {**original, "local_dealers": {"test": {"dealer_name": "New dealer"}}}
    if other_change == "options":
        options["scan_interval"] = 30
    if other_change == "data":
        data["region"] = "FR"
    entry = SimpleNamespace(
        entry_id="test", data=data, options=options, runtime_data=runtime
    )
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_reload=AsyncMock()))
    await integration._async_update_listener(hass, entry)
    if other_change is None:
        hass.config_entries.async_reload.assert_not_awaited()
        coordinator.async_update_listeners.assert_called_once_with()
        assert runtime.options_snapshot == options
        await integration._async_update_listener(hass, entry)
        coordinator.async_update_listeners.assert_called_once_with()
    else:
        hass.config_entries.async_reload.assert_awaited_once_with("test")
        coordinator.async_update_listeners.assert_not_called()


async def test_panel_resource_registration_can_retry_without_duplicate_static_path(
    monkeypatch,
):
    from custom_components.audiconnect.v3 import dashboard

    hass = SimpleNamespace(
        data={}, http=SimpleNamespace(async_register_static_paths=AsyncMock())
    )
    register = Mock(side_effect=RuntimeError("handler registration unavailable"))
    monkeypatch.setattr(dashboard.websocket_api, "async_register_command", register)
    with pytest.raises(RuntimeError):
        await dashboard._async_setup_panel_resources(hass)
    hass.http.async_register_static_paths.assert_not_awaited()
    register.side_effect = None
    await dashboard._async_setup_panel_resources(hass)
    calls = register.call_count
    await dashboard._async_setup_panel_resources(hass)
    assert register.call_count == calls
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_single_application_registration_and_multi_account_unload(monkeypatch):
    from homeassistant.config_entries import ConfigEntryState

    from custom_components.audiconnect.v3 import dashboard

    engine = Mock(spec=dashboard.V3Engine)
    entries = [
        SimpleNamespace(
            entry_id=ident,
            state=ConfigEntryState.LOADED,
            options={"runtime_version": "v3_climate"},
            runtime_data=SimpleNamespace(v3=engine),
        )
        for ident in ("first", "second")
    ]
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda domain: entries),
        async_add_executor_job=AsyncMock(return_value="/audiconnect_v3/script.js"),
    )
    monkeypatch.setattr(dashboard, "_async_setup_panel_resources", AsyncMock())
    register = AsyncMock()
    remove = Mock()
    monkeypatch.setattr(dashboard.panel_custom, "async_register_panel", register)
    monkeypatch.setattr(dashboard.frontend, "async_remove_panel", remove)
    await dashboard.async_setup_vehicle_dashboard(hass)
    await dashboard.async_setup_vehicle_dashboard(hass)
    register.assert_awaited_once()
    assert register.call_args.kwargs["sidebar_title"] == "Audi Connect"
    await dashboard.async_remove_vehicle_dashboard(hass, "first")
    remove.assert_not_called()
    entries[0].options["v3_vehicle_dashboard"] = False
    await dashboard.async_remove_vehicle_dashboard(hass, "second")
    remove.assert_called_once_with(hass, "audiconnect-vehicles", warn_if_unknown=False)


async def test_contract_catalogs_preload_outside_event_loop(monkeypatch):
    import asyncio
    import threading

    from custom_components.audiconnect import _preload_v3_contracts
    from custom_components.audiconnect.v3.api_value_mappings import _route_mappings
    from custom_components.audiconnect.v3.attribute_contracts import (
        attribute_contracts,
        binary_contracts,
    )
    from custom_components.audiconnect.v3.product_contract import product_inventory

    loaders = (
        attribute_contracts,
        binary_contracts,
        _route_mappings,
        product_inventory,
    )
    names = {
        "attribute_contracts.json",
        "binary_contracts.json",
        "api_value_mappings.json",
        "product_entities.json",
    }
    loop_thread = threading.get_ident()
    reads = []
    original = Path.read_text

    def track(path, *args, **kwargs):
        if path.name in names:
            reads.append((path.name, threading.get_ident()))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", track)
    for loader in loaders:
        loader.cache_clear()
    await asyncio.to_thread(_preload_v3_contracts, False)
    assert [name for name, _ in reads] == ["product_entities.json"]
    await asyncio.to_thread(_preload_v3_contracts, True)
    # Subsequent platform initialization and polling must be cache-only.
    for loader in loaders:
        assert loader()
    assert {name for name, _ in reads} == names
    assert len(reads) == len(names)
    assert all(thread != loop_thread for _, thread in reads)
