"""Conservative physical state readback for supported command semantics.

No new mutation or extra per-command request. An observed expected state
is separate from backend execution proof; unsupported transient commands
remain backend-only or require manual review.
"""

from __future__ import annotations

from datetime import UTC, datetime

from .attribute_runtime import (
    _capture_in_utc,
    _valid_capture,
    select_reading,
)
from .command_parameters import CLIMATE_SETTING_FIELDS, SOC, validate_parameter
from .vehicle import (
    CLIMATE_ON_STATES,
    CLIMATE_OFF_STATES,
    CHARGING_ON_STATES,
    CHARGING_OFF_STATES,
    charging_active,
    unique_charging_profile,
    PROFILE_CURRENT_OPTIONS,
)


# Immutable expected values; each command still owns its own evidence list.
_READBACK_STATES = {
    ("climate", "start"): ("climate", CLIMATE_ON_STATES),
    ("climate", "start_with_settings"): ("climate", CLIMATE_ON_STATES),
    ("climate", "stop"): ("climate", CLIMATE_OFF_STATES),
    ("charging", "start"): ("chargingState", CHARGING_ON_STATES),
    ("charging", "stop"): ("chargingState", CHARGING_OFF_STATES),
    ("climate", "window_heating_start"): ("windowHeatingActive", (True,)),
    ("climate", "window_heating_stop"): ("windowHeatingActive", (False,)),
    ("climate", "preheater_start"): ("preheater_active", (True,)),
    ("climate", "preheater_stop"): ("preheater_active", (False,)),
    ("access", "lock"): ("doorLockStatus", ("locked",)),
    ("access", "unlock"): ("doorLockStatus", ("unlocked",)),
}


def configure_readback(record, params):
    values = params or {}
    match = _READBACK_STATES.get((record.capability, record.action))
    if (record.capability, record.action) == ("charging", "set_target_soc"):
        value = values.get("value")
        try:
            validate_parameter(value, SOC)
        except ValueError:
            pass
        else:
            match = ("targetstateOfCharge", [value])
    if (record.capability, record.action) == (
        "charging",
        "set_location_charge_current",
    ):
        ident, value = values.get("profile_id"), values.get("value")
        if type(ident) is int and value in PROFILE_CURRENT_OPTIONS:
            match = ("locationChargingCurrent", [f"{ident}:{value}"])
    if (record.capability, record.action) == (
        "charging",
        "set_location_charge_target",
    ):
        ident, value = values.get("profile_id"), values.get("value")
        if type(ident) is int:
            try:
                validate_parameter(value, SOC)
            except ValueError:
                pass
            else:
                match = ("locationChargingTarget", [f"{ident}:{value}"])
    if (record.capability, record.action) == ("charging", "set_charge_mode"):
        value = values.get("value")
        if value in ("manual", "timer"):
            match = ("preferredChargeMode", [value])
    if (record.capability, record.action) == ("climate", "set_settings") and len(
        values
    ) == 1:
        field, value = next(iter(values.items()))
        if field in CLIMATE_SETTING_FIELDS and type(value) is bool:
            match = (CLIMATE_SETTING_FIELDS[field], [value])
    if (
        record.capability == "climate"
        and record.action in ("start_with_settings", "set_settings")
        and {"temp_c", "temp_f"} & values.keys()
    ):
        from .command_parameters import temperature_celsius

        match = (
            "climatisationTargetTemperatureC",
            [temperature_celsius(values, None)],
        )
    if match:
        record.readback_attribute = match[0]
        record.readback_values = list(match[1])


