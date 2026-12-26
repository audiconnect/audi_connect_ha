"""Tests for the interactive Auth0 config-flow helpers."""

from __future__ import annotations

import base64
from hashlib import sha256

import pytest

from custom_components.audiconnect.config_flow import (
    AudiConfigFlow,
    _generate_auth0_pkce,
    _parse_auth0_callback,
)
from custom_components.audiconnect.const import entry_uses_auth0, uses_auth0


class FakeConnection:
    refresh_token = "auth0:refresh-token"

    def __init__(self) -> None:
        self.exchange: tuple[str, str] | None = None

    async def get_auth0_authorization_url(self, code_challenge: str, state: str) -> str:
        return f"https://login.example/?challenge={code_challenge}&state={state}"

    async def login_with_auth0_code(self, code: str, verifier: str) -> None:
        self.exchange = (code, verifier)


def test_pkce_values_are_valid() -> None:
    verifier, challenge, state = _generate_auth0_pkce()
    expected = base64.urlsafe_b64encode(sha256(verifier.encode()).digest())

    assert 43 <= len(verifier) <= 128
    assert challenge == expected.decode().rstrip("=")
    assert state


def test_auth0_callback_returns_code() -> None:
    callback = (
        "http://localhost:8080/myaudi-callback?code=auth-code&state=expected-state"
    )

    assert _parse_auth0_callback(callback, "expected-state") == "auth-code"


@pytest.mark.parametrize(
    ("callback", "error"),
    [
        ("https://example.com/?code=x&state=expected", "invalid_auth0_callback"),
        (
            "http://localhost:8080/myaudi-callback?code=x&state=wrong",
            "invalid_auth0_callback",
        ),
        (
            "http://localhost:8080/myaudi-callback?state=expected",
            "invalid_auth0_callback",
        ),
        (
            "http://localhost:8080/myaudi-callback?error=access_denied&state=expected",
            "auth0_denied",
        ),
    ],
)
def test_auth0_callback_rejects_invalid_responses(callback: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        _parse_auth0_callback(callback, "expected")


def test_auth0_region_routing() -> None:
    assert uses_auth0("DE") is True
    assert uses_auth0("CA") is True
    assert uses_auth0("US") is False
    assert entry_uses_auth0({"region": "US", "refresh_token": "auth0:token"})


async def test_auth0_step_exchanges_the_callback(monkeypatch) -> None:
    flow = AudiConfigFlow()
    connection = FakeConnection()
    flow._connection = connection

    form = await flow.async_step_auth0()
    assert form["step_id"] == "auth0"
    assert flow._auth0_state is not None
    assert flow._auth0_verifier is not None

    async def finish():
        return {"type": "finished"}

    monkeypatch.setattr(flow, "_finish_token_login", finish)
    callback = (
        "http://localhost:8080/myaudi-callback"
        f"?code=auth-code&state={flow._auth0_state}"
    )

    result = await flow.async_step_auth0({"callback_url": callback})

    assert result == {"type": "finished"}
    assert connection.exchange == ("auth-code", flow._auth0_verifier)


async def test_token_entry_title_is_not_account_identifier(monkeypatch) -> None:
    from unittest.mock import AsyncMock, Mock

    flow = AudiConfigFlow()
    flow._connection = FakeConnection()
    flow._connection.account_identifier = lambda: "auth0|example-subject"
    unique_id = AsyncMock()
    monkeypatch.setattr(flow, "async_set_unique_id", unique_id)
    monkeypatch.setattr(flow, "_abort_if_unique_id_configured", Mock())
    monkeypatch.setattr(flow, "async_create_entry", Mock(return_value={}))
    await flow._finish_token_login()
    unique_id.assert_awaited_once_with("auth0|example-subject")
    assert flow.async_create_entry.call_args.kwargs["title"] == "Audi Connect"


@pytest.mark.parametrize("token_login", [True, False])
@pytest.mark.parametrize("same", [True, False])
async def test_reauth_preserves_account_ownership(monkeypatch, token_login, same):
    from types import SimpleNamespace
    from unittest.mock import Mock

    flow = AudiConfigFlow()
    expected = "auth0|owner" if token_login else "owner@example.test"
    supplied = expected.upper() if same else "different@example.test"
    entry = SimpleNamespace(
        unique_id=expected, entry_id="existing", data={"region": "DE"}
    )
    flow._reauth_entry = entry
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=Mock())
    )
    flow._connection = FakeConnection()
    flow._connection.account_identifier = lambda: supplied
    monkeypatch.setattr(flow, "async_update_and_abort", Mock(return_value={"ok": True}))
    monkeypatch.setattr(flow, "async_abort", Mock(return_value={"ok": False}))
    result = (
        await flow._finish_token_login()
        if token_login
        else await flow._finish_password_login(supplied, "test-password")
    )
    assert result["ok"] is same
    assert flow.async_update_and_abort.called is same
    assert flow.hass.config_entries.async_schedule_reload.called is same
    if not same:
        flow.async_abort.assert_called_once_with(reason="wrong_account")


