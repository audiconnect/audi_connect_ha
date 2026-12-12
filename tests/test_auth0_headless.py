"""Tests for the headless myAudi sign-in (e-mail + password, no browser).

The sign-in is ported from VW Group Connect, where it was designed and verified
end to end on a real European myAudi account on 2026-12-10 (Prash Balan,
@its-me-prash, https://github.com/its-me-prash/vwgroup-connect-ha/pull/2377).
These tests pin the mechanics against mocked HTTP hops: the combined ``/u/login``
POST (not the identifier-first split), captcha detection from the ACUL context
(not from the keyword every login page carries), the passkey decline, the OAuth
``state`` check, and that the password and e-mail never reach a log.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs

import pytest

from custom_components.audiconnect import auth0_headless as h
from custom_components.audiconnect import config_flow as cf
from custom_components.audiconnect.audi_services import AudiAuthError
from custom_components.audiconnect.const import (
    CONF_PASSWORD,
    CONF_REGION,
    CONF_USERNAME,
    offers_headless_auth0,
)

CALLBACK = "http://localhost:8080/myaudi-callback"
BASE = "https://group.identity.vwgroup.io"
STATE = "ST"
AUTHZ = f"{BASE}/authorize?client_id=public&redirect_uri=x&state={STATE}"
EMAIL = "owner@example.invalid"
# Distinctive enough to grep a log for.
PW = "correct-horse-battery-SECRET-7f3a"


def _acul(obj: dict[str, Any]) -> str:
    """A login page carrying an ACUL/transaction blob as Auth0 embeds it."""
    blob = base64.b64encode(json.dumps(obj).encode()).decode()
    return (
        "<html><head><title>Sign in</title></head><body>"
        # every real login page mentions captcha in its JS: a keyword, not a wall
        "<script>var hasCaptcha=false;/* captcha challenge robot */"
        f'window.__acul=atob("{blob}")</script></body></html>'
    )


def _seq_session(steps: list[tuple[int, str, str]]) -> MagicMock:
    """A session whose successive ``request`` calls return the given hops.

    Each hop is ``(status, Location, body)``. Records ``(method, url, data)``.
    """
    hops = iter(steps)
    record: list[tuple[str, str, Any]] = []

    def _request(method: str, url: str, **kwargs: Any) -> Any:
        record.append((method, url, kwargs.get("data")))
        status, location, body = next(hops)
        response = AsyncMock()
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=False)
        response.status = status
        response.headers = {"Location": location}
        response.text = AsyncMock(return_value=body)
        return response

    session = MagicMock()
    session.request = MagicMock(side_effect=_request)
    session.record = record
    return session


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    """The driver waits 2.5 s after the credential POST; do not wait in tests."""
    monkeypatch.setattr(h.asyncio, "sleep", AsyncMock())


async def _login(session: Any, *, state: str = STATE) -> str:
    return await h.Auth0HeadlessLogin(session).login(
        AUTHZ, redirect_uri=CALLBACK, state=state, email=EMAIL, password=PW
    )


_HAPPY = [
    (302, f"{BASE}/u/login?state=ST", ""),  # GET /authorize
    (200, "", _acul({"screen": {"name": "login"}})),  # render the screen
    (302, f"{BASE}/authorize/resume?state=ST", ""),  # POST /u/login
    (302, "https://identity.vwgroup.io/continue?x=1", ""),  # resume hop 1
    (302, f"{CALLBACK}?code=HEADLESS_OK&state=ST", ""),  # hop 2 -> callback
]


# --- the combined login screen, end to end ----------------------------------


async def test_combined_login_reaches_the_callback_code() -> None:
    assert await _login(_seq_session(list(_HAPPY))) == "HEADLESS_OK"


async def test_login_posts_the_combined_shape_not_identifier_first() -> None:
    """The tenant takes ONE POST with e-mail and password; the identifier-first
    split makes the resume step reject the login. Pin the posted fields."""
    session = _seq_session(list(_HAPPY))
    await _login(session)
    posts = [r for r in session.record if r[0] == "POST" and "/u/login" in r[1]]
    assert len(posts) == 1, "exactly one credential POST, not a split pair"
    body = parse_qs(posts[0][2])
    assert body["username"] == [EMAIL]
    assert body["password"] == [PW]
    assert body["action"] == ["default"]
    assert body["js-available"] == ["true"]
    assert all("/u/login/identifier" not in r[1] for r in session.record)


async def test_existing_sso_session_short_circuits() -> None:
    """If /authorize answers with the code (a live SSO cookie), no form follows."""
    session = _seq_session([(302, f"{CALLBACK}?code=SSO&state=ST", "")])
    assert await _login(session) == "SSO"


async def test_redirects_are_never_followed_automatically() -> None:
    """Every hop is read by hand; a followed redirect would skip the passkey and
    captcha checks and could end on the unreachable localhost callback."""
    session = _seq_session(list(_HAPPY))
    await _login(session)
    for call in session.request.call_args_list:
        assert call.kwargs["allow_redirects"] is False


async def test_wrong_credentials_raise_invalid_credentials() -> None:
    steps = [
        (302, f"{BASE}/u/login?state=ST", ""),
        (200, "", _acul({"screen": {"name": "login"}})),
        (400, "", _acul({"screen": {"name": "login"}})),  # POST rejected
    ]
    with pytest.raises(h.Auth0InvalidCredentials):
        await _login(_seq_session(steps))


@pytest.mark.parametrize("status", [400, 401])
async def test_a_captcha_page_on_a_rejected_post_is_a_captcha_not_a_wrong_password(
    status: int,
) -> None:
    """Auth0 can answer the login POST with an error status and a page that asks
    for a captcha. The user must be sent to the browser, not told that the
    password is wrong."""
    steps = [
        (302, f"{BASE}/u/login?state=ST", ""),
        (200, "", _acul({"screen": {"name": "login"}})),
        (
            status,
            "",
            _acul({"screen": {"name": "login", "captcha": {"image": "/c.png"}}}),
        ),
    ]
    with pytest.raises(h.Auth0CaptchaRequired):
        await _login(_seq_session(steps))


async def test_identifier_first_screen_hands_over_to_the_browser() -> None:
    steps = [
        (302, f"{BASE}/u/login/identifier?state=ST", ""),
        (200, "", _acul({"screen": {"name": "login-id"}})),
    ]
    with pytest.raises(h.Auth0HeadlessUnavailable):
        await _login(_seq_session(steps))


async def test_real_captcha_at_the_screen_raises() -> None:
    steps = [
        (302, f"{BASE}/u/login?state=ST", ""),
        (
            200,
            "",
            _acul({"screen": {"name": "login", "captcha": {"image": "/c.png"}}}),
        ),
    ]
    with pytest.raises(h.Auth0CaptchaRequired):
        await _login(_seq_session(steps))


async def test_captcha_is_a_headless_unavailable_so_the_browser_takes_over() -> None:
    assert issubclass(h.Auth0CaptchaRequired, h.Auth0HeadlessUnavailable)


async def test_passkey_enrollment_is_declined_and_resumed() -> None:
    steps = [
        (302, f"{BASE}/u/login?state=ST", ""),
        (200, "", _acul({"screen": {"name": "login"}})),
        (302, f"{BASE}/authorize/resume?state=ST", ""),  # POST login
        (
            200,
            "",
            _acul(
                {
                    "screen": {"name": "passkey-enrollment"},
                    "transaction": {"state": "TX"},
                }
            ),
        ),  # passkey screen
        (302, f"{BASE}/authorize/resume?state=ST2", ""),  # POST abort
        (302, f"{CALLBACK}?code=PK_OK&state=ST", ""),  # -> callback
    ]
    session = _seq_session(steps)
    assert await _login(session) == "PK_OK"
    aborts = [
        r
        for r in session.record
        if r[0] == "POST" and "abort-passkey-enrollment" in str(r[2])
    ]
    assert len(aborts) == 1


async def test_callback_with_a_foreign_state_is_refused() -> None:
    """A code that comes back with another attempt's ``state`` is not accepted."""
    steps = list(_HAPPY[:-1]) + [(302, f"{CALLBACK}?code=EVIL&state=OTHER", "")]
    with pytest.raises(h.Auth0HeadlessUnavailable, match="state"):
        await _login(_seq_session(steps))


