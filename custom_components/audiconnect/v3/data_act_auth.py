"""Optional Audi owner-portal sign-in; independent of native Audi auth.

Protocol reference: mikrohard/hass-vw-eu-data-act (MIT), api.py and const.py.
No consent grants, browser-cookie import, token exchange or native tokens.
Only the official portal's registered Audi OIDC client and reviewed hosts.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlencode, urljoin, urlsplit, parse_qs

from aiohttp import ClientError
from bs4 import BeautifulSoup

from .quota import QuotaUnavailable
from .data_act import (
    DataActAuthorizationRequired,
    DataActClient,
    DataActUnavailable,
    PORTAL,
    PORTAL_USER_AGENT,
    read_bounded,
)

IDENTITY = "https://identity.vwgroup.io"
CLIENT_ID = "cc29b87a-5e9a-4362-aecf-5adea6b01bbb@apps_vw-dilab_com"
CALLBACK = "/services/callbacklogin"
_MARKETING_PAGE = "/v2/login/ui/marketing-consent"
_MARKETING_SKIP = _MARKETING_PAGE + "/skip"
PORTAL_HOST = urlsplit(PORTAL).hostname
LEGACY_PORTAL_HOST = "eu-data-act.drivesomethinggreater.com"


def _host(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.hostname
        not in (
            "identity.vwgroup.io",
            PORTAL_HOST,
            LEGACY_PORTAL_HOST,
        )
    ):
        raise DataActUnavailable(
            "Unexpected Data Act login destination", reason="unexpected_login_target"
        )
    return parsed.hostname


def _form(html, url, step):
    """Read only the identity provider's actual sign-in form fields."""
    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form")
    fields = {}
    if form is not None:
        for item in form.find_all("input", attrs={"type": "hidden"}):
            if item.get("name") in ("hmac", "relayState", "_csrf"):
                fields[item["name"]] = item.get("value", "")
    match = re.search(r"templateModel\s*:\s*\{", html)
    if match:
        try:
            model, _ = json.JSONDecoder().raw_decode(html[match.end() - 1 :])
        except ValueError:
            model = {}
        if isinstance(model, dict):
            for key in ("hmac", "relayState"):
                if isinstance(model.get(key), str):
                    fields[key] = model[key]
    csrf = re.search(r"csrf_token\s*[:=]\s*['\"]([^'\"]+)['\"]", html)
    if csrf:
        fields.setdefault("_csrf", csrf.group(1))
    action = form.get("action") if form else None
    target = urljoin(url, action or url.split("?", 1)[0])
    if (
        _host(target) != "identity.vwgroup.io"
        or not urlsplit(target).path.startswith("/signin-service/")
        or not urlsplit(target).path.endswith("/login/" + step)
        or not all(fields.get(key) for key in ("hmac", "_csrf"))
    ):
        raise DataActAuthorizationRequired(
            "Data Act interactive authorization required",
            reason="unrecognized_login_form",
        )
    return target, fields


def _combined_form(html, url):
    """Recognize a combined credentials form without authorizing other actions."""
    soup = BeautifulSoup(html, "html.parser")
    forms = soup.find_all("form")
    if len(forms) != 1:
        return None
    form = forms[0]
    if form.find("input", attrs={"name": "hmac"}) or re.search(r'"hmac"\s*:', html):
        return None
    passwords = form.find_all("input", attrs={"name": "password", "type": "password"})
    names = [
        item.get("name")
        for item in form.find_all("input")
        if item.get("name") in {"username", "email", "identifier", "user", "userId"}
        and item.get("type", "text").lower() in {"text", "email"}
    ]
    state = form.find_all("input", attrs={"name": "state", "type": "hidden"})
    if len(passwords) != 1 or len(names) != 1 or len(state) != 1:
        return None
    value = state[0].get("value", "")
    action = form.get("action")
    if not action or not 0 < len(value) <= 4096:
        return None
    target = urljoin(url, action)
    if (
        _host(target) != "identity.vwgroup.io"
        or urlsplit(target).path != "/login/authenticate"
    ):
        raise DataActAuthorizationRequired(
            "Unexpected combined sign-in target", reason="unexpected_login_target"
        )
    return target, names[0], {"state": value}