async def test_token_reauth_without_account_proof_is_rejected(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    flow = AudiConfigFlow()
    flow._reauth_entry = SimpleNamespace(unique_id="auth0|owner", data={})
    flow._connection = FakeConnection()
    flow._connection.account_identifier = lambda: None
    monkeypatch.setattr(flow, "async_abort", Mock(return_value={"ok": False}))
    assert await flow._finish_token_login() == {"ok": False}
    flow.async_abort.assert_called_once_with(reason="wrong_account")


@pytest.mark.parametrize("token_login", [True, False])
async def test_reauth_updates_data_before_eager_reload(monkeypatch, token_login):
    from types import SimpleNamespace
    from unittest.mock import Mock

    flow = AudiConfigFlow()
    expected = "auth0|owner" if token_login else "owner@example.test"
    key = "refresh_token" if token_login else "password"
    value = "auth0:refresh-token" if token_login else "new-password"
    entry = SimpleNamespace(unique_id=expected, entry_id="existing", data={key: "old"})
    flow._reauth_entry = entry
    flow._connection = FakeConnection()
    flow._connection.account_identifier = lambda: expected

    def update(target, *, data):
        target.data = data
        return {"reason": "reauth_successful"}

    def reload(entry_id):
        assert entry_id == entry.entry_id
        assert entry.data[key] == value

    schedule = Mock(side_effect=reload)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=schedule)
    )
    monkeypatch.setattr(flow, "async_update_and_abort", update)
    result = (
        await flow._finish_token_login()
        if token_login
        else await flow._finish_password_login(expected, value)
    )
    assert result["reason"] == "reauth_successful"
    schedule.assert_called_once_with(entry.entry_id)


@pytest.mark.parametrize(
    ("submitted", "expected"),
    [({}, None), ({"spin": ""}, None), ({"spin": "1234"}, "1234")],
)
async def test_reconfigure_spin_updates_before_reload(monkeypatch, submitted, expected):
    from types import SimpleNamespace
    from unittest.mock import Mock

    flow = AudiConfigFlow()
    entry = SimpleNamespace(
        entry_id="existing",
        title="Audi",
        data={"spin": "9999", "region": "DE", "api_level": 1},
    )
    monkeypatch.setattr(flow, "_get_reconfigure_entry", lambda: entry)

    def update(target, *, data_updates):
        target.data.update(data_updates)
        return {"reason": "reconfigure_successful"}

    def reload(entry_id):
        assert entry_id == entry.entry_id
        assert entry.data["spin"] == expected

    schedule = Mock(side_effect=reload)
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=schedule)
    )
    monkeypatch.setattr(flow, "async_update_and_abort", update)
    form = await flow.async_step_reconfigure()
    key = next(k for k in form["data_schema"].schema if k == "spin")
    assert key.description == {"suggested_value": "9999"}
    data = form["data_schema"]({"region": "1", "api_level": "1", **submitted})
    result = await flow.async_step_reconfigure(data)
    assert result["reason"] == "reconfigure_successful"
    schedule.assert_called_once_with(entry.entry_id)


@pytest.mark.parametrize(
    ("spin", "configured"), [(None, False), ("", False), ("1234", True)]
)
def test_empty_stored_spin_is_not_configured(spin, configured):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from custom_components.audiconnect.audi_services import AudiService
    from custom_components.audiconnect.lock import _spin_configured
    from custom_components.audiconnect.v3.auth import configured_spin

    service = AudiService(Mock(), "DE", spin, 1)
    assert _spin_configured(SimpleNamespace(_audi_service=service)) is configured
    assert bool(configured_spin(SimpleNamespace(service=service))) is configured