async def test_callback_without_a_state_is_refused() -> None:
    steps = list(_HAPPY[:-1]) + [(302, f"{CALLBACK}?code=EVIL", "")]
    with pytest.raises(h.Auth0HeadlessUnavailable, match="state"):
        await _login(_seq_session(steps))


async def test_network_failure_is_a_network_error() -> None:
    session = MagicMock()
    session.request = MagicMock(side_effect=OSError("boom"))
    with pytest.raises(h.Auth0NetworkError):
        await _login(session)


async def test_password_and_email_never_reach_a_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.audiconnect")
    await _login(_seq_session(list(_HAPPY)))
    assert PW not in caplog.text
    assert EMAIL not in caplog.text
    # the code is returned, never logged
    assert "HEADLESS_OK" not in caplog.text


async def test_a_failure_message_carries_no_secret() -> None:
    steps = [
        (302, f"{BASE}/u/login?state=ST", ""),
        (200, "", _acul({"screen": {"name": "login"}})),
        (200, "", _acul({"screen": {"name": "mfa-otp"}})),  # unknown screen
    ]
    with pytest.raises(h.Auth0HeadlessUnavailable) as caught:
        await _login(_seq_session(steps))
    assert PW not in str(caught.value)
    assert EMAIL not in str(caught.value)


