"""Optional Audi owner-portal sign-in; independent of native Audi auth.

Protocol references: mikrohard/hass-vw-eu-data-act and TommiG1/HA_VAG-EU-Data-Act
v0.7.0 (MIT); portal-start/nonce behavior from the confirmed December migration.
No consent grants, browser-cookie import, token exchange or native tokens.
Only the official portal's registered Audi OIDC client and reviewed hosts.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urljoin, urlsplit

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
GROUP_IDENTITY = "https://group.identity.vwgroup.io"
_IDENTITY_HOSTS = frozenset(
    {urlsplit(IDENTITY).hostname, urlsplit(GROUP_IDENTITY).hostname}
)
_AUTH_START = "/services/redirect/authentication"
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
        or parsed.hostname not in (*_IDENTITY_HOSTS, PORTAL_HOST, LEGACY_PORTAL_HOST)
    ):
        raise DataActUnavailable(
            "Unexpected Data Act login destination", reason="unexpected_login_target"
        )
    return parsed.hostname


def _portal_target(location):
    """Use only the portal-issued Audi authorization request, including its nonce."""
    target = urljoin(PORTAL, location)
    if _host(target) == PORTAL_HOST:
        parsed = urlsplit(target)
        redirects = parse_qs(parsed.query).get("redirect", [])
        if not parsed.path.endswith("/redirect.html") or len(redirects) != 1:
            raise DataActUnavailable(
                "Invalid portal login redirect", reason="portal_start_invalid_redirect"
            )
        target = redirects[0]
    host = _host(target)
    parsed = urlsplit(target)
    query = parse_qs(parsed.query)
    state = query.get("state", [])
    if (
        host not in _IDENTITY_HOSTS
        or parsed.path not in {"/authorize", "/oidc/v1/authorize"}
        or parsed.fragment
        or query.get("response_type") != ["code"]
        or query.get("redirect_uri")
        not in ([PORTAL + "/login"], ["https://" + LEGACY_PORTAL_HOST + "/login"])
        or len(query.get("client_id", [])) != 1
        or len(state) != 1
        or not re.fullmatch(r"[a-z]{2}__[a-z]{2}__AUDI", state[0])
        or (
            host == urlsplit(GROUP_IDENTITY).hostname
            and len(query.get("nonce", [])) != 1
        )
    ):
        raise DataActUnavailable(
            "Invalid portal authorization request",
            reason="portal_start_invalid_redirect",
        )
    return target, state[0]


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
        _host(target) not in _IDENTITY_HOSTS
        or _host(target) != _host(url)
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
    auth0 = urlsplit(url).path == "/u/login"
    forms = soup.find_all("form")
    if auth0:
        forms = [
            form
            for form in forms
            if form.find("input", attrs={"name": "username"})
            and form.find("input", attrs={"name": "password"})
        ]
    if len(forms) != 1:
        return None
    form = forms[0]
    if form.find("input", attrs={"name": "hmac"}) or re.search(r'"hmac"\s*:', html):
        return None
    passwords = form.find_all("input", attrs={"name": "password"})
    passwords = [
        item
        for item in passwords
        if item.get("type", "password" if auth0 else "").lower() == "password"
    ]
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
    if not 0 < len(value) <= 4096:
        return None
    if auth0:
        # Universal Login expects its opaque state in both URL and form.
        if (
            names != ["username"]
            or parse_qs(urlsplit(url).query).get("state") != [value]
            or (action and urljoin(url, action) != url)
        ):
            raise DataActAuthorizationRequired(
                "Unrecognized Universal Login form", reason="unrecognized_login_form"
            )
        target = url
        fields = {"state": value, "action": "default"}
    else:
        if not action:
            return None
        target = urljoin(url, action)
        fields = {"state": value}
    if (
        _host(target) not in _IDENTITY_HOSTS
        or _host(target) != _host(url)
        or urlsplit(target).path not in {"/login/authenticate", "/u/login"}
    ):
        raise DataActAuthorizationRequired(
            "Unexpected combined sign-in target", reason="unexpected_login_target"
        )
    return target, names[0], fields


def _marketing_skip(url):
    """Recognize only the provider's optional Not now flow, never grant consent."""
    parsed = urlsplit(url)
    if (
        _host(url) not in _IDENTITY_HOSTS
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
    if _host(url) not in _IDENTITY_HOSTS or parsed.path.rstrip("/") not in {
        _MARKETING_PAGE,
        "/consent/marketing",
        "/u/consent/marketing",
    }:
        return None
    values = parse_qs(parsed.query).get("callback", [])
    if len(values) != 1:
        return None
    target = urljoin(url, values[0])
    if _host(target) != _host(url) or urlsplit(target).path not in {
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
        self.country = country.lower()
        self.state = f"{self.country}__en__AUDI"

    async def _authorize_target(self, quota):
        """Start the portal's own login; its initial response binds the nonce."""
        start = PORTAL + _AUTH_START + "?brand=AUDI&method=login"
        referer = f"{PORTAL}/{self.country}/en/login.html"
        quota.authorize(datetime.now(UTC))
        async with self.session.request(
            "GET",
            start,
            data=None,
            headers={"Referer": referer, "User-Agent": PORTAL_USER_AGENT},
            allow_redirects=False,
        ) as response:
            status = response.status
            quota.observe(
                status, response.headers, datetime.now(UTC), allow_redirect=True
            )
            if status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                target, self.state = _portal_target(response.headers["Location"])
                return target
            # A migrated Audi account cannot complete the old synthetic
            # authorize request without the portal's nonce. Do not retry
            # credentials against a guessed identity provider.
            raise DataActUnavailable(
                "Data Act portal login start unavailable",
                reason="rate_limited" if status == 429 else "portal_start_unavailable",
                http_status=status,
            )

    async def _request(self, method, url, quota, data=None, referer=None):
        for _ in range(10):
            host = _host(url)
            parsed = urlsplit(url)
            marketing_skip = (
                method == "POST"
                and host in _IDENTITY_HOSTS
                and parsed.path == _MARKETING_SKIP
                and not parsed.query
                and not parsed.fragment
            )
            if method == "POST":
                if marketing_skip:
                    if (
                        not referer
                        or _host(referer) != host
                        or data != _marketing_skip(referer)
                    ):
                        raise DataActAuthorizationRequired(
                            "Unexpected marketing interaction"
                        )
                elif (
                    parsed.path in {"/login/authenticate", "/u/login"}
                    and host in _IDENTITY_HOSTS
                ):
                    if (
                        not referer
                        or _host(referer) != host
                        or not isinstance(data, dict)
                        or "state" not in data
                        or "password" not in data
                        or (
                            parsed.path == "/u/login"
                            and (
                                url != referer
                                or parse_qs(parsed.query).get("state")
                                != [data["state"]]
                                or data.get("action") != "default"
                            )
                        )
                    ):
                        raise DataActAuthorizationRequired(
                            "Unexpected combined sign-in request",
                            reason="unexpected_login_target",
                        )
                elif (
                    host not in _IDENTITY_HOSTS
                    or not referer
                    or _host(referer) != host
                    or not parsed.path.startswith("/signin-service/")
                    or not parsed.path.endswith(
                        ("/login/identifier", "/login/authenticate")
                    )
                ):
                    raise DataActAuthorizationRequired(
                        "Unexpected credential destination"
                    )
            if host not in _IDENTITY_HOSTS and parsed.path not in (
                "/login",
                CALLBACK,
            ):
                raise DataActAuthorizationRequired("Unexpected portal callback")
            if host not in _IDENTITY_HOSTS and (
                parsed.path == "/login"
                and parse_qs(parsed.query).get("state") != [self.state]
            ):
                raise DataActUnavailable(
                    "Invalid Data Act authorization state", reason="invalid_auth_state"
                )
            headers = {"Referer": referer} if referer else None
            if host not in _IDENTITY_HOSTS:
                headers = {**(headers or {}), "User-Agent": PORTAL_USER_AGENT}
            if marketing_skip:
                headers = {**(headers or {}), "Origin": f"https://{host}"}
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
                target = await self._authorize_target(quota)
                url, html = await self._request("GET", target, quota)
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
                        "POST",
                        f"https://{_host(url)}" + _MARKETING_SKIP,
                        quota,
                        skip,
                        url,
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