def _marketing_skip(url):
    """Recognize only the provider's optional Not now flow, never grant consent."""
    parsed = urlsplit(url)
    if (
        _host(url) != "identity.vwgroup.io"
        or parsed.path.rstrip("/") != _MARKETING_PAGE
        or parsed.fragment
    ):
        return None
    query = parse_qs(parsed.query, keep_blank_values=True)
    fields = {}
    for key in ("relayState", "state"):
        values = query.get(key, [])
        if len(values) != 1 or not 0 < len(values[0]) <= 4096:
            return None
        fields[key] = values[0]
    return fields


def _marketing_callback(url):
    parsed = urlsplit(url)
    if _host(url) != "identity.vwgroup.io" or parsed.path.rstrip("/") not in {
        _MARKETING_PAGE,
        "/consent/marketing",
        "/u/consent/marketing",
    }:
        return None
    values = parse_qs(parsed.query).get("callback", [])
    if len(values) != 1:
        return None
    target = urljoin(url, values[0])
    if _host(target) != "identity.vwgroup.io" or urlsplit(target).path not in {
        "/oidc/v1/oauth/client/callback",
        "/oidc/v1/oauth/client/callback/success",
    }:
        raise DataActAuthorizationRequired(
            "Unexpected marketing callback", reason="unexpected_login_target"
        )
    return target


