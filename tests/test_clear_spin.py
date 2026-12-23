"""Clearing the S-PIN has to remove it, and with it the lock (#933)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.audiconnect.audi_services import AudiService
from custom_components.audiconnect.config_flow import AudiConfigFlow
from custom_components.audiconnect.const import (
    CONF_API_LEVEL,
    CONF_REGION,
    CONF_SPIN,
)
from custom_components.audiconnect.lock import _spin_configured


async def _reconfigure(monkeypatch, stored, **changes) -> str | None:
    """Submit the reconfigure form and return the S-PIN it saves.

    The frontend leaves empty fields out of what it sends, and Home Assistant
    passes the rest through the form's schema before calling the step.
    """
    entry = SimpleNamespace(
        entry_id="entry",
        title="user@example.com",
        data={CONF_SPIN: stored, CONF_REGION: "CA", CONF_API_LEVEL: 1},
    )
    flow = AudiConfigFlow()
    flow.hass = MagicMock()
    monkeypatch.setattr(flow, "_get_reconfigure_entry", lambda: entry)
    monkeypatch.setattr(
        flow, "async_update_and_abort", lambda _entry, data_updates: data_updates
    )

    form = await flow.async_step_reconfigure()
    sent = {CONF_REGION: "1", CONF_API_LEVEL: "1", **changes}
    saved = await flow.async_step_reconfigure(form["data_schema"](sent))
    return saved[CONF_SPIN]


async def test_a_cleared_spin_is_not_saved_again(monkeypatch) -> None:
    assert await _reconfigure(monkeypatch, "1234") is None


async def test_reconfigure_without_a_spin_does_not_add_one(monkeypatch) -> None:
    assert await _reconfigure(monkeypatch, None) is None


async def test_a_new_spin_is_saved(monkeypatch) -> None:
    assert await _reconfigure(monkeypatch, "1234", **{CONF_SPIN: "5678"}) == "5678"


async def test_the_form_still_shows_the_stored_spin(monkeypatch) -> None:
    flow = AudiConfigFlow()
    entry = SimpleNamespace(title="user@example.com", data={CONF_SPIN: "1234"})
    monkeypatch.setattr(flow, "_get_reconfigure_entry", lambda: entry)

    form = await flow.async_step_reconfigure()

    spin = next(key for key in form["data_schema"].schema if key == CONF_SPIN)
    assert spin.description == {"suggested_value": "1234"}


@pytest.mark.parametrize(
    ("stored", "configured"), [(None, False), ("", False), ("1234", True)]
)
def test_an_empty_stored_spin_is_no_spin(stored, configured) -> None:
    """Entries reconfigured by earlier versions can hold an empty string."""
    vehicle = SimpleNamespace(_audi_service=AudiService(MagicMock(), "CA", stored, 1))

    assert _spin_configured(vehicle) is configured