def _readback_row(car, attribute, now=None, *, registry=None, profile_id=None):
    """Use native evidence, independently of the selected display observation."""
    key = "climatisationState" if attribute == "climate" else attribute
    if attribute in ("locationChargingCurrent", "locationChargingTarget"):
        key = "charging_profile_context_detail"
    _, row = select_reading(
        car, (key,), key, now=now, registry=registry, families=("cariad", "mbb", "")
    )
    # Retained or manually configured historical mappings cannot use
    # auxiliary-heater telemetry as physical cabin-climate confirmation.
    if (
        attribute == "climate"
        and row
        and ".auxiliaryHeatingStatus." in (row.get("path") or "")
    ):
        return {}
    if key == "charging_profile_context_detail" and row:
        context = row.get("value")
        if not isinstance(context, dict) or row.get("family") != "cariad":
            return {}
        if attribute == "locationChargingCurrent":
            ident = context.get("active_profile_id")
            profile = unique_charging_profile(context.get("profiles"), ident)
            option = (profile or {}).get("maxChargingCurrent")
            if option not in PROFILE_CURRENT_OPTIONS:
                return {}
        else:
            ident = profile_id
            profile = unique_charging_profile(context.get("profiles"), ident)
            option = (profile or {}).get("targetSOC_pct")
            if type(option) not in (int, float) or not 0 <= option <= 100:
                return {}
            if not float(option).is_integer():
                return {}
            option = int(option)
        return {**row, "value": f"{ident}:{option}"}
    return row or {}


def _readback_value(
    car, attribute, now=None, *, registry=None, started_at=None, profile_id=None
):
    row = _readback_row(car, attribute, now, registry=registry, profile_id=profile_id)
    observed = _capture_in_utc(row.get("observed"))
    if row.get("status") == "invalid_value" or (
        started_at is not None
        and (observed is None or observed.timestamp() <= started_at)
    ):
        return None, None
    return row.get("value"), _valid_capture(row.get("captured"), observed or now)


def recent_native_value(
    record,
    car,
    attribute,
    *,
    registry=None,
    now=None,
    max_age_seconds=60,
    receipt_after=None,
    capture_after=None,
):
    """Require fresh native evidence, not a new receipt of an old capture."""
    now = now or datetime.now(UTC)
    row = _readback_row(car, attribute, now, registry=registry)
    observed = _capture_in_utc(row.get("observed"))
    captured = _valid_capture(row.get("captured"), observed or now)
    if (
        row.get("family") not in ("cariad", "mbb")
        or row.get("status") == "invalid_value"
        or observed is None
        or observed.timestamp() <= record.started_at
        or (receipt_after is not None and observed.timestamp() < receipt_after)
        or captured is None
        or captured.timestamp() <= record.started_at
        or (capture_after is not None and captured.timestamp() <= capture_after)
        or not 0 <= (now - captured).total_seconds() <= max_age_seconds
    ):
        return None
    return row.get("value")


def recent_charging_state(
    record,
    car,
    *,
    registry=None,
    now=None,
    max_age_seconds=60,
    receipt_after=None,
    capture_after=None,
):
    """Use a recent native capture after this command, not intent or history."""
    return charging_active(
        recent_native_value(
            record,
            car,
            "chargingState",
            registry=registry,
            now=now,
            max_age_seconds=max_age_seconds,
            receipt_after=receipt_after,
            capture_after=capture_after,
        )
    )


def configure_discovery_readback(record, car, params, *, registry=None):
    """Only auto-confirm an observed change from a known, different pre-test state."""
    configure_readback(record, params)
    if not record.readback_attribute:
        return
    value, captured = _readback_value(car, record.readback_attribute, registry=registry)
    if isinstance(value, str):
        value = value.strip().lower()
    now = datetime.now(UTC)
    known_states = {
        "climate": CLIMATE_ON_STATES + CLIMATE_OFF_STATES,
        "chargingState": CHARGING_ON_STATES + CHARGING_OFF_STATES,
    }
    states = known_states.get(record.readback_attribute)
    # Restrict unattended verification to well-defined comfort/charging states
    # and boolean window heating. Security and wake require explicit review.
    known = (
        value in states
        if states
        else record.readback_attribute == "windowHeatingActive" and type(value) is bool
    )
    if (
        not known
        or captured is None
        or not -300 <= (now - captured).total_seconds() <= 3600
        or value in record.readback_values
    ):
        record.readback_attribute, record.readback_values = None, None


