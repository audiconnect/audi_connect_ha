"""The reload a reauth or reconfigure schedules must use the new entry data.

Runs Home Assistant's own config entries, flow manager and reload code; only the
Audi calls and the HTTP session are stubbed.
"""

from __future__ import annotations

from types import MappingProxyType

import pytest
from homeassistant import bootstrap, config_entries, loader
from homeassistant.core import CoreState, HomeAssistant

from custom_components.audiconnect import audi_account, config_flow
from custom_components.audiconnect.audi_connect_account import AudiConnectAccount
from custom_components.audiconnect.audi_services import AudiAuthError
from custom_components.audiconnect.const import DOMAIN

REJECTED = {"auth0:old", "old-password"}


@pytest.fixture
async def hass(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    assert await bootstrap.async_load_base_functionality(hass)
    hass.set_state(CoreState.running)
    yield hass
    await hass.async_stop(force=True)


@pytest.fixture
def setups(monkeypatch) -> list[tuple]:
    """Stub Audi; record (refresh_token, password, spin) of every setup."""
    seen: list[tuple] = []

    async def fake_update(self, vinlist):
        seen.append((self._refresh_token, self._password, self._audi_service._spin))
        if {self._refresh_token, self._password} & REJECTED:
            raise AudiAuthError("credential rejected")
        return True

    async def fake_authorization_url(self, code_challenge, state):
        return "https://login.example/authorize"

    async def fake_code_login(self, code, verifier):
        self._refresh_token = "auth0:new"

    async def fake_try_login(self, log_error):
        return True

    monkeypatch.setattr(AudiConnectAccount, "update", fake_update)
    monkeypatch.setattr(
        AudiConnectAccount, "get_auth0_authorization_url", fake_authorization_url
    )
    monkeypatch.setattr(AudiConnectAccount, "login_with_auth0_code", fake_code_login)
    monkeypatch.setattr(AudiConnectAccount, "try_login", fake_try_login)
    for module in (audi_account, config_flow):
        monkeypatch.setattr(module, "async_get_clientsession", lambda hass: object())
    monkeypatch.setattr(
        config_flow, "_generate_auth0_pkce", lambda: ("verifier", "challenge", "state")
    )
    return seen


async def _add_entry(hass: HomeAssistant, data: dict) -> config_entries.ConfigEntry:
    entry = config_entries.ConfigEntry(
        data={"spin": None, "api_level": 0, **data},
        discovery_keys=MappingProxyType({}),
        domain=DOMAIN,
        minor_version=1,
        options={},
        source=config_entries.SOURCE_USER,
        subentries_data=None,
        title="Audi",
        unique_id="account",
        version=config_flow.AudiConfigFlow.VERSION,
    )
    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    return entry


def _reauth_flow_id(hass: HomeAssistant, entry) -> str:
    (flow,) = entry.async_get_active_flows(hass, {config_entries.SOURCE_REAUTH})
    return flow["flow_id"]


async def test_token_reauth_reload_uses_the_new_token(hass, setups) -> None:
    entry = await _add_entry(hass, {"region": "DE", "refresh_token": "auth0:old"})
    flow_id = _reauth_flow_id(hass, entry)

    result = await hass.config_entries.flow.async_configure(flow_id, {})
    if result["type"] == "menu":
        result = await hass.config_entries.flow.async_configure(
            flow_id, {"next_step_id": "auth0"}
        )
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {"callback_url": "http://localhost:8080/myaudi-callback?code=c&state=state"},
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert setups[1:] == [("auth0:new", None, None)]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert not any(entry.async_get_active_flows(hass, {"reauth"}))


async def test_password_reauth_reload_uses_the_new_password(hass, setups) -> None:
    entry = await _add_entry(
        hass, {"region": "US", "username": "user", "password": "old-password"}
    )
    flow_id = _reauth_flow_id(hass, entry)

    await hass.config_entries.flow.async_configure(flow_id, None)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"username": "user", "password": "new-password"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert setups[1:] == [(None, "new-password", None)]
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert not any(entry.async_get_active_flows(hass, {"reauth"}))


async def test_reconfigure_reload_uses_the_new_data(hass, setups) -> None:
    entry = await _add_entry(
        hass, {"region": "US", "username": "user", "password": "pw", "spin": "1111"}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"spin": "2222", "region": "3", "api_level": "0"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert setups[1:]
    assert {spin for _, _, spin in setups[1:]} == {"2222"}
    assert entry.state is config_entries.ConfigEntryState.LOADED
