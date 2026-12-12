"""Headless myAudi sign-in: e-mail + password, no browser, no pasted callback.

The interactive Auth0 sign-in asks the owner to open a link, sign in, and copy a
``localhost`` address that fails to load back into Home Assistant. This module
fetches that very same authorization code without a browser, by driving the
Auth0 Universal Login page with the owner's e-mail and password. The code is
then handed to the unchanged PKCE exchange (``login_with_auth0_code``), so the
result is identical to a browser sign-in: a refresh token and **no stored
password**.

Origin and credit
-----------------
This is a port of the headless Audi sign-in that was designed, measured and
shipped in *VW Group Connect* (``vwgroup-connect-ha``) by Prash Balan
(@its-me-prash):

* project:  https://github.com/its-me-prash/vwgroup-connect-ha
* original: ``custom_components/vag_connect/cariad/auth/_auth0.py``
  (``Auth0HeadlessLogin`` and the ACUL helpers), added in
  https://github.com/its-me-prash/vwgroup-connect-ha/pull/2377
* tracking issue of the sign-in work there:
  https://github.com/its-me-prash/vwgroup-connect-ha/issues/1712
* the original was verified end to end once on a real EU myAudi account on
  2026-12-10: no browser, no captcha, attestation-free code exchange.

What the original work found, and what this module relies on, is credited to
that project:

* the VW Group tenant serves the **combined** ``/u/login`` screen, so e-mail and
  password go in **one** POST. Posting the identifier-first split makes the
  resume step reject the login ("User identifier prompt skipped");
* a captcha is a wall only when the **ACUL context** of the page carries one.
  Every Auth0 login page mentions "captcha" in its JavaScript, so deciding on
  the keyword aborts logins that would have succeeded;
* an ACUL passkey-enrollment screen can be declined (``abort-passkey-enrollment``)
  and the sign-in continues.

Copyright 2026 Prash Balan (@its-me-prash). The original is published under the
AGPL-3.0-or-later in VW Group Connect; this port is contributed to this
repository by its copyright holder under this repository's MIT License.

Behaviour in this integration
-----------------------------
* The password is POSTed over TLS to the tenant and never logged, stored or
  returned; neither are the e-mail, the authorization code or the OAuth state.
  Log lines carry host, path and HTTP status only.
* Anything the headless flow cannot clear (a real captcha, an unknown screen,
  the identifier-first screen) raises :class:`Auth0HeadlessUnavailable`, and the
  config flow hands over to the browser sign-in, which has no such wall.
* Unlike the original, this port also checks the OAuth ``state`` of the
  callback it receives.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout

_LOGGER = logging.getLogger(__name__)

# Same myAudi app identity the original measured its live sign-in with. Changing
# it changes what the login page sees, so re-measure before touching it.
_USER_AGENT: Final = "Android/5.10.1 (Build 800345183.2611170047) Android/13"
_REQUEST_TIMEOUT_S: Final = 30
_REDIRECT_STATUSES: Final = (301, 302, 303, 307, 308)
_ACUL_BLOB: Final = re.compile(r'atob\("([A-Za-z0-9+/=]+)"')


class Auth0HeadlessUnavailable(RuntimeError):
    """The headless sign-in could not complete on this account.

    Raised for a captcha, a passkey screen that would not decline, an unknown
    screen or any other wall the headless flow cannot clear. Never raised for a
    wrong password (that is :class:`Auth0InvalidCredentials`). The config flow
    catches it and falls back to the browser sign-in.
    """


class Auth0CaptchaRequired(Auth0HeadlessUnavailable):
    """A real ACUL captcha stands in front of the login."""


class Auth0InvalidCredentials(Exception):
    """Auth0 rejected the e-mail or the password."""


class Auth0NetworkError(Exception):
    """A request failed on the network; the same attempt may simply be retried."""


def _acul_context(html: str) -> dict[str, Any] | None:
    """Decode the base64 ACUL/transaction blob Auth0 embeds as ``atob("...")``.

    The page's real state lives here, not in its visible markup: the screen name,
    the transaction state and whether a captcha is actually required. Returns
    ``None`` when the blob is absent or will not decode.
    """
    match = _ACUL_BLOB.search(html or "")
    if not match:
        return None
    try:
        context = json.loads(base64.b64decode(match.group(1)).decode("utf-8"))
    except ValueError:  # bad base64, bad UTF-8 and bad JSON are all ValueErrors
        return None
    return context if isinstance(context, dict) else None


def _acul_screen_name(url: str, html: str) -> str | None:
    """The ACUL screen name: the context's ``screen.name``, else the ``/u/`` path.

    For example ``login``, ``login-id`` or ``passkey-enrollment``.
    """
    context = _acul_context(html)
    if context is not None:
        screen = context.get("screen")
        name = screen.get("name") if isinstance(screen, dict) else None
        if isinstance(name, str) and name:
            return name
    path = urlsplit(url).path
    if "/u/" in path:
        segment = path.split("/u/", 1)[1].split("/", 1)[0]
        if segment:
            return segment
    return None


def _acul_captcha_present(html: str) -> bool:
    """True only when the ACUL context carries a captcha to solve.

    The keyword alone is not a wall: every Auth0 login page mentions "captcha" in
    its JavaScript. The real signal is ``screen.captcha`` with an image, a
    provider or a site key in the decoded context.
    """
    context = _acul_context(html)
    screen = context.get("screen") if context is not None else None
    captcha = screen.get("captcha") if isinstance(screen, dict) else None
    if isinstance(captcha, dict):
        return bool(
            captcha.get("image")
            or captcha.get("provider")
            or captcha.get("siteKey")
            or captcha.get("sitekey")
        )
    return False


def _page_marker(html: str) -> str:
    """A short, secret-free description of a rendered page for a log line.

    Only the ``<title>`` and a few wall keywords, never the body, the URL, the
    e-mail or a form value, so a stuck login says where it stopped without
    putting anything sensitive into a log.
    """
    title = ""
    match = re.search(
        r"<title[^>]*>(.*?)</title>", html or "", re.IGNORECASE | re.DOTALL
    )
    if match:
        title = re.sub(r"\s+", " ", match.group(1)).strip()[:80]
    lowered = (html or "").lower()
    markers = [
        keyword
        for keyword in (
            "captcha",
            "recaptcha",
            "hcaptcha",
            "consent",
            "robot",
            "challenge",
            "verify",
            "blocked",
            "forbidden",
            "are you human",
        )
        if keyword in lowered
    ]
    parts = []
    if title:
        parts.append(f"title={title!r}")
    if markers:
        parts.append("markers=" + ",".join(markers))
    return "; ".join(parts) if parts else "no title/markers"


class Auth0HeadlessLogin:
    """Drive the Auth0 Universal Login page to an authorization code.

    Ported from ``Auth0HeadlessLogin`` in VW Group Connect by @its-me-prash:
    https://github.com/its-me-prash/vwgroup-connect-ha/pull/2377

    Use it with a **session of its own** (its own cookie jar): the sign-in relies
    on the cookies the login pages set, and they must not mix with the cookies
    of the shared Home Assistant session. The PKCE verifier stays with the
    caller, which owns the code exchange; this class never sees it.
    """

    _SETTLE_S: Final = 2.5  # the login service needs a moment after the credential POST
    _MAX_BODY: Final = 200_000
    _MAX_HOPS: Final = 12
    _ACUL_SDK: Final = "@auth0/auth0-acul-js@1.2.0"
    _FORM_HEADERS: Final = {
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": _USER_AGENT,
    }
    _GET_HEADERS: Final = {"User-Agent": _USER_AGENT}
    _JS_FLAGS: Final = {
        "js-available": "true",
        "webauthn-available": "false",
        "is-brave": "false",
        "webauthn-platform-available": "false",
    }

    def __init__(self, session: ClientSession) -> None:
        self._session = session

    async def _request(
        self,
        method: str,
        url: str,
        *,
        data: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """One request WITHOUT following redirects; cookies ride the session.

        Returns ``(status, location, body)``.
        """
        try:
            async with self._session.request(
                method,
                url,
                data=data,
                headers=dict(headers or {}),
                allow_redirects=False,
                timeout=ClientTimeout(total=_REQUEST_TIMEOUT_S),
            ) as response:
                body = (await response.text(errors="replace"))[: self._MAX_BODY]
                return response.status, response.headers.get("Location", "") or "", body
        except (ClientError, TimeoutError, OSError) as err:
            raise Auth0NetworkError(
                f"Auth0 headless sign-in: request failed ({type(err).__name__})"
            ) from err

    @staticmethod
    def _code_in(location: str, callback: str, state: str) -> str | None:
        """The ``code`` of a redirect ``Location`` that is the registered callback.

        Matches on the callback's path only, never echoing the query (which
        carries the code and the state), and accepts the code only for the OAuth
        ``state`` of this attempt.
        """
        if not location or location.split("?", 1)[0].split("#", 1)[0] != callback:
            return None
        query = parse_qs(urlsplit(location).query)
        codes = query.get("code")
        if not codes:
            return None
        returned = (query.get("state") or [""])[0]
        if not returned or not secrets.compare_digest(returned, state):
            raise Auth0HeadlessUnavailable("callback state does not match")
        return codes[0]

    async def _skip_passkey(self, url: str, html: str) -> str | None:
        """Decline a passkey-enrollment screen; return the Location to resume at.

        Re-POSTs the screen's own transaction state with
        ``action=abort-passkey-enrollment``.
        """
        context = _acul_context(html)
        if context is None:
            return None
        state = (context.get("transaction") or {}).get("state")
        if not state:
            return None
        form = dict((context.get("untrustedData") or {}).get("submittedFormData") or {})
        form.update(
            {
                "state": state,
                "action": "abort-passkey-enrollment",
                "acul-sdk": self._ACUL_SDK,
            }
        )
        status, location, _ = await self._request(
            "POST",
            url,
            data=urlencode(form),
            headers={**self._FORM_HEADERS, "acul-sdk": self._ACUL_SDK},
        )
        return location if status in _REDIRECT_STATUSES and location else None

    async def _follow_to_code(
        self, location: str, base: str, callback: str, state: str
    ) -> str:
        """Walk the resume chain (cookies carried by the session) to the code.

        Declines a passkey screen and carries on; a real captcha or any other
        rendered page is the wall and raises. Logs each hop as host, path and
        status only, never the query that carries the state or the code.
        """
        current = base
        for _ in range(self._MAX_HOPS):
            if not location:
                raise Auth0HeadlessUnavailable("resume chain stopped with no next step")
            code = self._code_in(location, callback, state)
            if code:
                return code
            target = urljoin(current, location)
            if target.split("?", 1)[0] == callback:
                code = self._code_in(target, callback, state)
                if code:
                    return code
                raise Auth0HeadlessUnavailable("reached the callback without a code")
            status, next_location, body = await self._request(
                "GET", target, headers=self._GET_HEADERS
            )
            where = urlsplit(target)
            _LOGGER.debug(
                "Auth0 headless: chain %s%s -> HTTP %d",
                where.hostname,
                where.path,
                status,
            )
            if status in _REDIRECT_STATUSES:
                current, location = target, next_location
                continue
            if status == 200:
                screen = _acul_screen_name(target, body)
                if screen and "passkey" in screen:
                    resumed = await self._skip_passkey(target, body)
                    if resumed:
                        current, location = target, resumed
                        continue
                    raise Auth0HeadlessUnavailable(
                        "passkey-enrollment decline did not resume"
                    )
                if _acul_captcha_present(body):
                    raise Auth0CaptchaRequired(
                        f"captcha in the resume chain; {_page_marker(body)}"
                    )
                raise Auth0HeadlessUnavailable(
                    "resume chain reached an unclearable page "
                    f"(screen={screen or '?'}; {_page_marker(body)})"
                )
            raise Auth0HeadlessUnavailable(
                f"resume chain stopped with HTTP {status} at "
                f"{where.hostname}{where.path}"
            )
        raise Auth0HeadlessUnavailable("resume chain did not reach the callback")

    async def login(
        self,
        authorize_url: str,
        *,
        redirect_uri: str,
        state: str,
        email: str,
        password: str,
    ) -> str:
        """Sign in with e-mail and password and return an authorization code.

        ``authorize_url`` is the one built for this attempt; the PKCE challenge
        and ``state`` it carries must match the verifier the caller keeps for the
        exchange and the ``state`` passed here. ``redirect_uri`` is the callback
        the client registers.

        Raises :class:`Auth0InvalidCredentials` for a wrong e-mail or password,
        :class:`Auth0CaptchaRequired` / :class:`Auth0HeadlessUnavailable` for a
        captcha or any wall the headless flow cannot clear (the caller then falls
        back to the browser sign-in), and :class:`Auth0NetworkError` when a
        request fails. The code is single use and bound to the PKCE verifier.
        """
        callback = redirect_uri.split("?", 1)[0]
        parts = urlsplit(authorize_url)
        base = f"{parts.scheme}://{parts.netloc}"

        # 1) GET /authorize without redirects: the login screen's Location and the
        #    Auth0 transaction state. A live SSO session can answer with the code
        #    straight away, with no form to fill.
        status, location, body = await self._request(
            "GET", authorize_url, headers=self._GET_HEADERS
        )
        if not location:
            _LOGGER.debug(
                "Auth0 headless: /authorize did not redirect (HTTP %d; %s)",
                status,
                _page_marker(body),
            )
            raise Auth0HeadlessUnavailable(
                f"/authorize did not reach a login screen (HTTP {status})"
            )
        code = self._code_in(location, callback, state)
        if code:
            return code
        auth0_state = (parse_qs(urlsplit(location).query).get("state") or [""])[0]

        # 2) Render the login screen so the transaction is initialised. Its path
        #    tells the combined screen (/u/login) from identifier-first
        #    (/u/login/identifier).
        screen_url = urljoin(base, location)
        status, next_location, body = await self._request(
            "GET", screen_url, headers=self._GET_HEADERS
        )
        hops = 0
        while status in _REDIRECT_STATUSES and next_location and hops < 4:
            screen_url = urljoin(screen_url, next_location)
            status, next_location, body = await self._request(
                "GET", screen_url, headers=self._GET_HEADERS
            )
            hops += 1
        screen_path = urlsplit(screen_url).path
        auth0_state = (
            parse_qs(urlsplit(screen_url).query).get("state") or [auth0_state]
        )[0]
        if status == 200 and _acul_captcha_present(body):
            raise Auth0CaptchaRequired(
                f"captcha at the login screen; {_page_marker(body)}"
            )
        if not auth0_state:
            raise Auth0HeadlessUnavailable(
                "no login-transaction state in the authorize redirect"
            )
        if "/u/login/identifier" in screen_path:
            # Identifier-first. The VW Group tenant serves the combined screen; if
            # it ever presents this one, the browser sign-in is the proven path
            # rather than a second, unproven POST sequence here.
            raise Auth0HeadlessUnavailable(
                "tenant presented the identifier-first login; use the browser sign-in"
            )

        # 3) COMBINED login: e-mail and password in ONE POST to /u/login.
        form = urlencode(
            {
                "state": auth0_state,
                "username": email,
                "password": password,
                "action": "default",
                **self._JS_FLAGS,
            }
        )
        login_url = f"{base}/u/login?{urlencode({'state': auth0_state})}"
        status, location, body = await self._request(
            "POST", login_url, data=form, headers=self._FORM_HEADERS
        )
        if status in (400, 401):
            # A rejected POST can carry a captcha page: that is a wall for the
            # browser sign-in, not a wrong password.
            if _acul_captcha_present(body):
                raise Auth0CaptchaRequired(
                    f"captcha after the login POST (HTTP {status}); "
                    f"{_page_marker(body)}"
                )
            raise Auth0InvalidCredentials("Auth0 rejected the e-mail or the password")
        if status == 200:
            if _acul_captcha_present(body):
                raise Auth0CaptchaRequired(
                    f"captcha at the login step; {_page_marker(body)}"
                )
            screen = _acul_screen_name(login_url, body)
            if screen and "passkey" in screen:
                location = await self._skip_passkey(login_url, body) or ""
                if not location:
                    raise Auth0HeadlessUnavailable(
                        "passkey-enrollment decline did not resume"
                    )
            else:
                _LOGGER.debug(
                    "Auth0 headless: login step rendered a page (screen=%s; %s)",
                    screen or "?",
                    _page_marker(body),
                )
                raise Auth0HeadlessUnavailable(
                    f"login step did not redirect (screen={screen or '?'})"
                )
        elif status not in _REDIRECT_STATUSES or not location:
            raise Auth0HeadlessUnavailable(f"login POST returned HTTP {status}")

        # 4) Settle, then follow the resume chain to the callback's ?code=.
        await asyncio.sleep(self._SETTLE_S)
        return await self._follow_to_code(location, base, callback, state)
