"""The headless sign-in must not run on a Home Assistant client session.

``async_create_clientsession`` adds Home Assistant's SSRF redirect middleware,
which rejects a redirect from a remote host to ``localhost``. The last hop of the
sign-in is exactly that: ``http://localhost:8080/myaudi-callback?code=...``. The
unit tests in ``test_auth0_headless.py`` replace the session with a fake, so they
cannot see this. These tests run the real driver and the real config-flow step
against a small local login server, over real aiohttp sessions.

The fake login host (``login.test``) resolves to 127.0.0.1 through a custom
resolver, so the middleware sees a remote origin, as it does in production.
"""

from __future__ import annotations

import base64
import json
import socket
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver
from aiohttp.test_utils import TestServer

from custom_components.audiconnect import auth0_headless as h
from custom_components.audiconnect import config_flow as cf
from custom_components.audiconnect.const import (
    CONF_PASSWORD,
    CONF_REGION,
    CONF_USERNAME,
)

STATE = "ST"
EMAIL = "owner@example.invalid"
PW = "correct-horse-battery-SECRET-7f3a"
HOST = "login.test"
CALLBACK = "http://localhost:8080/myaudi-callback"


class _LoopbackResolver(AbstractResolver):
    """Resolve every name to 127.0.0.1, so a fake host reaches the local server."""

    async def resolve(
        self, host: str, port: int = 0, family: int = socket.AF_INET
    ) -> list[dict[str, Any]]:
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": 0,
            }
        ]

    async def close(self) -> None:
        return None


def _login_page() -> str:
    blob = base64.b64encode(json.dumps({"screen": {"name": "login"}}).encode()).decode()
    return f'<html><script>window.__acul=atob("{blob}")</script></html>'


def _login_app() -> web.Application:
    async def authorize(request: web.Request) -> web.Response:
        raise web.HTTPFound(f"/u/login?state={STATE}")

    async def login_get(request: web.Request) -> web.Response:
        return web.Response(text=_login_page(), content_type="text/html")

    async def login_post(request: web.Request) -> web.Response:
        raise web.HTTPFound(f"/authorize/resume?state={STATE}")

    async def resume(request: web.Request) -> web.Response:
        raise web.HTTPFound(f"{CALLBACK}?code=REAL_CODE&state={STATE}")

    app = web.Application()
    app.router.add_get("/authorize", authorize)
    app.router.add_get("/u/login", login_get)
    app.router.add_post("/u/login", login_post)
    app.router.add_get("/authorize/resume", resume)
    return app


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(h.Auth0HeadlessLogin, "_SETTLE_S", 0)


@pytest.fixture
async def authorize_url() -> AsyncIterator[str]:
    server = TestServer(_login_app(), host="127.0.0.1")
    await server.start_server()
    try:
        yield f"http://{HOST}:{server.port}/authorize?state={STATE}"
    finally:
        await server.close()


def _connector() -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector(resolver=_LoopbackResolver(), use_dns_cache=False)


def _ha_middleware() -> Any:
    helpers = pytest.importorskip("homeassistant.helpers.aiohttp_client")
    middleware = getattr(helpers, "_ssrf_redirect_middleware", None)
    if middleware is None:
        pytest.skip("this Home Assistant has no SSRF redirect middleware")
    return middleware


async def _drive(session: aiohttp.ClientSession, authorize_url: str) -> str:
    return await h.Auth0HeadlessLogin(session).login(
        authorize_url, redirect_uri=CALLBACK, state=STATE, email=EMAIL, password=PW
    )


async def test_a_plain_session_reaches_the_callback_code(authorize_url: str) -> None:
    async with aiohttp.ClientSession(connector=_connector()) as session:
        assert await _drive(session, authorize_url) == "REAL_CODE"


async def test_the_home_assistant_redirect_middleware_blocks_the_last_hop(
    authorize_url: str,
) -> None:
    """Positive control: with Home Assistant's middleware this very run fails.

    It proves the fake server reproduces the production redirect, so the passing
    run above is a real result and not a harness that never redirects.
    """
    middleware = _ha_middleware()
    async with aiohttp.ClientSession(
        connector=_connector(), middlewares=(middleware,)
    ) as session:
        with pytest.raises(h.Auth0NetworkError) as raised:
            await _drive(session, authorize_url)
    assert "blocked address" in repr(raised.value.__cause__)


class _Connection:
    def __init__(self, authorize_url: str) -> None:
        self._authorize_url = authorize_url
        self.exchange: tuple[str, str] | None = None

    async def get_auth0_authorization_url(self, code_challenge: str, state: str) -> str:
        # The flow's own state is the one the server must see come back.
        return f"{self._authorize_url.split('?', 1)[0]}?state={state}"

    async def login_with_auth0_code(self, code: str, verifier: str) -> None:
        self.exchange = (code, verifier)


async def test_the_config_flow_step_signs_in_over_its_own_session(
    monkeypatch: pytest.MonkeyPatch, authorize_url: str
) -> None:
    """The flow step must not use ``async_create_clientsession``: run it for real."""
    opened: list[aiohttp.ClientSession] = []

    def _session() -> aiohttp.ClientSession:
        session = aiohttp.ClientSession(connector=_connector())
        opened.append(session)
        return session

    monkeypatch.setattr(cf, "ClientSession", _session)

    class _Flow(cf.AudiConfigFlow):
        async def _async_prepare_auth0_attempt(self) -> bool:
            self._auth0_state = STATE
            self._auth0_verifier = "verifier"
            self._auth0_authorization_url = authorize_url
            return True

    connection = _Connection(authorize_url)
    flow = _Flow()
    flow._connection = connection  # type: ignore[assignment]
    flow._flow_data = {CONF_REGION: "DE"}

    async def _finish() -> dict[str, str]:
        return {"type": "create_entry"}

    monkeypatch.setattr(flow, "_finish_token_login", _finish)

    result = await flow.async_step_auth0_headless(
        {CONF_USERNAME: EMAIL, CONF_PASSWORD: PW}
    )

    assert result == {"type": "create_entry"}
    assert connection.exchange == ("REAL_CODE", "verifier")
    # The session was really closed, not handed to a close() that only warns.
    assert len(opened) == 1
    assert opened[0].closed is True
    # And it is a plain session: no Home Assistant middleware on it.
    assert not opened[0]._middlewares
