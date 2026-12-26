import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
async def ha_contract(tmp_path):
    """Native HA registries and dispatcher, without a network or OEM login."""
    import json
    from unittest.mock import Mock

    from homeassistant.components.websocket_api.connection import ActiveConnection
    from homeassistant.config_entries import ConfigEntries
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await er.async_load(hass, load_empty=True)
    connections = []

    def connect(user):
        messages = []
        connection = ActiveConnection(Mock(), hass, messages.append, user, None, None)
        connections.append(connection)
        request_id = 0

        async def request(command, **fields):
            nonlocal request_id
            request_id += 1
            connection.async_handle({"id": request_id, "type": command, **fields})
            await hass.async_block_till_done(wait_background_tasks=True)
            result = messages.pop(0)
            return json.loads(result) if isinstance(result, (str, bytes)) else result

        return connection, request

    try:
        yield hass, connect
    finally:
        for connection in connections:
            connection.async_handle_close()
        await hass.async_block_till_done(wait_background_tasks=True)
        hass.import_executor.shutdown(wait=True)