def reconcile_readback(record, car, now=None, *, registry=None) -> bool:
    if record.state not in (
        "accepted_unconfirmed",
        "backend_completed",
        "uncertain",
    ) and not (
        record.state == "rejected"
        and record.http_status is not None
        and 200 <= record.http_status < 300
    ):
        return False
    if not record.readback_attribute or not record.readback_values:
        return False
    now = now or datetime.now(UTC)
    profile_id = None
    if record.readback_attribute == "locationChargingTarget":
        if len(record.readback_values) != 1 or not isinstance(
            record.readback_values[0], str
        ):
            return False
        try:
            profile_id = int(record.readback_values[0].split(":", 1)[0])
        except ValueError:
            return False
    value, captured = _readback_value(
        car,
        record.readback_attribute,
        now,
        registry=registry,
        started_at=record.started_at,
        profile_id=profile_id,
    )
    if captured is None or captured.timestamp() <= record.started_at:
        return False
    if (
        record.readback_attribute == "chargingState"
        and captured.timestamp() > record.started_at + OPTIMISTIC_TTL_SECONDS
    ):
        return False
    age = (now - captured).total_seconds()
    if not -300 <= age <= 3600:
        return False
    if isinstance(value, str):
        value = value.strip().lower()
    expects_bool = all(type(v) is bool for v in record.readback_values)
    if (type(value) is bool) != expects_bool:
        return False
    if value not in record.readback_values:
        return False
    if (
        record.action == "start_with_settings"
        and record.readback_attribute == "climatisationTargetTemperatureC"
    ):
        climate, climate_stamp = _readback_value(
            car, "climate", now, registry=registry, started_at=record.started_at
        )
        if (
            not isinstance(climate, str)
            or climate.strip().lower() not in CLIMATE_ON_STATES
            or climate_stamp is None
            or climate_stamp.timestamp() <= record.started_at
            or not -300 <= (now - climate_stamp).total_seconds() <= 3600
        ):
            return False
    # Expected state observed is not proof this command caused it.
    stamp = captured.timestamp()
    if (
        getattr(record, "readback_observed_at", None) is not None
        and stamp <= record.readback_observed_at
    ):
        return False
    record.readback_observed_at = stamp
    return True


def reconcile_access_mismatch(record, car, now=None, *, registry=None) -> bool:
    """Record contrary lock telemetry without changing the command outcome."""
    from .command_journal import TEMPORARY_ERROR_COOLDOWN_SECONDS

    if (
        record.origin != "home_assistant"
        or record.capability != "access"
        or record.readback_attribute != "doorLockStatus"
        or record.state
        not in ("accepted_unconfirmed", "backend_completed", "uncertain", "rejected")
        or record.http_status is None
        or not 200 <= record.http_status < 300
        or record.backend_result == "transport_uncertain"
    ):
        return False
    now = now or datetime.now(UTC)
    value, stamp = _readback_value(
        car, "doorLockStatus", now, registry=registry, started_at=record.started_at
    )
    if (
        stamp is None
        or stamp.timestamp() < record.started_at + TEMPORARY_ERROR_COOLDOWN_SECONDS
        or not 0 <= (now - stamp).total_seconds() <= 3600
        or not isinstance(value, str)
        or value.strip().lower() not in ("locked", "unlocked")
        or not record.readback_values
        or value.strip().lower() in record.readback_values
    ):
        return False
    captured = stamp.timestamp()
    if (
        getattr(record, "readback_mismatch_at", None) is not None
        and captured <= record.readback_mismatch_at
    ):
        return False
    record.readback_mismatch_at = captured
    return True