# --- the pure ACUL helpers ---------------------------------------------------


def test_captcha_keyword_alone_is_not_a_captcha() -> None:
    body = _acul({"screen": {"name": "login"}})
    assert "captcha" in body.lower()
    assert h._acul_captcha_present(body) is False


def test_acul_context_captcha_is_a_captcha() -> None:
    body = _acul({"screen": {"name": "login", "captcha": {"provider": "arkose"}}})
    assert h._acul_captcha_present(body) is True


def test_screen_name_prefers_context_then_path() -> None:
    body = _acul({"screen": {"name": "passkey-enrollment"}})
    assert h._acul_screen_name(f"{BASE}/u/login", body) == "passkey-enrollment"
    assert h._acul_screen_name(f"{BASE}/u/login/identifier?x=1", "") == "login"


def test_garbage_blob_is_not_a_context() -> None:
    assert h._acul_context('atob("!!!not base64!!!")') is None
    assert h._acul_context("") is None


def test_code_is_taken_from_the_callback_path_and_state_only() -> None:
    code_in = h.Auth0HeadlessLogin._code_in
    assert code_in(f"{CALLBACK}?code=Z&state=ST", CALLBACK, "ST") == "Z"
    assert code_in("https://evil.example/cb?code=Z&state=ST", CALLBACK, "ST") is None
    assert code_in(f"{CALLBACK}?error=denied&state=ST", CALLBACK, "ST") is None


# --- the config-flow step ------------------------------------------------------


class _FakeConnection:
    def __init__(self, *, exchange_error: Exception | None = None) -> None:
        self.exchange: tuple[str, str] | None = None
        self._exchange_error = exchange_error

    async def get_auth0_authorization_url(self, code_challenge: str, state: str) -> str:
        return f"{BASE}/authorize?challenge={code_challenge}&state={state}"

    async def login_with_auth0_code(self, code: str, verifier: str) -> None:
        if self._exchange_error is not None:
            raise self._exchange_error
        self.exchange = (code, verifier)


class _FakeSession:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> _FakeSession:
    fake = _FakeSession()
    monkeypatch.setattr(cf, "ClientSession", lambda: fake)
    return fake


def _flow(connection: _FakeConnection | None = None) -> cf.AudiConfigFlow:
    flow = cf.AudiConfigFlow()
    flow._connection = connection or _FakeConnection()  # type: ignore[assignment]
    flow._flow_data = {CONF_REGION: "DE"}
    return flow


def _patch_login(
    monkeypatch: pytest.MonkeyPatch,
    *,
    code: str | None = None,
    raise_: Exception | None = None,
) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    async def _fake(self: Any, authorize_url: str, **kwargs: Any) -> str:
        seen.append({"authorize_url": authorize_url, **kwargs})
        if raise_ is not None:
            raise raise_
        assert code is not None
        return code

    monkeypatch.setattr(h.Auth0HeadlessLogin, "login", _fake)
    return seen


_CREDENTIALS = {CONF_USERNAME: EMAIL, CONF_PASSWORD: PW}


