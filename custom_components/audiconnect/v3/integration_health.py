"""Bounded, value-free operational findings; no extra API requests."""

from datetime import UTC, datetime

from .historical_catalog import V2_JOBS
from .read_discovery import explicitly_unsupported

HEALTH_STATES = [
    "initializing",
    "operational",
    "degraded",
    "rate_limited",
    "authentication_required",
    "cloud_unavailable",
    "error",
]


# Metadata findings do not make a working vehicle connection unhealthy.
_IDENTITY_FINDINGS = frozenset(
    {
        "vehicle_identity_missing",
        "graphql_partial_response",
        "graphql_inventory_unavailable",
    }
)


class IntegrationHealth:
    def __init__(self):
        self.findings = {}
        self.last = {}
        self.history = {}
        self.poll_error = None

    def _record(self, vehicle, key, code, *, http=None, oem=None, retry=None):
        rows = self.findings.setdefault(vehicle, {})
        previous = rows.get(key)
        now = datetime.now(UTC).isoformat()
        row = {
            "code": code,
            "source": key,
            "http_status": http,
            "oem_error_code": oem,
            "retryable": retry,
            "active": True,
            "first_seen": previous["first_seen"] if previous else now,
            "last_seen": now,
            "occurrences": previous["occurrences"] + 1 if previous else 1,
        }
        rows[key] = row
        if len(rows) > 32:
            rows.pop(next(iter(rows)))
        self.last[vehicle] = row
        if (
            previous is None
            or previous["code"] != code
            or previous["oem_error_code"] != oem
        ):
            self._history(vehicle, row)

    def _history(self, vehicle, row):
        history = self.history.setdefault(vehicle, [])
        history.append(dict(row))
        del history[:-20]

    def _recover(self, vehicle, key):
        row = self.findings.get(vehicle, {}).pop(key, None)
        if row is not None:
            recovered = {
                **row,
                "active": False,
                "recovered_at": datetime.now(UTC).isoformat(),
            }
            self._history(vehicle, recovered)
            if self.last.get(vehicle) is row:
                self.last[vehicle] = recovered

    def family_auth_unavailable(self, vehicle, family):
        """A missing family token is not an issuer-rejected account login."""
        if family in ("cariad", "mbb", "graphql"):
            self._record(vehicle, family + ".auth", "family_auth_unavailable")

    def observe(self, vehicle, operation, method, response, operations):
        discovery = operation.startswith("cariad.discovery.")
        jobs = (
            operation.removeprefix("cariad.discovery.").split("_") if discovery else []
        )
        from .transport import IDENTITY_QUERIES

        if (
            operation not in operations
            and operation not in IDENTITY_QUERIES
            and operation
            not in ("cariad.discovery.full", "cariad.selectivestatus.batch")
            and not (discovery and jobs and all(j in V2_JOBS for j in jobs))
        ):
            return
        identity_read = operation in IDENTITY_QUERIES
        if method != "GET" and not (method == "POST" and identity_read):
            return
        family = operation.split(".", 1)[0]
        status = getattr(response, "status", None)
        if status is None or not 200 <= status < 300:
            code = (
                "api_authentication_rejected"
                if status == 401
                else "api_access_denied"
                if status == 403
                else "api_request_failed"
            )
            self._record(vehicle, operation, code, http=status)
            return
        self._recover(vehicle, operation)
        self._recover(vehicle, family + ".auth")
        data = response.data
        if not isinstance(data, dict):
            return
        if identity_read:
            key = (
                "graphql_inventory_errors"
                if operation == "graphql.inventory.vehicleList"
                else operation + ".errors"
            )
            if data.get("errors"):
                self._record(vehicle, key, "graphql_partial_response", http=status)
            elif isinstance(data.get("data"), dict):
                self._recover(vehicle, key)
        for job in V2_JOBS:
            value = data.get(job)
            if not isinstance(value, dict):
                continue
            if explicitly_unsupported(value):
                self._recover(vehicle, job)
                continue
            candidates = [value, *[v for v in value.values() if isinstance(v, dict)]]
            errors = [
                v["error"] for v in candidates if isinstance(v.get("error"), dict)
            ]
            if errors:
                error = errors[0]
                code = error.get("code")
                self._record(
                    vehicle,
                    job,
                    "api_partial_response",
                    http=status,
                    oem=code if type(code) is int and 0 <= code <= 2147483647 else None,
                    retry=error.get("retry")
                    if type(error.get("retry")) is bool
                    else None,
                )
            elif any(v.get("value") not in (None, {}, []) for v in candidates):
                self._recover(vehicle, job)

    def observe_inventory(self, engine, car):
        """Update identity findings at the existing inventory event."""
        key = car.vin.lower()
        if not car.model and "vehicle_identity" not in self.findings.get(key, {}):
            self._record(key, "vehicle_identity", "vehicle_identity_missing")
        elif car.model:
            self._recover(key, "vehicle_identity")
        if getattr(engine.transport, "last_inventory_fallback_reason", None):
            if "inventory_fallback" not in self.findings.get(key, {}):
                self._record(key, "inventory_fallback", "graphql_inventory_unavailable")
        else:
            self._recover(key, "inventory_fallback")

    def snapshot(self, engine, car):
        key = car.vin.lower()
        findings = list(self.findings.get(key, {}).values())
        remaining = getattr(engine.transport, "remaining_calls", None)
        quota = getattr(engine.transport, "quota", None)
        from .status_engine import native_status_families

        families = native_status_families(car)
        limited = quota is not None and all(
            quota.read_deferred(datetime.now(UTC), family) for family in families
        )
        poll = engine.last_cloud_poll_succeeded
        findings = [
            {
                **row,
                "severity": (
                    "information"
                    if poll is True
                    and car.inventory_present
                    and (
                        row["code"] in _IDENTITY_FINDINGS
                        or row["source"].startswith("graphql.")
                    )
                    else "error"
                ),
            }
            for row in findings
        ]
        errors = [row for row in findings if row["severity"] == "error"]
        identity = (
            "last_known"
            if getattr(car, "identity_restored", False)
            else "observed"
            if car.model
            else "missing"
        )
        if self.poll_error == "authentication_required":
            state = self.poll_error
        elif limited:
            state = "rate_limited"
        elif self.poll_error == "error":
            state = "error"
        elif poll is False or self.poll_error == "cloud_unavailable":
            state = "cloud_unavailable"
        elif poll is None:
            state = "initializing"
        elif errors or not car.inventory_present:
            state = "degraded"
        else:
            state = "operational"
        last = self.last.get(key)
        operational_error = (
            self.poll_error
            or (
                state
                if state in ("rate_limited", "cloud_unavailable", "error")
                else None
            )
            or ("vehicle_not_in_inventory" if not car.inventory_present else None)
            or (
                max(errors, key=lambda row: row["last_seen"])["code"]
                if errors
                else None
            )
        )
        return {
            "status": state,
            "problem": state
            in (
                "degraded",
                "rate_limited",
                "authentication_required",
                "cloud_unavailable",
                "error",
            ),
            "cloud_poll_succeeded": poll,
            "quota_remaining": remaining,
            "identity_status": identity,
            "active_findings": findings,
            "active_error_count": len(errors),
            "active_finding_count": len(findings),
            "operational_error": operational_error,
            "last_error": dict(last) if last else None,
            "poll_error": self.poll_error,
            "error_history": [dict(row) for row in self.history.get(key, [])],
            "history_scope": "current_runtime",
        }