def reconcile_target_soc_mismatch(record, car, now=None, *, registry=None) -> bool:
    """Two distinct native captures can disprove optimistic target projection."""
    if (
        record.origin != "home_assistant"
        or (record.capability, record.action) != ("charging", "set_target_soc")
        or record.readback_attribute != "targetstateOfCharge"
        or record.state not in ("accepted_unconfirmed", "backend_completed")
        or record.http_status is None
        or not 200 <= record.http_status < 300
        or record.backend_result in ("rejected", "transport_uncertain")
        or record.readback_observed_at is not None
        or record.readback_mismatch_at is not None
        or not record.readback_values
    ):
        return False
    now = now or datetime.now(UTC)
    row = _readback_row(car, "targetstateOfCharge", now, registry=registry)
    value = recent_native_value(
        record,
        car,
        "targetstateOfCharge",
        now=now,
        registry=registry,
        max_age_seconds=3600,
    )
    if type(value) not in (int, float) or not 0 <= value <= 100:
        return False
    if value in record.readback_values:
        return False
    captured = _capture_in_utc(row.get("captured"))
    observed = _capture_in_utc(row.get("observed"))
    if captured is None or observed is None:
        return False
    earlier = False
    for sample in getattr(car, "charging_observations", ()):
        if (
            sample.get("attribute") != "targetstateOfCharge"
            or sample.get("family") != row.get("family")
            or sample.get("status") == "invalid_value"
        ):
            continue
        received = _capture_in_utc(sample.get("observed"))
        stamp = _valid_capture(sample.get("captured"), received or now)
        if (
            received is None
            or stamp is None
            or not record.started_at < stamp.timestamp() < captured.timestamp()
            or not record.started_at < received.timestamp() < observed.timestamp()
        ):
            continue
        prior = sample.get("value")
        if type(prior) not in (int, float) or not 0 <= prior <= 100:
            continue
        if prior in record.readback_values:
            return False
        earlier |= prior == value
    if not earlier:
        return False
    record.readback_mismatch_at = captured.timestamp()
    return True


def reconcile_readback_mismatch(record, car, now=None, *, registry=None) -> bool:
    """Record contrary telemetry through the same command journal."""
    return reconcile_access_mismatch(
        record, car, now, registry=registry
    ) or reconcile_target_soc_mismatch(record, car, now, registry=registry)


# Command feedback is separate from actual vehicle telemetry.
OPTIMISTIC_TTL_SECONDS = 5 * 60
_ACCEPTED = frozenset({"accepted_unconfirmed", "backend_completed"})
_REQUESTED_STATES = {
    "climate": ("on", "off"),
    "chargingState": ("charging", "off"),
}


def latest_readback_command(profile, attribute):
    return next(
        (
            record
            for record in reversed(getattr(profile, "command_journal", ()))
            if record.origin == "home_assistant"
            and record.readback_attribute == attribute
        ),
        None,
    )


def projection_attributes(record):
    """Fields affected by a command, not new vehicle observations."""
    attribute = record.readback_attribute
    if (
        record.capability == "climate"
        and record.action == "start_with_settings"
        and attribute == "climatisationTargetTemperatureC"
    ):
        return ("climate", attribute)
    return (attribute,) if attribute else ()


def accepted_projection_attributes(record):
    """Known mutation boundary, retained even after correlated rejection."""
    if (
        record.origin == "home_assistant"
        and record.http_status is not None
        and 200 <= record.http_status < 300
    ):
        return projection_attributes(record)
    return ()


def latest_projection_command(profile, attribute):
    # A later attempt supersedes an earlier one even if rejected or uncertain.
    return next(
        (
            record
            for record in reversed(getattr(profile, "command_journal", ()))
            if attribute in projection_attributes(record)
        ),
        None,
    )


def optimistic_expiry(record):
    """Original dispatch time; a restart must never extend the expiry."""
    if (
        record is None
        or record.origin != "home_assistant"
        or getattr(record, "restored", False)
        or record.http_status is None
        or not 200 <= record.http_status < 300
        or not projection_attributes(record)
        or record.readback_attribute
        in ("chargingState", "locationChargingCurrent", "locationChargingTarget")
        or record.backend_result in ("rejected", "transport_uncertain")
        or record.state not in _ACCEPTED
    ):
        return None
    return record.started_at + OPTIMISTIC_TTL_SECONDS


