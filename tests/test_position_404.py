"""A 404 for the stored position must not switch position off for good.

The API answers 404 when it has no stored parking position, for example while
the car is moving. A car that lists the parkingPosition capability is asked
again on the next update (#920).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

from aiohttp import ClientResponseError

from custom_components.audiconnect.audi_connect_account import AudiConnectVehicle


class FakeVehicle:
    vin = "WAUZZZ00000000000"


NOT_FOUND = ClientResponseError(Mock(), (), status=404)
POSITION = {"data": {"lat": 50.86, "lon": -0.15}}


def _car(capabilities, responses):
    service = Mock()
    service.get_stored_position = AsyncMock(side_effect=responses)
    car = AudiConnectVehicle(service, FakeVehicle())
    # The status report, which is read before the position, stores this list
    if capabilities is not None:
        car._vehicle.state["userCapabilities"] = capabilities
    return car, service


async def test_position_is_retried_when_the_car_has_the_capability():
    car, _ = _car(["access", "parkingPosition"], [NOT_FOUND, POSITION])

    await car.update_vehicle_position()
    assert car.support_position is True
    assert "position" not in car._vehicle.state

    await car.update_vehicle_position()
    assert car._vehicle.state["position"]["latitude"] == 50.86


async def test_position_is_disabled_when_the_car_lacks_the_capability():
    car, service = _car(["access"], [NOT_FOUND])

    await car.update_vehicle_position()
    await car.update_vehicle_position()

    assert car.support_position is False
    assert service.get_stored_position.await_count == 1


async def test_position_is_disabled_without_a_capability_list():
    car, _ = _car(None, [NOT_FOUND])

    await car.update_vehicle_position()

    assert car.support_position is False