class DataActPortalLogin:
    """Bounded standard owner login on its own cookie jar."""

    def __init__(self, session, email, password, country):
        self.session = session
        self.email = email
        self.password = password
        self.state = f"{country.lower()}__en__AUDI"

    async def _request(self, method, url, quota, data=None, referer=None):
        for _ in range(10):
            host = _host(url)
            parsed = urlsplit(url)
            marketing_skip = method == "POST" and url == IDENTITY + _MARKETING_SKIP
            if method == "POST":
                if marketing_skip:
                    if not referer or data != _marketing_skip(referer):
                        raise DataActAuthorizationRequired(
                            "Unexpected marketing interaction"
                        )
                elif (
                    parsed.path == "/login/authenticate"
                    and host == "identity.vwgroup.io"
                ):
                    if (
                        not referer
                        or _host(referer) != host
                        or not isinstance(data, dict)
                        or "state" not in data
                        or "password" not in data
                    ):
                        raise DataActAuthorizationRequired(
                            "Unexpected combined sign-in request",
                            reason="unexpected_login_target",
                        )
                elif (
                    host != "identity.vwgroup.io"
                    or not parsed.path.startswith("/signin-service/")
                    or not parsed.path.endswith(
                        ("/login/identifier", "/login/authenticate")
                    )
                ):
                    raise DataActAuthorizationRequired(
                        "Unexpected credential destination"
                    )
            if host != "identity.vwgroup.io" and parsed.path not in (
                "/login",
                CALLBACK,
            ):
                raise DataActAuthorizationRequired("Unexpected portal callback")
            if host != "identity.vwgroup.io" and (
                parsed.path == "/login"
                and parse_qs(parsed.query).get("state") != [self.state]
            ):
                raise DataActUnavailable(
                    "Invalid Data Act authorization state", reason="invalid_auth_state"
                )
            headers = {"Referer": referer} if referer else None
            if host != "identity.vwgroup.io":
                headers = {**(headers or {}), "User-Agent": PORTAL_USER_AGENT}
            if marketing_skip:
                headers = {**(headers or {}), "Origin": IDENTITY}
            quota.authorize(datetime.now(UTC))
            async with self.session.request(
                method,
                url,
                data=data,
                headers=headers,
                allow_redirects=False,
            ) as response:
                quota.observe(
                    response.status,
                    response.headers,
                    datetime.now(UTC),
                    allow_redirect=True,
                )
                if response.status in (400, 401, 403):
                    raise DataActAuthorizationRequired(
                        "Data Act sign-in rejected",
                        reason="sign_in_rejected",
                        http_status=response.status,
                    )
                if response.status >= 400:
                    reason = "http_error"
                    if response.status == 429:
                        reason = "rate_limited"
                    elif response.status >= 500:
                        reason = "portal_server_error"
                    raise DataActUnavailable(
                        "Data Act sign-in unavailable",
                        reason=reason,
                        http_status=response.status,
                    )
                if host == PORTAL_HOST and parsed.path == CALLBACK:
                    cookie = response.cookies.get("access_token")
                    if not getattr(cookie, "value", cookie):
                        # A callback need not set the session cookie on this
                        # specific response. Verify with the protected portal
                        # resource using the complete, isolated cookie jar.
                        # Never treat a redirect or anonymous cookie as proof.
                        try:
                            await DataActClient(
                                self.session, quota=quota
                            ).identity_rows(())
                        except DataActUnavailable as err:
                            # This is account sign-in, not VIN access denial.
                            raise DataActUnavailable(
                                "Data Act session verification failed",
                                reason=err.reason,
                                http_status=err.http_status,
                            ) from err
                    return url, None
                if response.status in (301, 302, 303):
                    location = response.headers.get("Location")
                    if not location:
                        raise DataActUnavailable(
                            "Invalid Data Act redirect", reason="unexpected_redirect"
                        )
                    referer, url = url, urljoin(url, location)
                    method, data = "GET", None
                    continue
                raw = await read_bounded(response, 1_000_000)
                return url, raw.decode("utf-8", errors="replace")
        raise DataActUnavailable("Data Act redirect limit", reason="redirect_limit")

    async def authenticate(self, quota):
        try:
            async with asyncio.timeout(45):
                query = urlencode(
                    {
                        "client_id": CLIENT_ID,
                        "response_type": "code",
                        "scope": "openid cars profile",
                        "state": self.state,
                        "redirect_uri": PORTAL + "/login",
                        "prompt": "login",
                    }
                )
                url, html = await self._request(
                    "GET", IDENTITY + "/oidc/v1/authorize?" + query, quota
                )
                combined = _combined_form(html or "", url)
                if combined is not None:
                    target, identifier, fields = combined
                    fields[identifier] = self.email
                    fields["password"] = self.password
                else:
                    target, fields = _form(html or "", url, "identifier")
                    fields["email"] = self.email
                    url, html = await self._request("POST", target, quota, fields, url)
                    target, fields = _form(html or "", url, "authenticate")
                    fields.update(email=self.email, password=self.password)
                url, html = await self._request("POST", target, quota, fields, url)
                skip = _marketing_skip(url)
                if skip is not None:
                    url, html = await self._request(
                        "POST", IDENTITY + _MARKETING_SKIP, quota, skip, url
                    )
                elif callback := _marketing_callback(url):
                    url, html = await self._request("GET", callback, quota, referer=url)
                if urlsplit(url).path != CALLBACK or html is not None:
                    raise DataActAuthorizationRequired(
                        "Data Act interactive authorization required",
                        reason="interactive_authorization_required",
                    )
        except QuotaUnavailable as err:
            raise DataActUnavailable(
                "Data Act sign-in deferred", reason="rate_limited"
            ) from err
        except (ClientError, OSError, TimeoutError, ValueError, RuntimeError) as err:
            if isinstance(err, DataActUnavailable):
                raise
            raise DataActUnavailable(
                "Data Act sign-in unavailable",
                reason="timeout"
                if isinstance(err, TimeoutError)
                else "transport_error",
            ) from err