def follow_up_refresh_allowed(record, car, registry=None):
    """One opt-in refresh after known acceptance, never a replay or proof."""
    if (
        record is None
        or car is None
        or not getattr(car, "inventory_present", True)
        or record.origin != "home_assistant"
        or getattr(record, "restored", False)
        or record.parent_command_id is not None
        or record.http_status is None
        or not 200 <= record.http_status < 300
        or record.state not in ("accepted_unconfirmed", "backend_completed", "verified")
        or record.backend_result in ("rejected", "transport_uncertain", "quota_limited")
        or (record.capability == "remote" and record.action in ("refresh", "wake"))
    ):
        return False
    if (
        record.readback_observed_at is not None
        or record.readback_mismatch_at is not None
    ):
        return False
    attributes = projection_attributes(record)
    if not attributes:
        # Keep the old completed-action behavior for stateless actions;
        # unconfirmed flash/horn/etc. do not warrant a new vehicle request.
        return record.state in ("backend_completed", "verified")
    # Every affected field needs a newer native capture, not merely one
    # field of a combined start-and-temperature request.
    for attribute in attributes:
        value, stamp = _readback_value(
            car, attribute, registry=registry, started_at=record.started_at
        )
        if value is None or stamp is None or stamp.timestamp() <= record.started_at:
            return True
    return False


def requested_projection(record, attribute):
    if record is None:
        return None
    if attribute in _REQUESTED_STATES:
        return _REQUESTED_STATES[attribute][1 if record.action == "stop" else 0]
    values = record.readback_values or []
    return values[0] if len(values) == 1 else None


def command_attributes(profile, capability, actions, *, attribute=None):
    """Shared command evidence, including rejection, scoped to this control."""
    record = next(
        (
            row
            for row in reversed(getattr(profile, "command_journal", ()))
            if row.origin == "home_assistant"
            and row.capability == capability
            and row.action in actions
            and (
                attribute is None
                or row.readback_attribute == attribute
                or (
                    attribute == "climate"
                    and row.action == "start_with_settings"
                    and row.readback_attribute == "climatisationTargetTemperatureC"
                )
            )
        ),
        None,
    )
    requested = requested_projection(
        record, attribute or (record.readback_attribute if record else None)
    )
    return {
        "command_status": record.state if record else None,
        "command_requested_state": requested,
        "command_action": record.action if record else None,
        "command_backend_result": record.backend_result if record else None,
        "command_http_status": record.http_status if record else None,
        "command_requested_at": (
            datetime.fromtimestamp(record.started_at, UTC).isoformat()
            if record
            else None
        ),
        "command_readback_observed_at": (
            datetime.fromtimestamp(record.readback_observed_at, UTC).isoformat()
            if record and getattr(record, "readback_observed_at", None) is not None
            else None
        ),
        "command_readback_mismatch_at": (
            datetime.fromtimestamp(record.readback_mismatch_at, UTC).isoformat()
            if record and getattr(record, "readback_mismatch_at", None) is not None
            else None
        ),
        "command_recovery_result": record.recovery_result if record else None,
        "command_completed_at": (
            datetime.fromtimestamp(record.completed_at, UTC).isoformat()
            if record and record.completed_at is not None
            else None
        ),
    }


def observe_command_response(record, car, profile, family, response):
    """Normalize real post-command captures through the existing observation writer.

    Only reviewed selective-status jobs and their dated value envelopes are eligible. Older observations are handled by the same writer.
    A request echo, status, receipt clock or HTTP success is not telemetry.
    """
    if (
        family != "cariad"
        or not 200 <= response.status < 300
        or not isinstance(response.data, dict)
        or response.observed_at.timestamp() <= record.started_at
    ):
        return False
    from .attribute_runtime import observe_read_only
    from .freshness import project_vehicle_capture
    from .historical_catalog import V2_JOBS

    payload = {}
    for job in V2_JOBS:
        groups = response.data.get(job)
        if not isinstance(groups, dict):
            continue
        for group, envelope in groups.items():
            if not isinstance(envelope, dict):
                continue
            value = envelope.get("value")
            if not isinstance(value, dict):
                continue
            captured = _valid_capture(
                value.get("carCapturedTimestamp"), response.observed_at
            )
            if captured is None:
                continue
            payload.setdefault(job, {})[group] = {"value": value}
    if not payload:
        return False
    observe_read_only(
        car,
        profile,
        payload,
        response.observed_at,
        operation=record.operation,
        complete_discovery=False,
    )
    project_vehicle_capture(car, response.observed_at)
    reconcile_readback(record, car, response.observed_at, registry=profile.registry)
    reconcile_readback_mismatch(
        record, car, response.observed_at, registry=profile.registry
    )
    return True
