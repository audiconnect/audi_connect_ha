"""Typed, bounded functional details from reviewed selective-status schemas.

This is a read-only projection of OEM data, not a new capability or control
authorization source. No unbounded raw dictionaries, geographic data or secrets.
"""

from __future__ import annotations

import re
from datetime import datetime
from functools import partial
from .registry import read_json_path
from .freshness import reading_freshness_attributes, timestamp_is_fresh

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_CLOCK = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$")


TIMER_DETAIL_PATHS = {
    "charging_timers_detail": "chargingTimers.chargingTimersStatus.value",
    "climate_timers_detail": "climatisationTimers.climatisationTimersStatus.value",
    "ventilation_timers_detail": "climatisationTimers.activeVentilationTimersStatus.value",
    "departure_charging_timers_detail": "departureTimers.chargingTimersStatus.value",
    "departure_climate_timers_detail": "departureTimers.climatisationTimersStatus.value",
}
_TIMER_ITEM_FIELDS = (
    "id",
    "enabled",
    "climatisation",
    "preferred_charging_times",
    "start_datetime_local",
    "target_datetime_local",
    "departure_datetime_local",
    "start_datetime",
    "target_datetime",
    "recurring_only",
    "departure_time_local",
    "target_time_local",
    "start_time_local",
    "repetition_days",
    "recurring_on",
)
_TIMER_ENVELOPE_FIELDS = (
    "received_count",
    "normalized_count",
    "truncated",
    "all_items_recognized",
    "vehicle_time",
)
TIMER_CONFLICT_FIELDS = frozenset(
    (*_TIMER_ITEM_FIELDS, *_TIMER_ENVELOPE_FIELDS, "items")
)


def timer_conflict_fields(previous, incoming):
    """Report which reviewed fields differ, never their schedule values."""
    if (
        previous.get("family") != "cariad"
        or incoming.get("family") != "cariad"
        or previous.get("path") != incoming.get("path")
        or incoming.get("path") not in TIMER_DETAIL_PATHS.values()
    ):
        return None
    left, right = previous.get("value"), incoming.get("value")
    if not isinstance(left, dict) or not isinstance(right, dict):
        return None
    old, new = left.get("items"), right.get("items")
    if not all(
        isinstance(items, list)
        and len(items) <= 30
        and all(isinstance(item, dict) for item in items)
        for items in (old, new)
    ):
        return None
    changed = [
        field for field in _TIMER_ENVELOPE_FIELDS if left.get(field) != right.get(field)
    ]
    if old != new:
        changed.append("items")
        changed.extend(
            field
            for field in _TIMER_ITEM_FIELDS
            if [item.get(field) for item in old] != [item.get(field) for item in new]
        )
    return changed


def _token(value):
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def _id(value):
    return value if type(value) is int and 0 <= value <= 1000000 else _token(value)