def test_headless_is_offered_in_europe_only() -> None:
    assert offers_headless_auth0("DE") is True
    assert offers_headless_auth0(None) is True
    assert offers_headless_auth0("CA") is False
    assert offers_headless_auth0("US") is False


async def test_europe_gets_the_choice_and_canada_goes_straight_to_the_browser() -> None:
    flow = _flow()
    menu = await flow._async_start_auth0_signin()
    assert menu["type"] == "menu"
    assert menu["menu_options"] == ["auth0_headless", "auth0"]

    flow = _flow()
    flow._flow_data = {CONF_REGION: "CA"}
    form = await flow._async_start_auth0_signin()
    assert form["type"] == "form"
    assert form["step_id"] == "auth0"


async def test_first_render_shows_the_credentials_form() -> None:
    result = await _flow().async_step_auth0_headless(None)
    assert result["type"] == "form"
    assert result["step_id"] == "auth0_headless"
    assert result["errors"] == {}


async def test_success_exchanges_the_code_and_finishes(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    connection = _FakeConnection()
    flow = _flow(connection)
    seen = _patch_login(monkeypatch, code="the-code")

    async def _finish() -> dict[str, str]:
        return {"type": "create_entry"}

    monkeypatch.setattr(flow, "_finish_token_login", _finish)

    result = await flow.async_step_auth0_headless(_CREDENTIALS)

    assert result == {"type": "create_entry"}
    assert connection.exchange == ("the-code", flow._auth0_verifier)
    assert seen[0]["redirect_uri"] == CALLBACK
    assert seen[0]["state"] == flow._auth0_state
    assert seen[0]["email"] == EMAIL
    assert seen[0]["password"] == PW
    assert session.closed is True


async def test_captcha_falls_back_to_the_browser_step(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    flow = _flow()
    _patch_login(monkeypatch, raise_=h.Auth0CaptchaRequired("captcha"))

    result = await flow.async_step_auth0_headless(_CREDENTIALS)

    assert result["type"] == "form"
    assert result["step_id"] == "auth0"
    assert flow._auth0_authorization_url  # a fresh attempt for the browser
    assert session.closed is True


async def test_wrong_password_stays_on_the_form_with_a_fresh_attempt(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    flow = _flow()
    _patch_login(monkeypatch, raise_=h.Auth0InvalidCredentials("nope"))

    result = await flow.async_step_auth0_headless(_CREDENTIALS)
    first_state = flow._auth0_state
    await flow.async_step_auth0_headless(_CREDENTIALS)

    assert result["type"] == "form"
    assert result["step_id"] == "auth0_headless"
    assert result["errors"] == {"base": "invalid_credentials"}
    assert flow._auth0_state != first_state  # every attempt has its own state
    assert session.closed is True


async def test_network_error_is_cannot_connect(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    flow = _flow()
    _patch_login(monkeypatch, raise_=h.Auth0NetworkError("net"))

    result = await flow.async_step_auth0_headless(_CREDENTIALS)

    assert result["errors"] == {"base": "cannot_connect"}


async def test_rejected_code_exchange_is_reported(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    flow = _flow(_FakeConnection(exchange_error=AudiAuthError("rejected")))
    _patch_login(monkeypatch, code="the-code")

    result = await flow.async_step_auth0_headless(_CREDENTIALS)

    assert result["step_id"] == "auth0_headless"
    assert result["errors"] == {"base": "auth0_auth_failed"}


async def test_reauth_uses_its_own_form_ids() -> None:
    flow = _flow()
    flow._reauth_entry = MagicMock()
    result = await flow.async_step_auth0_headless(None)
    assert result["step_id"] == "reauth_auth0_headless"

    again = await flow.async_step_reauth_auth0_headless(None)
    assert again["step_id"] == "reauth_auth0_headless"


async def test_password_is_not_logged_by_the_flow(
    monkeypatch: pytest.MonkeyPatch,
    session: _FakeSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    flow = _flow()
    _patch_login(monkeypatch, raise_=h.Auth0CaptchaRequired("captcha"))
    await flow.async_step_auth0_headless(_CREDENTIALS)
    assert PW not in caplog.text
    assert EMAIL not in caplog.text
