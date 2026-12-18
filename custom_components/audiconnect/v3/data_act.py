"""EU Data Act read protocol: an independently authorized portal session only.

No login, consent creation, credential exchange, vehicle actions, scheduler or
HA entities here. The existing API owner supplies the authorized session.
Portal route shapes and field identities are evidence from the documented
research; they are not a public stable API contract.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from aiohttp import ClientError

from .quota import QuotaUnavailable, RateLimit

PORTAL = "https://eu-data-act.vwgroup-datahub.com"
PORTAL_USER_AGENT = "HA_audiconnect"
IDENTITY_OPERATION = "eu_data_act.identity.vehicles"
MAX_ZIP_BYTES = 5_000_000
MAX_JSON_BYTES = 10_000_000
MAX_FIELDS = 10000
_VIN = re.compile(r"[A-Za-z0-9]{17}")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_FILENAME = re.compile(r"[A-Za-z0-9_.-]{1,180}\.zip", re.IGNORECASE)


class DataActUnavailable(RuntimeError):
    """Bounded optional provider failure; never shared-account reauthentication."""

    def __init__(self, message, *, reason="unavailable", http_status=None):
        super().__init__(message)
        self.reason = reason
        self.http_status = http_status
        self.stage = None

    def evidence(self):
        """Controlled metadata only, never raw exception text."""
        return {
            "stage": self.stage or "delivery",
            "reason": self.reason,
            "http_status": self.http_status,
        }


class DataActAuthorizationRequired(DataActUnavailable):
    """User interaction required; never retry credentials automatically."""


class DataActVehicleDenied(DataActUnavailable):
    """Explicit refusal of a vehicle-scoped portal resource."""


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone(UTC) if stamp.tzinfo is not None else None


def subscription_identifier(payload, now):
    """Select an unambiguous active continuous request from reviewed envelopes."""
    if payload is None:
        return None
    if isinstance(payload, dict):
        wrappers = [
            payload[key] for key in ("items", "requests", "data") if key in payload
        ]
        if len(wrappers) > 1 or (wrappers and not isinstance(wrappers[0], list)):
            raise DataActUnavailable(
                "Invalid subscription metadata", reason="invalid_schema"
            )
        rows = wrappers[0] if wrappers else [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        raise DataActUnavailable(
            "Invalid subscription metadata", reason="invalid_schema"
        )
    if len(rows) > 2000 or any(not isinstance(row, dict) for row in rows):
        raise DataActUnavailable(
            "Invalid subscription descriptors", reason="invalid_schema"
        )
    active = set()
    for row in rows:
        frequency = row.get("Frequency", row.get("frequency"))
        if frequency is not None and str(frequency).lower() != "15mins":
            continue
        if frequency is None and (len(rows) != 1 or not isinstance(payload, dict)):
            continue
        state = row.get("Status") or row.get("State") or row.get("RequestState")
        if isinstance(state, str) and state.upper() in {
            "EXPIRED",
            "INACTIVE",
            "COMPLETED",
            "CANCELLED",
            "CANCELED",
            "CLOSED",
            "FINISHED",
            "TERMINATED",
        }:
            continue
        ends = [
            _timestamp(row[key])
            for key in (
                "EndDate",
                "ExpiryDate",
                "ExpiresAt",
                "ValidUntil",
                "ExpirationDate",
                "ValidTo",
            )
            if key in row and row[key]
        ]
        if any(end is not None and end <= now for end in ends):
            continue
        identifiers = {
            row[key]
            for key in ("Identifier", "identifier", "dataRequestId")
            if isinstance(row.get(key), str) and _IDENTIFIER.fullmatch(row[key])
        }
        if row and not identifiers:
            raise DataActUnavailable(
                "Missing or malformed subscription identifier", reason="invalid_schema"
            )
        if len(identifiers) > 1:
            raise DataActUnavailable(
                "Conflicting subscription identifiers", reason="ambiguous_subscription"
            )
        active.update(identifiers)
    if len(active) > 1:
        raise DataActUnavailable(
            "Multiple active subscriptions", reason="ambiguous_subscription"
        )
    return next(iter(active), None)


def decode_dataset(raw: bytes, vin: str) -> dict[str, Any]:
    """Never extract files; accept one bounded JSON member for the selected VIN."""
    if len(raw) > MAX_ZIP_BYTES or not _VIN.fullmatch(vin):
        raise DataActUnavailable(
            "Invalid Data Act dataset envelope", reason="invalid_schema"
        )
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1:
                raise DataActUnavailable(
                    "Unexpected Data Act archive layout", reason="invalid_schema"
                )
            member = members[0]
            name = PurePosixPath(member.filename)
            if (
                member.is_dir()
                or len(name.parts) != 1
                or "\\" in member.filename
                or name.suffix.lower() != ".json"
                or member.file_size > MAX_JSON_BYTES
            ):
                raise DataActUnavailable(
                    "Invalid Data Act archive member", reason="invalid_schema"
                )
            with archive.open(member) as stream:
                decoded = stream.read(MAX_JSON_BYTES + 1)
                if len(decoded) > MAX_JSON_BYTES:
                    raise DataActUnavailable(
                        "Data Act member too large", reason="response_too_large"
                    )
                payload = json.loads(decoded)
    except (zipfile.BadZipFile, ValueError, RuntimeError, OSError) as err:
        raise DataActUnavailable(
            "Invalid Data Act dataset", reason="invalid_schema"
        ) from err
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("vin"), str)
        or payload["vin"].upper() != vin.upper()
        or not isinstance(payload.get("Data"), list)
        or len(payload["Data"]) > MAX_FIELDS
    ):
        raise DataActUnavailable(
            "Invalid Data Act VIN or dataset schema", reason="invalid_schema"
        )
    return payload


async def read_bounded(response, limit):
    """Read complete bounded bodies, even when the server chunks the response."""
    from .transport import read_bounded_body

    try:
        return await read_bounded_body(response, limit)
    except ValueError as err:
        raise DataActUnavailable(
            "Data Act response too large", reason="response_too_large"
        ) from err


class DataActClient:
    """Read existing subscriptions with an isolated, already authorized session."""

    def __init__(self, session, login=None, *, quota=None):
        self.session = session
        self._login = login
        self._logged_in = login is None
        self._reauth_path = None
        self.quota = quota
        if self.quota is None:
            self.quota = RateLimit(
                clear_streak_on_success=False,
                recovery_delay=timedelta(minutes=15),
                max_recovery_delay=timedelta(hours=24),
            )
        self.authorization_required = False
        self._request_lock = asyncio.Lock()
        self._identifiers = {}
        self._last_file = {}
        self._empty_after = {}
        self.delivery_states = {}
        self.failures = {}

    @property
    def delivery_diagnostics(self):
        """Safe metadata for acknowledged deliveries; never vehicle capture."""
        if self.authorization_required:
            return {}
        return {
            vin: {
                "portal_file_created": marker[0].isoformat(),
                "newer_empty_portal_files": (
                    self._empty_after[vin][1]
                    if vin in self._empty_after
                    and self._empty_after[vin][0] == marker[:2]
                    else None
                ),
            }
            for vin, marker in self._last_file.items()
        }

    @property
    def reauth_pending(self):
        return bool(self._reauth_path) and not self.authorization_required

    @property
    def denied_vins(self):
        """A denial is a terminal delivery state, not a second mutable cache."""
        return {
            vin
            for vin, state in self.delivery_states.items()
            if state == "vehicle_access_denied"
        }

    async def _get(self, path, *, limit, headers=None, allow_empty=False):
        async with self._request_lock:
            if self.authorization_required:
                raise DataActUnavailable("Data Act authorization required")
            try:
                self.quota.authorize(datetime.now(UTC))
                async with (
                    asyncio.timeout(20),
                    self.session.get(
                        PORTAL + path,
                        headers={**(headers or {}), "User-Agent": PORTAL_USER_AGENT},
                        allow_redirects=False,
                    ) as response,
                ):
                    self.quota.observe(
                        response.status,
                        response.headers,
                        datetime.now(UTC),
                        accepted_empty=allow_empty,
                    )
                    if response.status == 401:
                        self.authorization_required = (
                            self._login is None or self._reauth_path is not None
                        )
                        self._reauth_path = path
                        self._logged_in = False
                        now = datetime.now(UTC)
                        self.quota.retry_at = max(
                            self.quota.retry_at or now, now + timedelta(minutes=30)
                        )
                    elif response.status == 403:
                        raise DataActVehicleDenied(
                            "Data Act vehicle access denied",
                            reason="access_denied",
                            http_status=403,
                        )
                    if response.status == 404 and allow_empty:
                        if path == self._reauth_path:
                            self._reauth_path = None
                        return None
                    if response.status != 200:
                        status = response.status
                        reason = "http_error"
                        if status == 401:
                            reason = "session_expired"
                        elif status == 429:
                            reason = "rate_limited"
                        elif status >= 500:
                            reason = "portal_server_error"
                        elif 300 <= status < 400:
                            reason = "unexpected_redirect"
                        raise DataActUnavailable(
                            "Data Act read unavailable",
                            reason=reason,
                            http_status=status,
                        )
                    raw = await read_bounded(response, limit)
                    if path == self._reauth_path:
                        self._reauth_path = None
                    return raw
            except QuotaUnavailable as err:
                raise DataActUnavailable(
                    "Data Act request deferred", reason="rate_limited"
                ) from err
            except (ClientError, OSError, TimeoutError, RuntimeError) as err:
                if isinstance(err, DataActUnavailable):
                    raise
                raise DataActUnavailable(
                    "Data Act request unavailable",
                    reason="timeout"
                    if isinstance(err, TimeoutError)
                    else "transport_error",
                ) from err

    async def _json(self, path, **kwargs):
        raw = await self._get(path, limit=MAX_JSON_BYTES, **kwargs)
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
        except ValueError as err:
            raise DataActUnavailable(
                "Invalid Data Act response", reason="invalid_json"
            ) from err
        if payload is None:
            raise DataActUnavailable(
                "Unexpected null portal response", reason="invalid_schema"
            )
        return payload

    async def _at(self, stage, method, *args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except DataActUnavailable as err:
            err.stage = stage
            raise

    async def latest(self, vin):
        """Resolve current metadata, list once, download at most one ZIP."""
        if not isinstance(vin, str) or not _VIN.fullmatch(vin):
            raise DataActUnavailable("Invalid Data Act VIN")
        vin = vin.upper()
        if vin in self.denied_vins:
            return None
        try:
            result = await self._latest(vin)
        except DataActVehicleDenied as err:
            self.failures[vin] = err.evidence()
            self.delivery_states[vin] = "vehicle_access_denied"
            self._identifiers.pop(vin, None)
            self._last_file.pop(vin, None)
            self._empty_after.pop(vin, None)
            raise
        except DataActUnavailable as err:
            self.failures[vin] = err.evidence()
            self._empty_after.pop(vin, None)
            if self.quota.rate_limit_streak:
                if self.quota.retry_at is None:
                    self.quota.retry_at = datetime.now(UTC) + self.quota.recovery_delay
            elif not self.reauth_pending:
                self.delivery_states[vin] = "unavailable"
            raise
        self.failures.pop(vin, None)
        if self.quota.retry_at is None:
            self.quota.rate_limit_streak = 0
        # Initial sign-in is proven only after a complete VIN read. A renewed
        # session must recover the actual failed resource, not another VIN.
        if self._reauth_path == "":
            self._reauth_path = None
        return result

    async def _ensure_login(self):
        if not self._logged_in:
            if self.authorization_required or self._login is None:
                raise DataActUnavailable("Data Act authorization required")
            try:
                await self._login(self.quota)
            except DataActAuthorizationRequired:
                self.authorization_required = True
                raise
            self._logged_in = True
            if self._reauth_path is None:
                self._reauth_path = ""

    async def identity_rows(self, vins):
        """Read explicit identity fields of already owned, consented VINs."""
        from .response_preview import safe_schema_inventory

        await self._ensure_login()
        payload = await self._json(
            "/proxy_api/consent/me/vehicles?viewPosition=FRONT_LEFT"
        )
        rows = payload.get("vehicles") if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or len(rows) > 2000:
            raise DataActUnavailable(
                "Invalid Data Act vehicle list", reason="invalid_schema"
            )
        allowed = {vin.upper() for vin in vins} - self.denied_vins
        selected = {}
        duplicates = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            vin = row.get("vin") or row.get("vehicleIdentificationNumber")
            if not isinstance(vin, str) or vin.upper() not in allowed:
                continue
            vin = vin.upper()
            if vin in selected:
                duplicates.add(vin)
                continue
            fields, truncated = safe_schema_inventory(row, vehicle_vin=vin)
            selected[vin] = {
                "schema_fields": fields,
                "schema_truncated": truncated,
                "vin": vin,
                # Session-only input to the existing identity mapper. Never persisted.
                "payload": row,
            }
        return [row for vin, row in selected.items() if vin not in duplicates]

    async def _latest(self, vin):
        await self._at("login", self._ensure_login)
        prefix = "/proxy_api/euda-apim/"
        meta = await self._at(
            "metadata",
            self._json,
            prefix + f"datarequest/vehicles/{vin}/metadata/partial",
            allow_empty=True,
        )
        try:
            identifier = subscription_identifier(meta, datetime.now(UTC))
        except DataActUnavailable as err:
            err.stage = "metadata"
            raise
        if identifier is None:
            # A confirmed removal retires the failed resource for this VIN only.
            if self._reauth_path and self._reauth_path.startswith(
                prefix + f"datadelivery/vehicles/{vin}/"
            ):
                self._reauth_path = None
            self._identifiers.pop(vin, None)
            self._last_file.pop(vin, None)
            self._empty_after.pop(vin, None)
            self.delivery_states[vin] = "subscription_unavailable"
            return None
        previous_id = self._identifiers.get(vin)
        if previous_id != identifier:
            self._last_file.pop(vin, None)
            self._empty_after.pop(vin, None)
            self._identifiers[vin] = identifier
        path = prefix + f"datadelivery/vehicles/{vin}/{identifier}/"
        if previous_id and previous_id != identifier and self._reauth_path:
            old_path = prefix + f"datadelivery/vehicles/{vin}/{previous_id}/"
            if self._reauth_path.startswith(old_path):
                self._reauth_path = path + self._reauth_path.removeprefix(old_path)
        result = await self._at(
            "listing",
            self._json,
            path + "list",
            headers={"type": "partial"},
            allow_empty=True,
        )
        if result is None:
            # Metadata still identifies a request. A missing listing does not
            # establish revocation and must not withdraw previous observations.
            if self.quota.retry_at is None:
                self.quota.rate_limit_streak = 0
            err = DataActUnavailable(
                "Data Act listing temporarily unavailable",
                reason="listing_unavailable",
                http_status=404,
            )
            err.stage = "listing"
            raise err
        files = result.get("files") if isinstance(result, dict) else result
        if not isinstance(files, list) or len(files) > 2000:
            err = DataActUnavailable(
                "Invalid Data Act listing", reason="invalid_schema"
            )
            err.stage = "listing"
            raise err
        content = []
        empty = set()
        now = datetime.now(UTC)
        for item in files:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            delivered = next(
                (
                    stamp
                    for key in ("createdOn", "created_on", "createdAt", "creationDate")
                    if (stamp := _timestamp(item.get(key))) is not None
                ),
                None,
            )
            if (
                isinstance(name, str)
                and _FILENAME.fullmatch(name)
                and delivered is not None
                and delivered <= now + timedelta(minutes=5)
            ):
                if name.lower().endswith("_no_content_found.zip"):
                    empty.add((delivered, name))
                else:
                    content.append((delivered, name))
        acknowledged = self._last_file.get(vin)
        previous = acknowledged[:2] if acknowledged is not None else None
        newest = max(content, default=None)
        reference = max(
            (marker for marker in (previous, newest) if marker is not None),
            default=None,
        )
        if reference is not None:
            self._empty_after[vin] = (
                reference,
                sum(stamp > reference[0] for stamp, _ in empty),
            )
        else:
            self._empty_after.pop(vin, None)
        if newest is None:
            self.delivery_states[vin] = "no_nonempty_dataset"
            return None
        delivered, name = newest
        if previous is not None and (delivered, name) <= previous:
            self.delivery_states[vin] = (
                "no_new_dataset" if acknowledged[2] else "empty_dataset"
            )
            return None
        raw = await self._at(
            "download",
            self._get,
            path + "download",
            limit=MAX_ZIP_BYTES,
            headers={"filename": name, "type": "partial"},
        )
        payload = await self._at("decode", asyncio.to_thread, decode_dataset, raw, vin)
        has_data = bool(payload["Data"])
        self.delivery_states[vin] = "dataset_received" if has_data else "empty_dataset"
        return payload, delivered.isoformat(), (delivered, name, has_data)

    def acknowledge(self, vin, marker):
        """Acknowledge the file and whether it contained data after Status commits."""
        self._last_file[vin.upper()] = marker