def _local_datetime(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if stamp.tzinfo is None and "T" in value else None


def _zoned_datetime(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.isoformat() if stamp.tzinfo is not None else None


def _clock(value):
    return value if isinstance(value, str) and _CLOCK.fullmatch(value) else None


def _boolean(value):
    return value if type(value) is bool else None


def _tokens(values, limit=32):
    if not isinstance(values, list):
        return None
    result = [_token(value) for value in values[:limit]]
    return [value for value in result if value is not None]


def _compact(values):
    return {key: value for key, value in values.items() if value is not None}


def _preferred_window(row):
    if not isinstance(row, dict):
        return None
    return (
        _compact(
            {
                "id": _id(row.get("id")),
                "enabled": _boolean(row.get("enabled")),
                "start_time_local": _clock(
                    row.get("startTimeLocal") or row.get("startTime")
                ),
                "end_time_local": _clock(row.get("endTimeLocal") or row.get("endTime")),
            }
        )
        or None
    )


def _timer(row):
    if not isinstance(row, dict):
        return None
    single = row.get("singleTimer")
    recurring = row.get("recurringTimer")
    result = _compact(
        {
            "id": _id(row.get("id")),
            "enabled": _boolean(row.get("enabled")),
            "climatisation": _boolean(row.get("climatisation")),
        }
    )
    if "preferredChargingTimes" in row:
        result["preferred_charging_times"] = _schedule_array(
            row["preferredChargingTimes"], _preferred_window, 12
        )
    if isinstance(single, dict):
        result.update(
            _compact(
                {
                    "start_datetime_local": _local_datetime(
                        single.get("startDateTimeLocal")
                    ),
                    "target_datetime_local": _local_datetime(
                        single.get("targetDateTimeLocal")
                    ),
                    "departure_datetime_local": _local_datetime(
                        single.get("departureDateTimeLocal")
                    ),
                    "start_datetime": _zoned_datetime(single.get("startDateTime")),
                    "target_datetime": _zoned_datetime(single.get("targetDateTime")),
                }
            )
        )
    if isinstance(recurring, dict):
        if single is None:
            result["recurring_only"] = True
        days = recurring.get("repetitionDays")
        if isinstance(days, list):
            days = [
                d
                for d in days[:7]
                if type(d) is int and 0 <= d <= 7 or _token(d) is not None
            ]
        else:
            days = None
        recurring_on = recurring.get("recurringOn")
        weekdays = (
            "mondays",
            "tuesdays",
            "wednesdays",
            "thursdays",
            "fridays",
            "saturdays",
            "sundays",
        )
        result.update(
            _compact(
                {
                    "departure_time_local": _clock(recurring.get("departureTimeLocal")),
                    "target_time_local": _clock(
                        recurring.get("targetTimeLocal") or recurring.get("targetTime")
                    ),
                    "start_time_local": _clock(recurring.get("startTime")),
                    "repetition_days": days,
                    "recurring_on": _compact(
                        {day: _boolean(recurring_on.get(day)) for day in weekdays}
                    )
                    if isinstance(recurring_on, dict)
                    else None,
                }
            )
        )
    return result or None


def _component(row):
    if not isinstance(row, dict) or (name := _token(row.get("name"))) is None:
        return None
    status = row.get("status")
    status = _tokens(status) if isinstance(status, list) else _token(status)
    return _compact({"name": name, "status": status})


def _window(row):
    if not isinstance(row, dict):
        return None
    location = row.get("windowLocation")
    if location not in ("front", "rear"):
        return None
    return _compact(
        {"location": location, "state": _token(row.get("windowHeatingState"))}
    )


def _service(row):
    if not isinstance(row, dict) or (ident := _token(row.get("id"))) is None:
        return None
    expiration = row.get("expirationDate")
    if isinstance(expiration, str) and len(expiration) <= 40:
        try:
            datetime.fromisoformat(expiration.replace("Z", "+00:00"))
        except ValueError:
            expiration = None
    else:
        expiration = None
    status = row.get("status")
    # Audi Q8 reports integer status codes. Preserve them separately from
    # textual enums; do not infer impairment meaning or control authority.
    codes = (
        [
            value
            for value in status[:32]
            if type(value) is int and 0 <= value <= 2147483647
        ]
        if isinstance(status, list)
        else [status]
        if type(status) is int and 0 <= status <= 2147483647
        else None
    )
    return _compact(
        {
            "id": ident,
            "expiration_date": expiration,
            "user_disabling_allowed": _boolean(row.get("userDisablingAllowed")),
            "status": _tokens(status) if isinstance(status, list) else _token(status),
            "status_codes": codes if codes else None,
        }
    )


def _tyre_warning(row):
    """Positive evidence only: narrow reported warning type or EN/DE text."""
    if not isinstance(row, dict):
        return False
    kind = row.get("type")
    if isinstance(kind, str) and kind.casefold() in (
        "tyre",
        "tire",
        "tyrepressure",
        "tirepressure",
        "tyre_pressure",
        "tire_pressure",
    ):
        return True
    # Audi can report a generic stoWarning with only localized text. Do not
    # turn an unrecognized language, empty envelope or missing text into OK.
    message = row.get("text") or row.get("message")
    if not isinstance(message, str):
        return False
    words = re.findall(r"[^\W\d_]+", message[:300].casefold())
    return any(
        word in ("tyre", "tyres", "tire", "tires") or word.startswith("reifen")
        for word in words
    )


def _warning(row):
    """Known Audi warning/campaign fields, no embedded SVG or personal IDs."""
    if not isinstance(row, dict):
        return None
    return (
        _compact(
            {
                "message_id": _token(row.get("messageId")),
                "event_id": _token(row.get("eventId")),
                "category": _token(row.get("category")),
                "priority": _token(row.get("priority")),
                "icon_color": _token(row.get("iconColor")),
                "type": _token(row.get("type")),
                "occurred_at": _zoned_datetime(row.get("timeOfOccurrence")),
                "online_update_relevance": _token(row.get("oruRelevant")),
                "text": row["text"][:300] if isinstance(row.get("text"), str) else None,
            }
        )
        or None
    )


def _request_status(row, *, climate=False):
    """Observed OEM command metadata; never imply physical success or replay."""
    if not isinstance(row, dict):
        return None
    operation, status = _token(row.get("operation")), _token(row.get("status"))
    if operation is None or status is None:
        return None
    result = _compact(
        {
            "operation": operation,
            "status": status,
            "group": row["group"]
            if type(row.get("group")) is int and 0 <= row["group"] <= 2147483647
            else None,
        }
    )
    # Only reviewed technical fields, never the request body or ID.
    body = row.get("body")
    if climate and isinstance(body, dict) and operation in ("start", "settings"):
        params = {}
        target = body.get("targetTemperature")
        if (
            body.get("targetTemperatureUnit") == "celsius"
            and type(target) in (int, float)
            and 15 <= target <= 30
        ):
            params["target_temperature_c"] = target
        for source, key in (
            ("windowHeatingEnabled", "window_heating_enabled"),
            ("climatisationWithoutExternalPower", "without_external_power"),
        ):
            if type(body.get(source)) is bool:
                params[key] = body[source]
        if params:
            result["parameters"] = params
    return result


def _array(rows, normalizer, limit, *, unordered_ids=False):
    if not isinstance(rows, list):
        return None
    values = [normalizer(row) for row in rows[:limit]]
    items = [row for row in values if row is not None]
    complete = len(rows) <= limit and len(items) == len(rows)
    if unordered_ids and complete:
        # Timer IDs identify schedules, not their position in the response.
        # Only normalize complete, uniquely identified lists.
        ids = [row.get("id") for row in items]
        known_ids = [ident for ident in ids if ident is not None]
        if len(set(known_ids)) != len(known_ids):
            # Duplicate explicit IDs are ambiguous, not independent schedules.
            complete = False
        elif None not in ids:
            items.sort(key=lambda row: (type(row["id"]).__name__, row["id"]))
    return {
        "items": items,
        "received_count": len(rows),
        "normalized_count": len(items),
        "truncated": len(rows) > limit,
        "all_items_recognized": complete,
    }


def _schedule_array(rows, normalizer, limit):
    """Distinguish a malformed supplied schedule from an empty or omitted one."""
    data = _array(rows, normalizer, limit, unordered_ids=True)
    if data is not None:
        return data
    return {
        "items": [],
        "received_count": 0,
        "normalized_count": 0,
        "truncated": False,
        "all_items_recognized": False,
    }


def observe_structured(
    vehicle, payload, observed_at, accepts, *, operation="cariad.climate.status.batch"
):
    """Keep capture-aware structured readings alongside the native scalars."""

    from .vehicle import window_heating_active
    from .attribute_runtime import commit_observation

    def put(key, value, captured, path, *, invalid=False):
        if value is not None:
            commit_observation(
                vehicle,
                key,
                {
                    "value": value,
                    "captured": captured,
                    "observed": observed_at.isoformat(),
                    "path": path,
                    "family": "cariad",
                    **(
                        {"informational": True, "detail": True}
                        if path.endswith(".requests")
                        else {}
                    ),
                    "operation": operation,
                    "job": path.split(".", 1)[0],
                    "status": "invalid_value"
                    if invalid
                    else "verified"
                    if timestamp_is_fresh(captured, observed_at)
                    else "readable_but_stale",
                },
                None,
                observed_at,
            )

    for key, path, field, normalizer, limit in (
        *(
            (key, path, "timers", _timer, 30)
            for key, path in TIMER_DETAIL_PATHS.items()
        ),
        ("door_detail", "access.accessStatus.value", "doors", _component, 30),
        ("window_detail", "access.accessStatus.value", "windows", _component, 30),
        ("light_detail", "vehicleLights.lightsStatus.value", "lights", _component, 30),
        (
            "window_heating_detail",
            "climatisation.windowHeatingStatus.value",
            "windowHeatingStatus",
            _window,
            12,
        ),
    ):
        block = read_json_path(payload, path)
        if isinstance(block, dict) and field in block:
            if normalizer is _timer:
                data = _schedule_array(block[field], normalizer, limit)
                data["vehicle_time"] = _zoned_datetime(block.get("timeInCar"))
            else:
                data = _array(block[field], normalizer, limit)
            put(
                key,
                data,
                block.get("carCapturedTimestamp"),
                path,
                invalid=normalizer is _window
                and window_heating_active(block.get(field)) is None,
            )
    # An empty warningLights object is not a healthy-state claim.
    warnings_path = "vehicleHealthWarnings.warningLights.value"
    warnings = read_json_path(payload, warnings_path)
    if isinstance(warnings, dict):
        lights = _array(warnings.get("warningLights"), _warning, 50)
        campaigns = _array(warnings.get("campaigns"), _warning, 50)
        put(
            "health_warning_evidence_detail",
            {
                "envelope_present": True,
                "warning_state": "reported"
                if lights and lights["normalized_count"]
                else "unknown",
                "empty_envelope": not bool(warnings),
                "tyre_warning_reported": True
                if isinstance(warnings.get("warningLights"), list)
                and any(_tyre_warning(row) for row in warnings["warningLights"][:50])
                else None,
                "warnings": lights,
                "campaigns": campaigns,
                "mileage_km": warnings["mileage_km"]
                if type(warnings.get("mileage_km")) in (int, float)
                and 0 <= warnings["mileage_km"] <= 2000000
                else None,
            },
            warnings.get("carCapturedTimestamp"),
            warnings_path,
        )
    readiness_path = "readiness.readinessStatus.value"
    readiness = read_json_path(payload, readiness_path)
    if isinstance(readiness, dict):
        connection = readiness.get("connectionState")
        warning = readiness.get("connectionWarning")
        data = {}
        if isinstance(connection, dict):
            data.update(
                _compact(
                    {
                        "online": _boolean(connection.get("isOnline")),
                        "active": _boolean(connection.get("isActive")),
                        "battery_power_level": _token(
                            connection.get("batteryPowerLevel")
                        ),
                        "daily_power_budget_available": _boolean(
                            connection.get("dailyPowerBudgetAvailable")
                        ),
                    }
                )
            )
        if isinstance(warning, dict):
            data.update(
                _compact(
                    {
                        "insufficient_battery_warning": _boolean(
                            warning.get("insufficientBatteryLevelWarning")
                        ),
                        "daily_power_budget_warning": _boolean(
                            warning.get("dailyPowerBudgetWarning")
                        ),
                    }
                )
            )
        if data:
            put(
                "readiness_detail",
                data,
                readiness.get("carCapturedTimestamp"),
                readiness_path,
            )
    for care_path in (
        "batteryChargingCare.chargingCareSettings.value",
        "charging.chargingCareSettings.value",
    ):
        care = read_json_path(payload, care_path)
        if isinstance(care, dict):
            mode = care.get("batteryCareMode")
            if mode in ("activated", "deactivated"):
                put(
                    "battery_care_detail",
                    {"mode": mode},
                    care.get("carCapturedTimestamp"),
                    care_path,
                )
    # Shared CARIAD reference schema; not evidence of Audi support unless read.
    for detail_key, path in (
        ("low_voltage_battery_detail", "lvBattery.lvBatteryStatus.value"),
        ("battery_support_detail", "batterySupport.batterySupportStatus.value"),
    ):
        value = read_json_path(payload, path)
        if isinstance(value, dict):
            state = value.get("batterySupport")
            if state in (
                "notAllowed",
                "pendingDisable",
                "disabled",
                "pendingEnable",
                "enabled",
            ):
                put(
                    detail_key,
                    {"battery_support": state},
                    value.get("carCapturedTimestamp"),
                    path,
                )
    block = read_json_path(payload, "access.accessStatus.value")
    if isinstance(block, dict):
        put(
            "access_overall_detail",
            _token(block.get("overallStatus")),
            block.get("carCapturedTimestamp"),
            "access.accessStatus.value.overallStatus",
        )
    # Request metadata has no vehicle capture of its own. It is informational,
    # never physical readback or proof of a matching command.
    for key, requests_path in (
        ("climate_requests_detail", "climatisation.climatisationStatus.requests"),
        (
            "climate_settings_requests_detail",
            "climatisation.climatisationSettings.requests",
        ),
        ("access_requests_detail", "access.accessStatus.requests"),
        ("charging_requests_detail", "charging.chargingStatus.requests"),
    ):
        requests = read_json_path(payload, requests_path)
        if isinstance(requests, list):
            put(
                key,
                _array(
                    requests,
                    partial(
                        _request_status,
                        climate=requests_path.startswith("climatisation."),
                    ),
                    30,
                ),
                None,
                requests_path,
            )
    services = read_json_path(payload, "userCapabilities.capabilitiesStatus.value")
    if isinstance(services, list):
        put(
            "connected_services_detail",
            _array(services, _service, 200),
            None,
            "userCapabilities.capabilitiesStatus.value",
        )


def details_for(vehicle, *keys):
    """Expose normalized data and its own provenance, never an invented timestamp."""
    result = {}
    for key in keys:
        row = vehicle.readings.get(key)
        if row is not None:
            data = row.get("value")
            if key == "charging_profile_context_detail" and isinstance(data, dict):
                # Profiles already have their own existing local HA attributes.
                data = {
                    k: v
                    for k, v in data.items()
                    if k not in ("profiles", "active_profile_id")
                }
            result[key.removesuffix("_detail")] = {
                "data": data,
                **reading_freshness_attributes(row),
                "source": row.get("path"),
            }
    return result
