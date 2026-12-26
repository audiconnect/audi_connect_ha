"""A failed parameterised climate start must reach the HA service caller."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.audiconnect import _async_register_services
from custom_components.audiconnect import audi_account, const
from custom_components import audiconnect

VIN = "WAUZZZ00000000001"


def build(result=True):
    connection = SimpleNamespace(start_climate_control=AsyncMock(return_value=result))
    account = object.__new__(audi_account.AudiAccount)
    account.connection = connection
    service = SimpleNamespace(
        data={
            const.CONF_CLIMATE_TEMP_C: 22,
            const.CONF_CLIMATE_GLASS: True,
            const.CONF_CLIMATE_SEAT_FL: True,
            const.CONF_CLIMATE_SEAT_FR: False,
        }
    )
    return account, service


async def test_failed_connection_result_raises():
    account, service = build(False)
    with pytest.raises(HomeAssistantError, match="start climate control failed"):
        await account.start_climate_control(VIN, service)


async def test_none_result_preserves_existing_dev_contract():
    account, service = build(None)
    await account.start_climate_control(VIN, service)
    assert account.connection.start_climate_control.await_count == 1


async def test_success_preserves_explicit_and_omitted_settings():
    account, service = build()
    await account.start_climate_control(VIN, service)
    account.connection.start_climate_control.assert_awaited_once_with(
        VIN.lower(), None, 22, True, True, False, None, None, None, None
    )


async def test_connection_exception_still_reaches_the_caller():
    account, service = build()
    error = HomeAssistantError("connection rejected the request")
    account.connection.start_climate_control.side_effect = error
    with pytest.raises(HomeAssistantError) as caught:
        await account.start_climate_control(VIN, service)
    assert caught.value is error


def register_handler():
    handlers = {}
    services = SimpleNamespace(
        has_service=lambda *args: False,
        async_register=lambda domain, name, handler, **kwargs: handlers.update(
            {name: handler}
        ),
    )
    _async_register_services(SimpleNamespace(services=services))
    return handlers[audi_account.SERVICE_START_CLIMATE_CONTROL]


async def test_unresolved_vehicle_is_a_service_error(monkeypatch):
    monkeypatch.setattr(
        audiconnect.dr,
        "async_get",
        lambda hass: SimpleNamespace(async_get=lambda _: None),
    )
    with pytest.raises(HomeAssistantError, match="device was not found"):
        await register_handler()(SimpleNamespace(data={"device_id": "missing"}))


@pytest.mark.parametrize("accepted", [True, False])
async def test_registered_service_propagates_the_account_result(monkeypatch, accepted):
    account, service = build(accepted)
    monkeypatch.setattr(
        audiconnect, "_resolve_service_call", lambda *args: (VIN, account)
    )
    handler = register_handler()
    if accepted:
        await handler(service)
    else:
        with pytest.raises(HomeAssistantError, match="start climate control failed"):
            await handler(service)
    assert account.connection.start_climate_control.await_count == 1
