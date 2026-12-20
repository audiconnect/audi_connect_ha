"""Only V3-owned Home Assistant entities. No V2 models or API adapters."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
    BinarySensorDeviceClass,
)
from homeassistant.components.device_tracker import (
    TrackerEntity,
    TrackerEntityDescription,
)
from homeassistant.components.device_tracker.const import SourceType
from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberDeviceClass,
    NumberMode,
)
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.components.lock import LockEntity, LockEntityDescription
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorDeviceClass,
    SensorStateClass,
    RestoreSensor,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
    PERCENTAGE,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..const import DOMAIN
from .auth import configured_spin
from .freshness import (
    movement_capture_valid,
    reading_freshness_attributes,
    timestamp_is_fresh,
)
from .attribute_runtime import last_known_observation
from .coordinator_clean import V3CleanCoordinator
from .vehicle import (
    V3Vehicle,
    CLIMATE_ON_STATES,
    CLIMATE_OFF_STATES,
    PROFILE_CURRENT_OPTIONS,
    active_profile_current,
    unique_charging_profile,
)
from .command_readback import (
    command_attributes,
    latest_projection_command,
    optimistic_expiry,
)
from .command_policy import supported_charge_modes
from .attribute_contracts import contract_for, binary_contract_for, semantic_value_issue
from .product_contract import (
    control_projection,
    control_reading,
    projection_reading,
    compatibility_hidden,
    canonical_entity_category,
    canonical_entity_presentation,
    stateful_controls,
    stateful_reading,
    superseded_control_button,
    trip_metric_contracts,
    trip_metric_value,
)


_DESCRIPTIONS = {
    "sensor": SensorEntityDescription,
    "binary_sensor": BinarySensorEntityDescription,
    "button": ButtonEntityDescription,
    "climate": ClimateEntityDescription,
    "device_tracker": TrackerEntityDescription,
    "lock": LockEntityDescription,
    "number": NumberEntityDescription,
    "select": SelectEntityDescription,
    "switch": SwitchEntityDescription,
}


def _product_description(
    key, vehicle=None, *, fallback=None, local=False, profile_id=None, category=None
):
    """HA owns translations; the product contract remains the English fallback."""
    platform, _, ident = key.partition(".")
    label, translation = (
        (None, None) if local else canonical_entity_presentation(key, vehicle)
    )
    label = label or fallback or ident.replace("_", " ").capitalize()
    placeholders = {"profile_id": str(profile_id)} if profile_id is not None else None
    if placeholders:
        label = label.format(**placeholders)
    category = category or (None if local else canonical_entity_category(key))
    return _DESCRIPTIONS[platform](
        key=ident,
        entity_category=EntityCategory(category) if category else None,
        name=label,
        translation_key=translation,
        translation_placeholders=placeholders,
    )


def _binding_status(profile, key):
    return (
        getattr(profile, "fast_bindings", {}).get(key, {}).get("status", "unknown")
        if profile is not None
        else "unknown"
    )


class V3BaseEntity(CoordinatorEntity[V3CleanCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator)
        self.vehicle = vehicle

    @property
    def available(self) -> bool:
        return getattr(self.vehicle, "inventory_present", True) and super().available

    @property
    def assumed_state(self) -> bool:
        """Use HA's native indicator for estimated control state."""
        if not isinstance(
            self, (ClimateEntity, SwitchEntity, LockEntity, NumberEntity, SelectEntity)
        ):
            return False
        source = (self.extra_state_attributes or {}).get("state_source")
        return source in ("optimistic", "last_known_vehicle") or (
            source == "unknown" and isinstance(self, (SwitchEntity, LockEntity))
        )

    def _control_attributes(
        self,
        capability,
        actions,
        *,
        attribute=None,
        reading=None,
        source=None,
        allow_last_known=False,
        correlate=True,
    ):
        """One metadata contract for all native vehicle controls."""
        engine = self.coordinator.engine
        profile = getattr(engine, "profiles", {}).get(self.vehicle.vin.lower())
        result = {
            "v3_capability": capability,
            **command_attributes(
                profile if correlate else None, capability, actions, attribute=attribute
            ),
            "control_actions": {
                action: engine.control_enabled(self.vehicle.vin, action, capability)
                for action in actions
            },
        }
        if profile is not None and getattr(engine, "auth", None) is not None:
            from .control_resolution import control_decision

            decisions = (
                {
                    action: control_decision(
                        self.vehicle, profile, engine.auth, capability, action
                    )
                    for action in actions
                }
                if hasattr(profile, "registry")
                else {}
            )
            if decisions:
                result["control_dispatch"] = {
                    action: {
                        "route_available": decision["route_available"],
                        "route_status": decision["route_status"],
                        "ready": decision["dispatch_ready"],
                        "reason": decision["dispatch_reason"],
                    }
                    for action, decision in decisions.items()
                }
        if reading is not None or attribute is not None:
            row = (
                reading
                if reading is not None
                else _control_reading(self.coordinator, self.vehicle, attribute)
            )
            optimistic = source == "optimistic"
            record = (
                latest_projection_command(profile, attribute) if optimistic else None
            )
            expiry = optimistic_expiry(record)
            result.update(
                reading_freshness_attributes(
                    row, allow_last_known=source == "last_known_vehicle"
                ),
                last_reported_state=last_known_observation(row).get("value"),
                state_source=source or "unknown",
                state_is_current=source == "vehicle",
                state_is_optimistic=optimistic,
                optimistic_expires_at=(
                    datetime.fromtimestamp(expiry, UTC).isoformat()
                    if expiry is not None
                    else None
                ),
            )
        return result

    @property
    def _device_model(self) -> str | None:
        name = self.vehicle.model.removeprefix("Audi ").strip()
        if name and self.vehicle.model_year:
            name = f"{name} {self.vehicle.model_year}"
        return name or None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self.vehicle.vin.lower())},
            manufacturer="Audi",
            name=self.vehicle.name,
            model=self._device_model,
            serial_number=self.vehicle.vin.upper(),
        )


_CLIMATE_OFF = frozenset(CLIMATE_OFF_STATES)
_CLIMATE_ON = frozenset(CLIMATE_ON_STATES)


def _control_reading(coordinator, vehicle, attribute):
    engine = getattr(coordinator, "engine", None)
    return control_reading(
        vehicle, attribute, registry=getattr(engine, "registry", None)
    )


def _reading_projection(coordinator, vehicle, attribute, *, allow_last_known=True):
    """Native control projection directly from status and command owners."""
    profile = getattr(getattr(coordinator, "engine", None), "profiles", {}).get(
        vehicle.vin.lower()
    )
    key = "climate" if attribute == "climatisationState" else attribute
    return control_projection(
        profile, key, _control_reading(coordinator, vehicle, attribute)
    )


def _climate_projection(coordinator, vehicle):
    state, source = _reading_projection(coordinator, vehicle, "climatisationState")
    if state in _CLIMATE_ON | _CLIMATE_OFF:
        return state, source
    return None, "unknown"


def _climate_effective_state(coordinator, vehicle):
    return _climate_projection(coordinator, vehicle)[0]


async def _send_climate(coordinator, vehicle, action, params=None):
    engine = coordinator.engine
    if not getattr(vehicle, "inventory_present", True) or not engine.control_enabled(
        vehicle.vin, action, "climate"
    ):
        raise HomeAssistantError(
            "Climate action unavailable; review the route or pending command in Audi Engineering Dashboard"
        )
    try:
        if params is None:
            await engine.send_control(vehicle.vin, action, "climate")
        else:
            await engine.send_control(vehicle.vin, action, "climate", params=params)
    except (RuntimeError, ValueError) as err:
        raise HomeAssistantError(str(err)) from err


class V3ClimateEntity(V3BaseEntity, ClimateEntity):
    """Native cabin climate: actual state, explicit on/off, optional setpoint."""

    entity_description = _product_description("climate.climatisation")
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 15
    _attr_max_temp = 30
    _attr_target_temperature_step = 0.5
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_climate_climatisation"
        self._requested_temperature = None

    def _enabled(self, action):
        return self.coordinator.engine.control_enabled(
            self.vehicle.vin, action, "climate"
        )

    @property
    def reported_target_temperature(self):
        value = last_known_observation(
            _control_reading(
                self.coordinator, self.vehicle, "climatisationTargetTemperatureC"
            )
        ).get("value")
        return value if type(value) in (int, float) and 15 <= value <= 30 else None

    @property
    def pending_dispatched_temperature(self):
        value, source = _reading_projection(
            self.coordinator, self.vehicle, "climatisationTargetTemperatureC"
        )
        return value if source == "optimistic" else None

    @property
    def native_target_temperature(self):
        if self._requested_temperature is not None and self._enabled(
            "start_with_settings"
        ):
            return self._requested_temperature
        value, _ = _reading_projection(
            self.coordinator, self.vehicle, "climatisationTargetTemperatureC"
        )
        return value if type(value) in (int, float) and 15 <= value <= 30 else None

    @property
    def target_temperature(self):
        return self.native_target_temperature

    @property
    def supported_features(self) -> ClimateEntityFeature:
        value = ClimateEntityFeature(0)
        if self._enabled("start_with_settings") or self._can_set_temperature():
            value |= ClimateEntityFeature.TARGET_TEMPERATURE
        if self._enabled("start") or (
            self._enabled("start_with_settings")
            and self.native_target_temperature is not None
        ):
            value |= ClimateEntityFeature.TURN_ON
        if self._enabled("stop"):
            value |= ClimateEntityFeature.TURN_OFF
        return value

    @property
    def available(self) -> bool:
        return (
            getattr(self.vehicle, "inventory_present", True)
            and self.coordinator.last_update_success
            and (
                _climate_effective_state(self.coordinator, self.vehicle) is not None
                or bool(self.supported_features)
            )
        )

    @property
    def hvac_mode(self) -> HVACMode | None:
        state = _climate_effective_state(self.coordinator, self.vehicle)
        if state in _CLIMATE_OFF:
            return HVACMode.OFF
        if state in _CLIMATE_ON:
            return HVACMode.HEAT_COOL
        return None

    @property
    def hvac_action(self) -> HVACAction | None:
        state, source = _climate_projection(self.coordinator, self.vehicle)
        if source != "vehicle":
            return None
        if state in _CLIMATE_OFF:
            return HVACAction.OFF
        # A requested ON is not proof of heating rather than cooling.
        return {
            "heating": HVACAction.HEATING,
            "cooling": HVACAction.COOLING,
            "ventilation": HVACAction.FAN,
        }.get(state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        engine = self.coordinator.engine
        profile = getattr(engine, "profiles", {}).get(self.vehicle.vin.lower())
        from .structured_details import details_for

        reported = _control_reading(
            self.coordinator, self.vehicle, "climatisationState"
        )
        row = last_known_observation(reported)
        known, stamp = row.get("value"), row.get("captured")
        known_source = "last_known_vehicle" if known is not None else "unknown"
        _, source = _climate_projection(self.coordinator, self.vehicle)
        return {
            **details_for(
                self.vehicle,
                "climate_timers_detail",
                "ventilation_timers_detail",
                "departure_climate_timers_detail",
                "window_heating_detail",
                "climate_requests_detail",
                "climate_settings_requests_detail",
            ),
            "climatisation_without_external_power": (
                self.vehicle.readings.get("climatisationWithoutExternalPower", {}).get(
                    "value"
                )
                if type(
                    self.vehicle.readings.get(
                        "climatisationWithoutExternalPower", {}
                    ).get("value")
                )
                is bool
                else None
            ),
            "api_route": self.vehicle.climate_source,
            **self._control_attributes(
                "climate",
                ("start", "stop", "start_with_settings"),
                attribute="climate",
                reading=reported,
                source=source,
                allow_last_known=True,
            ),
            "start_enabled": bool(
                self.supported_features & ClimateEntityFeature.TURN_ON
            ),
            "stop_enabled": self._enabled("stop"),
            "start_evidence": _binding_status(profile, "climate.start"),
            "stop_evidence": _binding_status(profile, "climate.stop"),
            "last_command": self.vehicle.last_command_result,
            "reported_target_temperature": self.reported_target_temperature,
            "staged_target_temperature": self._requested_temperature,
            "pending_dispatched_temperature": self.pending_dispatched_temperature,
            "target_temperature_source": (
                "local_pending"
                if self._requested_temperature is not None
                and self._enabled("start_with_settings")
                else _reading_projection(
                    self.coordinator, self.vehicle, "climatisationTargetTemperatureC"
                )[1]
            ),
            "last_reported_climate_state": self.vehicle.climate_state,
            "state_source": source,
            "state_is_current": source == "vehicle",
            "last_known_climate_state": known,
            "last_known_climate_at": stamp,
            "last_known_climate_source": known_source,
            "active_paths": len(getattr(profile, "active", {})),
        }

    def _can_set_temperature(self):
        return self.reported_target_temperature is not None and self._enabled(
            "set_settings"
        )

    async def async_set_temperature(self, **kwargs):
        value = kwargs.get("temperature")
        mode = kwargs.get("hvac_mode")
        if type(value) not in (int, float) or not 15 <= value <= 30:
            raise HomeAssistantError("Climate temperature must be 15..30 C")
        if mode not in (None, HVACMode.OFF, HVACMode.HEAT_COOL):
            raise HomeAssistantError("Unsupported climate mode")
        if mode is None and self._can_set_temperature():
            # A setpoint write is not a request to start the cabin heater.
            await _send_climate(
                self.coordinator, self.vehicle, "set_settings", {"temp_c": value}
            )
            self._requested_temperature = None
            self.async_write_ha_state()
            return
        if not self._enabled("start_with_settings"):
            raise HomeAssistantError("Temperature-bearing start is not enabled")
        # Off/unknown: stage locally; do not implicitly start. Commit a
        # dispatched setpoint only after the command owner accepts the request.
        if mode == HVACMode.OFF:
            await self.async_turn_off()
            self._requested_temperature = float(value)
        elif mode == HVACMode.HEAT_COOL or (
            self.hvac_mode == HVACMode.HEAT_COOL
            and _climate_projection(self.coordinator, self.vehicle)[1] == "vehicle"
        ):
            await self._send_target(float(value))
        else:
            self._requested_temperature = float(value)
        self.async_write_ha_state()

    async def _send_target(self, value):
        await _send_climate(
            self.coordinator, self.vehicle, "start_with_settings", {"temp_c": value}
        )
        self._requested_temperature = None

    async def async_set_hvac_mode(self, mode: HVACMode) -> None:
        if mode == HVACMode.OFF:
            await self.async_turn_off()
        elif mode == HVACMode.HEAT_COOL:
            await self.async_turn_on()
        else:
            raise HomeAssistantError("Unsupported climate mode")

    async def async_turn_on(self) -> None:
        # Normal ON uses the exact bodyless start. Only an explicit staged
        # target (or absence of a bodyless route) selects a settings start.
        if self._enabled("start_with_settings") and (
            self._requested_temperature is not None or not self._enabled("start")
        ):
            value = self.native_target_temperature
            if value is None:
                raise HomeAssistantError(
                    "No reported or explicitly selected climate target"
                )
            await self._send_target(value)
        elif self._enabled("start"):
            await _send_climate(self.coordinator, self.vehicle, "start")
            self._requested_temperature = None
        else:
            raise HomeAssistantError("No enabled climate start route")
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        await _send_climate(self.coordinator, self.vehicle, "stop")
        self.async_write_ha_state()


class V3HealthSensor(V3BaseEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"indexed_observations", "consumption_bands"})

    def __init__(self, coordinator, vehicle, kind):
        super().__init__(coordinator, vehicle)
        self.kind = kind
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{kind}"
        self.entity_description = _product_description("sensor." + kind)

    @property
    def available(self):
        return True

    @property
    def device_class(self):
        return (
            SensorDeviceClass.ENUM
            if self.kind in ("integration_status", "data_act_status")
            else None
        )

    @property
    def options(self):
        from .integration_health import HEALTH_STATES

        from .status_engine import DATA_ACT_CONNECTION_STATES

        if self.kind == "data_act_status":
            return DATA_ACT_CONNECTION_STATES
        return HEALTH_STATES if self.kind == "integration_status" else None

    def _health(self):
        return self.coordinator.engine.health.snapshot(
            self.coordinator.engine, self.vehicle
        )

    def _data_act(self):
        return self.coordinator.engine.status.data_act_poll_status(self.vehicle)

    @property
    def native_value(self):
        if self.kind == "data_act_status":
            return self._data_act()["connection_state"]
        data = self._health()
        if self.kind == "integration_status":
            return data["status"]
        return data["operational_error"] or "none"

    @property
    def extra_state_attributes(self):
        if self.kind == "data_act_status":
            from .attribute_runtime import (
                data_act_consumption_bands,
                data_act_indexed_details,
            )

            data = self._data_act()
            attrs = {
                key: data[key]
                for key in (
                    "result",
                    "last_attempt",
                    "last_success",
                    "retry_at",
                    "next_poll_at",
                    "rate_limit_streak",
                    "portal_file_created",
                    "newer_empty_portal_files",
                )
                if key in data
            }
            # Do not project prior-session optional observations while the
            # Status owner is withdrawing a revoked or disconnected source.
            if not self.vehicle.inventory_present or data["connection_state"] in (
                "not_configured",
                "credentials_required",
                "authorization_required",
                "vehicle_access_denied",
                "subscription_unavailable",
            ):
                return attrs
            if indexed := data_act_indexed_details(self.vehicle):
                attrs["indexed_observations"] = indexed
            if bands := data_act_consumption_bands(self.vehicle):
                attrs["consumption_bands"] = bands
            return attrs
        data = self._health()
        attrs = {
            "cloud_poll_succeeded": data["cloud_poll_succeeded"],
            "poll_error": data["poll_error"],
            "operational_error": data["operational_error"],
        }
        status = getattr(self.coordinator.engine, "status", None)
        if self.kind == "integration_status" and status is not None:
            # Preserve the existing source attribute for HA consumers.
            attrs["data_act"] = status.data_act_poll_status(self.vehicle)
        return attrs


class V3IntegrationProblem(V3BaseEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    entity_description = _product_description("binary_sensor.integration_problem")

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = (
            f"{vehicle.vin.lower()}_binary_sensor_integration_problem"
        )

    @property
    def available(self):
        return True

    @property
    def is_on(self):
        return self.coordinator.engine.health.snapshot(
            self.coordinator.engine, self.vehicle
        )["problem"]


class V3AccessSummary(V3BaseEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["open", "closed", "stale", "unknown_data"]

    def __init__(self, coordinator, vehicle, kind):
        super().__init__(coordinator, vehicle)
        self.kind = kind
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{kind}_status"
        self.entity_description = _product_description("sensor." + kind + "_status")

    @property
    def available(self):
        return getattr(self.vehicle, "inventory_present", True)

    @property
    def native_value(self):
        from .access_summary import access_summary

        state, _ = access_summary(self.vehicle, self.kind)
        return "unknown_data" if state == "unknown" else state

    @property
    def extra_state_attributes(self):
        from .access_summary import access_summary

        return access_summary(self.vehicle, self.kind)[1]


class V3StatusSensor(V3BaseEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"feature_coverage"})

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle, kind: str):
        super().__init__(coordinator, vehicle)
        self.kind = kind
        identifiers = {
            "cloud": "cloud_last_successful_poll",
            "age": "vehicle_data_age",
            "freshness": "vehicle_data_freshness",
            "discovery": "discovery_coverage",
        }
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{identifiers[kind]}"
        self.entity_description = _product_description("sensor." + identifiers[kind])

    @property
    def device_class(self):
        return (
            SensorDeviceClass.TIMESTAMP
            if self.kind == "cloud"
            else SensorDeviceClass.ENUM
            if self.kind == "freshness"
            else None
        )

    @property
    def options(self):
        return (
            ["fresh", "partial", "delayed", "stale", "unknown"]
            if self.kind == "freshness"
            else None
        )

    @property
    def state_class(self):
        return SensorStateClass.MEASUREMENT if self.kind == "age" else None

    def _discovery_progress(self, *, include_features=False):
        from .read_discovery import user_progress

        engine = self.coordinator.engine
        profile = getattr(engine, "profiles", {}).get(self.vehicle.vin.lower())
        if profile is None:
            return {}
        if hasattr(engine, "discovery_progress"):
            return engine.discovery_progress(
                self.vehicle, profile, include_features=include_features
            )
        return user_progress(
            self.vehicle, profile, engine.auth, include_features=include_features
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.kind in ("age", "freshness"):
            self.async_on_remove(
                async_track_time_interval(
                    self.hass, self._async_clock_tick, timedelta(minutes=5)
                )
            )

    @callback
    def _async_clock_tick(self, _now: datetime) -> None:
        self.async_write_ha_state()

    def _vehicle_age(self):
        from .freshness import vehicle_capture_summary

        return vehicle_capture_summary(self.vehicle)["vehicle_age_minutes"]

    def _freshness(self):
        from .freshness import vehicle_capture_summary

        return vehicle_capture_summary(self.vehicle)["vehicle_freshness"]

    @property
    def native_unit_of_measurement(self):
        return (
            UnitOfTime.MINUTES
            if self.kind == "age"
            else PERCENTAGE
            if self.kind == "discovery"
            else None
        )

    @property
    def available(self) -> bool:
        return True  # Diagnostic sensors stay visible during outages.

    @property
    def native_value(self):
        if self.kind == "discovery":
            return self._discovery_progress().get("read_assessment_percent")
        if self.kind == "cloud":
            return self.coordinator.engine.last_cloud_poll_success
        if self.kind in ("age", "freshness"):
            return self._vehicle_age() if self.kind == "age" else self._freshness()
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        engine = self.coordinator.engine
        if self.kind == "discovery":
            return self._discovery_progress(include_features=True)
        if self.kind in ("age", "freshness"):
            from .freshness import capture_coverage, vehicle_capture_summary
            from .structured_details import details_for

            now = datetime.now(UTC)
            coverage = capture_coverage(self.vehicle, now)
            result = {
                **vehicle_capture_summary(self.vehicle, now),
                "cloud_last_successful_poll": (
                    engine.last_cloud_poll_success.isoformat()
                    if engine.last_cloud_poll_success
                    else None
                ),
                "cloud_last_attempt": (
                    engine.last_cloud_poll_attempt.isoformat()
                    if engine.last_cloud_poll_attempt
                    else None
                ),
                "last_cloud_poll_succeeded": getattr(
                    engine,
                    "last_cloud_poll_succeeded",
                    self.coordinator.last_update_success,
                ),
                "job_capture_coverage": coverage,
            }
            if self.kind == "freshness":
                result.update(
                    details_for(self.vehicle, "readiness_detail"),
                    discovery=self._discovery_progress(),
                )
            return result
        if self.kind == "cloud":
            return {
                "cloud_poll_succeeded": getattr(
                    engine,
                    "last_cloud_poll_succeeded",
                    self.coordinator.last_update_success,
                ),
                "last_attempt": engine.last_cloud_poll_attempt.isoformat()
                if engine.last_cloud_poll_attempt
                else None,
                "requests": engine.transport.request_count
                if hasattr(engine.transport, "request_count")
                else None,
            }
        return {}


class V3WarningLightsSensor(V3BaseEntity, SensorEntity):
    """Project the existing bounded health evidence; no new read or state owner."""

    entity_description = _product_description("sensor.warning_lights")
    _attr_icon = "mdi:car-light-alert"
    _unrecorded_attributes = frozenset({"warnings"})

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_warning_lights"

    def _warning_items(self):
        row = self.vehicle.readings.get("health_warning_evidence_detail", {})
        value = row.get("value")
        if row.get("status") == "invalid_value" or not isinstance(value, dict):
            return None
        warnings = value.get("warnings")
        if not isinstance(warnings, dict) or not warnings.get("all_items_recognized"):
            return None
        return warnings["items"]

    @property
    def native_value(self):
        items = self._warning_items()
        return len(items) if items is not None else None

    @property
    def available(self):
        return getattr(self.vehicle, "inventory_present", True) and (
            self.native_value is not None
        )

    @property
    def extra_state_attributes(self):
        items = self._warning_items()
        row = self.vehicle.readings.get("health_warning_evidence_detail")
        return {
            **reading_freshness_attributes(row, allow_last_known=True),
            "warnings": items,
            "texts": (
                [item["text"] for item in items if item.get("text")]
                if items is not None
                else None
            ),
        }


class V3LocalServiceSensor(V3BaseEntity, SensorEntity):
    """Historical local dealer/service entities, not Audi cloud diagnostics."""

    def __init__(self, coordinator, vehicle, kind):
        super().__init__(coordinator, vehicle)
        self.kind = kind
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{kind}"
        self.entity_description = _product_description("sensor." + kind)
        self._attr_icon = "mdi:store" if kind == "local_dealer" else "mdi:car-wrench"

    @property
    def available(self):
        return True

    def _local(self):
        # Shared config-only helper; no V2 model or business API.
        from ..local_extensions import get_local_dealer

        return get_local_dealer(self.coordinator.engine.entry.options, self.vehicle.vin)

    def _value(self, ident):
        row = self.vehicle.readings.get(ident)
        return (
            last_known_observation(row).get("value")
            if _reading_available(row, allow_last_known=True)
            else None
        )

    @property
    def native_value(self):
        if self.kind == "local_dealer":
            return self._local().get("dealer_name", "Not configured")
        numbers = [
            x
            for x in (
                self._value("MAINTENANCE_INTERVAL_TIME_TO_INSPECTION"),
                self._value("MAINTENANCE_INTERVAL_TIME_TO_OIL_CHANGE"),
            )
            if type(x) in (int, float)
        ]
        if any(x <= 0 for x in numbers):
            return "overdue"
        if any(x <= 30 for x in numbers):
            return "due_soon"
        if numbers:
            return "scheduled"
        return (
            "appointment_recorded"
            if self._local().get("next_service_date")
            else "unknown"
        )

    @property
    def extra_state_attributes(self):
        data = self._local()
        if self.kind == "local_dealer":
            return {
                "source": "Home Assistant local configuration (not Audi)",
                "configured": bool(data),
                "configuration_path": "Audi Connect > Configure > Edit dealer and local service details",
                **{k: v for k, v in data.items() if k != "dealer_name"},
            }
        from .structured_details import details_for

        # The summary combines inspection/oil countdowns. Never label the
        # composite fresh when a contributing measurement is retained/undated.
        qualities = [
            reading_freshness_attributes(
                self.vehicle.readings.get(ident), allow_last_known=True
            )["vehicle_freshness"]
            for ident in (
                "MAINTENANCE_INTERVAL_TIME_TO_INSPECTION",
                "MAINTENANCE_INTERVAL_TIME_TO_OIL_CHANGE",
            )
            if type(self._value(ident)) in (int, float)
        ]
        freshness = (
            "unknown"
            if "unknown" in qualities
            else "stale_last_known"
            if any(q.startswith("stale") for q in qualities)
            else "fresh"
            if qualities
            else None
        )
        return {
            **({"vehicle_freshness": freshness} if freshness else {}),
            **details_for(
                self.vehicle,
                "health_warning_evidence_detail",
                "low_voltage_battery_detail",
                "battery_support_detail",
            ),
            "inspection_due_days": self._value(
                "MAINTENANCE_INTERVAL_TIME_TO_INSPECTION"
            ),
            "inspection_due_km": self._value(
                "MAINTENANCE_INTERVAL_DISTANCE_TO_INSPECTION"
            ),
            "oil_service_due_days": self._value(
                "MAINTENANCE_INTERVAL_TIME_TO_OIL_CHANGE"
            ),
            "oil_service_due_km": self._value(
                "MAINTENANCE_INTERVAL_DISTANCE_TO_OIL_CHANGE"
            ),
            "next_appointment_local": data.get("next_service_date"),
            "warranty_expiry_local": data.get("warranty_expiry"),
            "maintenance_source": "Audi vehicleHealthInspection when reported",
            "appointment_source": "Home Assistant local configuration, not Audi",
        }


class V3ApiQuotaSensor(V3BaseEntity, RestoreSensor):
    """One account-level HA entity; never multiply quota sensors per VIN."""

    entity_description = _product_description("sensor.api_requests_remaining")
    _attr_icon = "mdi:api"

    def __init__(self, coordinator, vehicle, entry_id):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{entry_id}_api_requests_remaining"
        self._restored_native_value: int | None = None
        self._restored_last_observed: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator.engine.transport.remaining_calls is not None:
            return
        restored = await self.async_get_last_sensor_data()
        if (
            restored is not None
            and type(restored.native_value) is int
            and restored.native_value >= 0
        ):
            self._restored_native_value = restored.native_value
        last_state = await self.async_get_last_state()
        if last_state is not None:
            if self._restored_native_value is None and last_state.state.isdigit():
                self._restored_native_value = int(last_state.state)
            historical = last_state.attributes.get("last_known_remaining")
            if (
                self._restored_native_value is None
                and type(historical) is int
                and historical >= 0
            ):
                self._restored_native_value = historical
            stamp = last_state.attributes.get("last_observed")
            if isinstance(stamp, str):
                self._restored_last_observed = stamp

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        # Unknown current allowance is not the last historical sensor value.
        return self.coordinator.engine.transport.remaining_calls

    @property
    def extra_state_attributes(self):
        transport = self.coordinator.engine.transport
        stamp = getattr(transport, "remaining_calls_observed_at", None)
        if transport.remaining_calls is not None:
            return {
                "last_observed": stamp.isoformat() if stamp else None,
                "value_restored": False,
                "value_source": "last_reported_header",
                "value_is_current": False,
            }
        return {
            "last_observed": self._restored_last_observed,
            "value_restored": self._restored_native_value is not None,
            "value_source": "last_known"
            if self._restored_native_value is not None
            else "unknown",
            "value_is_current": False,
            "current_remaining": None,
            "last_known_remaining": self._restored_native_value,
        }


class V3CloudRefreshButton(V3BaseEntity, ButtonEntity):
    entity_description = _product_description("button.v3_refresh_cloud")
    _attr_icon = "mdi:cloud-refresh"

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_button_v3_refresh_cloud"

    @property
    def available(self) -> bool:
        # An account refresh is independent of one VIN or a failed cloud poll.
        return True

    async def async_press(self) -> None:
        # GET refresh; not a vehicle-wake POST. Polling budget stays enforced.
        await self.coordinator.async_request_refresh()


def _reading_age_minutes(captured: str | None) -> float | None:
    from .freshness import capture_age_minutes

    return capture_age_minutes(captured)


def _reading_available(
    reading: dict[str, Any] | None,
    *,
    allow_last_known: bool = False,
) -> bool:
    if allow_last_known:
        reading = last_known_observation(reading)
        return reading.get("status") in ("verified", "readable_but_stale")
    if (
        not reading
        or reading.get("value") is None
        or reading.get("status") == "invalid_value"
    ):
        return False
    captured_age = _reading_age_minutes(reading.get("captured"))
    if captured_age is not None:
        return captured_age <= 60
    # MBB legacy responses may not include a vehicle capture timestamp.
    # Expose only *recently observed cloud values*, with explicitly unknown
    # vehicle freshness; never call them verified-fresh vehicle data.
    observed_age = _reading_age_minutes(reading.get("observed"))
    return bool(
        reading.get("family") == "mbb"
        and reading.get("status") == "readable_but_stale"
        and observed_age is not None
        and observed_age <= 60
    )


def _sensor_projection(sensor):
    registry = getattr(
        getattr(getattr(sensor, "coordinator", None), "engine", None), "registry", None
    )
    return projection_reading(sensor.vehicle, sensor.attribute, registry=registry)


class V3ReadOnlySensor(V3BaseEntity, SensorEntity):
    """Read-only V3 entity reusing a historical V2 unique ID where mapped."""

    def __init__(
        self,
        coordinator: V3CleanCoordinator,
        vehicle: V3Vehicle,
        attribute: dict[str, Any],
    ):
        super().__init__(coordinator, vehicle)
        self.attribute = attribute
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{attribute['entity_key']}"
        contract = attribute.get("contract") or contract_for(attribute["entity_key"])
        self._attr_entity_registry_visible_default = not compatibility_hidden(
            vehicle, "sensor." + attribute["entity_key"]
        )
        self._semantic_contract = contract
        self._allow_last_known = contract.get("display_last_known", False) is True
        self.entity_description = _product_description(
            "sensor." + attribute["entity_key"],
            vehicle,
            fallback=contract.get("name"),
            local=bool(attribute.get("local")),
            category=contract.get("category"),
        )
        self._attr_native_unit_of_measurement = contract.get("unit")
        self._attr_icon = contract.get("icon")
        if contract.get("device_class"):
            self._attr_device_class = SensorDeviceClass(contract["device_class"])
        if contract.get("state_class"):
            self._attr_state_class = SensorStateClass(contract["state_class"])
        if contract.get("precision") is not None:
            self._attr_suggested_display_precision = contract["precision"]

    @property
    def options(self):
        # Localize existing vocabulary states in native Home Assistant.
        # Preserve unexpected OEM tokens rather than changing the public value.
        options = self._semantic_contract.get("options")
        if options is None:
            return None
        value = self.native_value
        return (
            [*options, value]
            if isinstance(value, str) and value not in options
            else list(options)
        )

    def _display_history(self, reading):
        return self._allow_last_known and (
            not self._semantic_contract.get("require_valid_observation")
            or reading.get("status") != "invalid_value"
        )

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        if self.attribute.get("entity_key") == "car_type" and not self.attribute.get(
            "local"
        ):
            from .vehicle import powertrain_identity

            return powertrain_identity(self.vehicle)["value"] is not None
        profile = getattr(
            getattr(self.coordinator, "engine", None), "profiles", {}
        ).get(self.vehicle.vin.lower())
        if profile and self.attribute["id"] in getattr(
            profile, "attribute_disabled", ()
        ):
            return False
        if self.attribute.get("local") and (
            not profile or self.attribute["id"] not in profile.attribute_routes
        ):
            return False
        reading = _sensor_projection(self)[1] or {}
        display_history = self._display_history(reading)
        value_row = last_known_observation(reading) if display_history else reading
        return _reading_available(
            reading, allow_last_known=display_history
        ) and not semantic_value_issue(
            self.attribute["entity_key"],
            value_row.get("value"),
            self._semantic_contract,
        )

    @property
    def native_value(self):
        if self.attribute.get("entity_key") == "car_type" and not self.attribute.get(
            "local"
        ):
            from .vehicle import powertrain_identity

            return powertrain_identity(self.vehicle)["value"]
        reading = _sensor_projection(self)[1] or {}
        if self._display_history(reading):
            reading = last_known_observation(reading)
        value = (
            reading.get("value") if reading.get("status") != "invalid_value" else None
        )
        if semantic_value_issue(
            self.attribute["entity_key"], value, self._semantic_contract
        ):
            return None
        if self.device_class == SensorDeviceClass.TIMESTAMP:
            from .attribute_runtime import _capture_in_utc

            return _capture_in_utc(value)
        if (
            self.attribute["id"] in ("vehicleReportedOnline", "vehicleReportedActive")
            and type(value) is bool
        ):
            return (
                ("online" if value else "offline")
                if self.attribute["id"] == "vehicleReportedOnline"
                else ("active" if value else "inactive")
            )
        if self.attribute["id"] == "externalPower":
            return {"ready": "Ready", "unavailable": "Not Ready"}.get(value, value)
        if self.attribute["id"] == "chargingPlugAutoUnlock":
            return {"on": "enabled", "off": "disabled"}.get(value, value)
        return value if isinstance(value, (str, int, float, bool)) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.attribute.get("entity_key") == "car_type" and not self.attribute.get(
            "local"
        ):
            from .vehicle import powertrain_identity

            evidence = powertrain_identity(self.vehicle)
            from .structured_details import details_for

            return {
                "classification_sources": evidence["sources"],
                "classification_conflict": evidence["conflict"],
                **details_for(self.vehicle, "connected_services_detail"),
            }
        source, reading = _sensor_projection(self)
        reading = reading or {}
        from .structured_details import details_for

        detail_keys = {
            "doors_trunk_status": (
                "door_detail",
                "window_detail",
                "access_overall_detail",
                "light_detail",
                "access_requests_detail",
            ),
            "charging_timer_enabled_count": (
                "charging_timers_detail",
                "departure_charging_timers_detail",
                "battery_care_detail",
                "charging_profile_context_detail",
            ),
            "climatisation_timer_enabled_count": (
                "climate_timers_detail",
                "ventilation_timers_detail",
                "departure_climate_timers_detail",
            ),
            "charging_state": (
                "charging_requests_detail",
                "charging_timers_detail",
                "departure_charging_timers_detail",
                "battery_care_detail",
                "charging_profile_context_detail",
            ),
            "charging_mode": (
                "charging_timers_detail",
                "departure_charging_timers_detail",
                "battery_care_detail",
                "charging_profile_context_detail",
            ),
            "state_of_charge": (
                "minimumChargeLimit",
                "navigationTargetSOC",
                "hvBatteryMinimumTemperature",
                "hvBatteryMaximumTemperature",
            ),
            "remaining_charging_time": ("navigationRemainingChargingTime",),
            "vehicle_reported_online": ("readiness_detail",),
            "vehicle_reported_active": ("readiness_detail",),
        }
        details = details_for(
            self.vehicle, *detail_keys.get(self.attribute.get("entity_key"), ())
        )
        if self.attribute.get("entity_key") in (
            "charging_mode",
            "charging_state",
            "charging_timer_enabled_count",
        ):
            preferred = self.vehicle.readings.get("preferredChargeMode", {})
            details["preferred_charge_mode"] = (
                preferred.get("value")
                if preferred.get("value") in ("manual", "timer")
                else None
            )
            details["preferred_charge_mode_captured"] = preferred.get("captured")
        if self.attribute.get("entity_key") == "charging_state":
            # Inspect advertised modes even when no executable select exists.
            # These are observations only; never use them as a second write gate.
            options = self.vehicle.readings.get("availableChargeModes", {})
            if options:
                details["available_charge_modes"] = {
                    "data": options.get("value"),
                    "last_known_advertised_modes": options.get(
                        "discovered_options", []
                    ),
                    **reading_freshness_attributes(options),
                }
        if self.attribute.get("entity_key") == "charging_timer_enabled_count":
            details.update(
                {
                    "charging_profiles": self.vehicle.charging_profiles,
                    "active_charging_profile_id": self.vehicle.active_charging_profile_id,
                    "charging_profiles_captured": self.vehicle.charging_profiles_captured,
                }
            )
        if self.attribute.get("entity_key") == "range":
            from .product_contract import normalized_range_details

            details = normalized_range_details(self.vehicle)
        return {
            **details,
            "v3_capability": self.attribute["capability"],
            "v2_attribute": self.attribute["id"],
            "observed_source": source,
            **reading_freshness_attributes(
                reading, allow_last_known=self._display_history(reading)
            ),
        }


class V3TripSensor(V3BaseEntity, SensorEntity):
    """Historical V2 trip timestamp plus normalized, unit-explicit attributes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, vehicle, key):
        super().__init__(coordinator, vehicle)
        self.key = key
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{key}"
        self.entity_description = _product_description("sensor." + key)

    @property
    def native_value(self):
        from .attribute_runtime import _capture_in_utc

        return _capture_in_utc(self.vehicle.trips.get(self.key, {}).get("timestamp"))

    @property
    def available(self):
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        return self.native_value is not None

    @property
    def extra_state_attributes(self):
        return {
            k: v
            for k, v in self.vehicle.trips.get(self.key, {}).items()
            if k not in ("tripID", "timestamp") and v is not None
        }


class V3TripHistorySensor(V3BaseEntity, SensorEntity):
    """Native access to normalized observed trips; not a lifetime meter."""

    entity_description = _product_description("sensor.trip_history")
    _attr_icon = "mdi:map-clock-outline"
    _unrecorded_attributes = frozenset({"trips"})

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_trip_history"

    @property
    def available(self):
        return getattr(self.vehicle, "inventory_present", True) and bool(
            self.vehicle.trip_history
        )

    @property
    def native_value(self):
        return len(self.vehicle.trip_history) if self.vehicle.trip_history else None

    @property
    def extra_state_attributes(self):
        from .trips import MAX_TRIP_HISTORY, MAX_TRIP_ENTITY_ROWS

        rows = self.vehicle.trip_history
        return {
            "trips": [
                {
                    k: v
                    for k, v in row.items()
                    if k not in ("tripID", "source", "units") and v is not None
                }
                for row in rows[:MAX_TRIP_ENTITY_ROWS]
            ],
            "units": rows[0].get("units", {}) if rows else {},
            "newest_trip": rows[0]["timestamp"] if rows else None,
            "oldest_trip": rows[-1]["timestamp"] if rows else None,
            "history_limit": MAX_TRIP_HISTORY,
            "entity_row_limit": MAX_TRIP_ENTITY_ROWS,
            "archived_count": len(rows),
            "additional_rows_available": len(rows) > MAX_TRIP_ENTITY_ROWS,
            "coverage": "observed_records",
        }


class V3TripMetricSensor(V3BaseEntity, SensorEntity):
    """A completed-trip measurement, not a continuously accruing meter."""

    def __init__(self, coordinator, vehicle, key):
        super().__init__(coordinator, vehicle)
        self.key = key
        self.contract = trip_metric_contracts()[key]
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_{key}"
        self.entity_description = _product_description("sensor." + key)
        self._attr_native_unit_of_measurement = self.contract["unit"]
        self._attr_suggested_display_precision = self.contract["precision"]
        if self.contract["device_class"]:
            self._attr_device_class = SensorDeviceClass(self.contract["device_class"])
        # Per-trip values must never be total_increasing. Long-term trip
        # counters can reset; do not promise lifetime-meter statistics yet.
        self._attr_state_class = None

    @property
    def native_value(self):
        return trip_metric_value(self.vehicle, self.key)

    @property
    def available(self):
        return (
            getattr(self.vehicle, "inventory_present", True)
            and self.native_value is not None
        )

    @property
    def extra_state_attributes(self):
        trip = self.vehicle.trips.get(self.contract["source"], {})
        return {
            "trip_ended": trip.get("timestamp"),
            "trip_scope": self.contract["source"],
        }


class V3ReadOnlyBinarySensor(V3BaseEntity, BinarySensorEntity):
    """Mirror V2's binary conversion for fields with an actual known mapping."""

    def __init__(
        self,
        coordinator: V3CleanCoordinator,
        vehicle: V3Vehicle,
        attribute: dict[str, Any],
    ):
        super().__init__(coordinator, vehicle)
        self.attribute = attribute
        self._attr_unique_id = (
            f"{vehicle.vin.lower()}_binary_sensor_{attribute['entity_key']}"
        )
        contract = attribute.get("contract") or binary_contract_for(
            attribute["entity_key"]
        )
        self._allow_last_known = (
            not attribute.get("local") and contract.get("display_last_known") is True
        )
        self.entity_description = _product_description(
            "binary_sensor." + attribute["entity_key"],
            vehicle,
            fallback=contract.get("name"),
            local=bool(attribute.get("local")),
            category=contract.get("category"),
        )
        if contract.get("device_class"):
            self._attr_device_class = BinarySensorDeviceClass(contract["device_class"])
        self._attr_icon = contract.get("icon")

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        profile = getattr(
            getattr(self.coordinator, "engine", None), "profiles", {}
        ).get(self.vehicle.vin.lower())
        if profile and self.attribute["id"] in getattr(
            profile, "attribute_disabled", ()
        ):
            return False
        if self.attribute.get("local") and (
            not profile or self.attribute["id"] not in profile.attribute_routes
        ):
            return False
        reading = _sensor_projection(self)[1]
        if self.is_on is None:
            return False
        return _reading_available(reading, allow_last_known=self._allow_last_known)

    @property
    def is_on(self) -> bool | None:
        reading = _sensor_projection(self)[1]
        if not reading:
            return None
        if self.attribute["id"] == "is_moving" and not movement_capture_valid(reading):
            return None
        if self._allow_last_known:
            reading = last_known_observation(reading)
        value = reading.get("value")
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            key = self.attribute["entity_key"]
            # V2 accessors normalize these raw Audi status enums before the
            # legacy binary platform sees them. V3 must do the same.
            if key == "plug_state":
                return {"connected": True, "disconnected": False}.get(normalized)
            if key == "plug_lock_state":
                return {"locked": False, "unlocked": True}.get(normalized)
            if normalized in ("normal", "false", "off", "inactive", "closed", "locked"):
                return False
            if normalized in ("true", "on", "active", "open", "unlocked"):
                return True
            return None
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        reading = _sensor_projection(self)[1] or {}
        return {
            "v3_capability": self.attribute["capability"],
            **reading_freshness_attributes(
                reading, allow_last_known=self._allow_last_known
            ),
        }


# Native HA controls are created only for personally verified route mappings.
# The workbench always shows unverified candidates without injecting unusable
# lock/button/switch entities into a customer's HA device.
class V3ControlButton(V3BaseEntity, ButtonEntity):
    def __init__(
        self,
        coordinator: V3CleanCoordinator,
        vehicle: V3Vehicle,
        descriptor: tuple[str, str, str, str, str],
    ):
        super().__init__(coordinator, vehicle)
        self.key, label, self._attr_icon, self.capability, self.action = descriptor
        self.entity_description = _product_description(
            "button." + self.key, fallback=label
        )
        self._attr_unique_id = f"{vehicle.vin.lower()}_button_{self.key}"
        if superseded_control_button(coordinator.engine, vehicle, "button." + self.key):
            self._attr_entity_registry_visible_default = False
        if self.key == "wake_vehicle_modern":
            self._attr_entity_registry_enabled_default = False

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        return (
            self.coordinator.last_update_success
            and self.coordinator.engine.control_enabled(
                self.vehicle.vin, self.action, self.capability
            )
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        profile = self.coordinator.engine.profiles.get(self.vehicle.vin.lower())
        return {
            **self._control_attributes(self.capability, (self.action,)),
            "api_route": (
                getattr(profile, "fast_bindings", {})
                .get(f"{self.capability}.{self.action}", {})
                .get("operation")
                if profile
                else None
            ),
            "binding_evidence": _binding_status(
                profile, f"{self.capability}.{self.action}"
            ),
            "last_command": self.vehicle.last_command_result,
        }

    async def async_press(self) -> None:
        if not self.available:
            raise HomeAssistantError(
                "Control unavailable; review Audi Engineering Dashboard"
            )
        try:
            await self.coordinator.engine.send_control(
                self.vehicle.vin, self.action, self.capability
            )
        except (ValueError, RuntimeError) as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()


class V3OperationalSwitch(V3BaseEntity, SwitchEntity):
    """One normalized stateful control, using the same command owner as buttons."""

    def __init__(self, coordinator, vehicle, key):
        super().__init__(coordinator, vehicle)
        self.key = key
        self.definition = stateful_controls()[key]
        self._attr_unique_id = f"{vehicle.vin.lower()}_switch_{key}"
        self.entity_description = _product_description("switch." + key)
        self._attr_icon = self.definition["icon"]

    def _enabled(self, action):
        return self.coordinator.engine.control_enabled(
            self.vehicle.vin, self.definition[action], self.definition["capability"]
        )

    @property
    def available(self):
        return (
            getattr(self.vehicle, "inventory_present", True)
            and self.coordinator.last_update_success
            and self._enabled("on")
            and self._enabled("off")
        )

    def _projection(self):
        from .vehicle import charging_active

        value, source = _reading_projection(
            self.coordinator,
            self.vehicle,
            self.definition["attribute"],
        )
        state = (
            charging_active(value)
            if self.key == "charging"
            else value
            if type(value) is bool
            else None
        )
        return state, source

    @property
    def is_on(self):
        return self._projection()[0]

    @property
    def extra_state_attributes(self):
        from .structured_details import details_for

        row, state = stateful_reading(
            self.vehicle,
            self.key,
            registry=getattr(self.coordinator.engine, "registry", None),
        )
        return {
            **(
                details_for(self.vehicle, "charging_requests_detail")
                if self.key == "charging"
                else {}
            ),
            **self._control_attributes(
                self.definition["capability"],
                (self.definition["on"], self.definition["off"]),
                attribute=self.definition["attribute"],
                reading=row or {},
                source=self._projection()[1],
            ),
            "last_reported_state": state,
            "on_enabled": self._enabled("on"),
            "off_enabled": self._enabled("off"),
        }

    async def _send(self, action):
        if not self.available or not self._enabled(action):
            raise HomeAssistantError(
                "Vehicle action unavailable; review Audi Engineering Dashboard"
            )
        try:
            await self.coordinator.engine.send_control(
                self.vehicle.vin, self.definition[action], self.definition["capability"]
            )
        except (ValueError, RuntimeError) as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._send("on")

    async def async_turn_off(self, **kwargs):
        await self._send("off")


class V3ModelSensor(V3BaseEntity, SensorEntity):
    """Manufacturer inventory, not a vehicle capture or a nickname."""

    _unrecorded_attributes = frozenset({"vehicle_image_url", "entity_picture"})
    entity_description = _product_description("sensor.model")
    _attr_icon = "mdi:car-info"

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_model"

    def _handle_coordinator_update(self):
        # Entity identity survives temporary missing inventory. Update the
        # existing HA device when a real manufacturer model arrives later.
        if self.hass is not None and self.vehicle.model:
            from homeassistant.helpers import device_registry as dr

            registry = dr.async_get(self.hass)
            identifier = (DOMAIN, self.vehicle.vin.lower())
            lookup = getattr(registry, "async_get_device_by_identifier", None)
            if lookup is not None:
                device = lookup(identifier, self.coordinator.config_entry.entry_id)
            else:
                # The supported HA 2026.7 floor predates the scoped lookup.
                device = registry.async_get_device(identifiers={identifier})
            model = self._device_model
            if device is not None and model and device.model != model:
                registry.async_update_device(device.id, model=model)
        super()._handle_coordinator_update()

    @property
    def entity_picture(self):
        return self.vehicle.image_url

    @property
    def native_value(self):
        return self.vehicle.model or self.vehicle.registry_model or None

    @property
    def available(self):
        return getattr(self.vehicle, "inventory_present", True) and (
            self.native_value is not None or bool(self.vehicle.model_year)
        )

    @property
    def extra_state_attributes(self):
        from .vehicle import powertrain_identity

        identity = powertrain_identity(self.vehicle)
        from .structured_details import details_for

        return {
            **details_for(self.vehicle, "connected_services_detail"),
            "model_family": self.vehicle.model_family or None,
            "model_year": self.vehicle.model_year or None,
            "model_source": self.vehicle.model_source or None,
            "identity_restored": self.vehicle.identity_restored,
            "identity_observed_at": self.vehicle.identity_observed_at,
            "identity_operation": self.vehicle.identity_operation,
            "year_operation": self.vehicle.year_operation,
            "year_observed_at": self.vehicle.year_observed_at,
            "presentation_source": "manufacturer"
            if self.vehicle.model
            else "ha_registry_last_known"
            if self.vehicle.registry_model
            else None,
            "vehicle_image_url": self.vehicle.image_url,
            "vehicle_image_status": self.vehicle.image_status,
            "vehicle_type": identity["value"],
            "classification_sources": identity["sources"],
            "classification_conflict": identity["conflict"],
        }


class V3ClimateQuickSwitch(V3BaseEntity, SwitchEntity):
    entity_description = _product_description("switch.climate_quick_control")
    _attr_entity_registry_visible_default = False
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:car-air-conditioner"

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_switch_climate_quick_control"

    @property
    def is_on(self) -> bool | None:
        state = _climate_effective_state(self.coordinator, self.vehicle)
        return (
            True if state in _CLIMATE_ON else False if state in _CLIMATE_OFF else None
        )

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        engine = self.coordinator.engine
        # A stale vehicle state is unknown, not a disabled explicit action.
        return (
            self.coordinator.last_update_success
            and engine.control_enabled(self.vehicle.vin, "start")
            and engine.control_enabled(self.vehicle.vin, "stop")
        )

    @property
    def extra_state_attributes(self):
        return self._control_attributes(
            "climate",
            ("start", "stop", "start_with_settings"),
            attribute="climate",
            reading=_control_reading(
                self.coordinator, self.vehicle, "climatisationState"
            ),
            source=_climate_projection(self.coordinator, self.vehicle)[1],
            allow_last_known=True,
        )

    async def async_turn_on(self, **kwargs) -> None:
        if not self.available:
            raise HomeAssistantError(
                "Climate ON/OFF requires available verified controls"
            )
        await _send_climate(self.coordinator, self.vehicle, "start")
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        if not self.available:
            raise HomeAssistantError(
                "Climate ON/OFF requires available verified controls"
            )
        await _send_climate(self.coordinator, self.vehicle, "stop")
        self.async_write_ha_state()


class V3LockEntity(V3BaseEntity, LockEntity):
    entity_description = _product_description("lock.lock")
    _attr_icon = "mdi:car-door-lock"

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_lock_lock"

    @property
    def is_locked(self) -> bool | None:
        # No silent assumption that an unavailable lock status means unlocked.
        raw, _ = _reading_projection(self.coordinator, self.vehicle, "doorLockStatus")
        if not isinstance(raw, str):
            return None
        value = raw.strip().lower()
        if value == "locked":
            return True
        if value == "unlocked":
            return False
        return None

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        engine = self.coordinator.engine
        pin = configured_spin(engine.auth)
        # A sleeping vehicle retains its last observation; dispatch remains gated.
        return (
            self.coordinator.last_update_success
            and bool(pin)
            and (
                engine.control_enabled(self.vehicle.vin, "lock", "access")
                or engine.control_enabled(self.vehicle.vin, "unlock", "access")
                or self.is_locked is not None
            )
        )

    @property
    def extra_state_attributes(self):
        _, source = _reading_projection(
            self.coordinator, self.vehicle, "doorLockStatus"
        )
        attrs = self._control_attributes(
            "access", ("lock", "unlock"), attribute="doorLockStatus", source=source
        )
        return {
            **attrs,
            "lock_enabled": attrs["control_actions"]["lock"],
            "unlock_enabled": attrs["control_actions"]["unlock"],
        }

    async def _send_access(self, action):
        # Dispatch uses the same authoritative guard as Workbench. Do not
        # turn a pending review or cooldown into a false authorization error.
        if not getattr(self.vehicle, "inventory_present", True):
            raise HomeAssistantError("Audi vehicle is not present in inventory")
        if not self.coordinator.last_update_success:
            raise HomeAssistantError("Audi connection unavailable")
        if not configured_spin(self.coordinator.engine.auth):
            raise HomeAssistantError("Audi S-PIN is not configured")
        try:
            await self.coordinator.engine.send_control(
                self.vehicle.vin, action, "access"
            )
        except (ValueError, RuntimeError) as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_lock(self, **kwargs) -> None:
        await self._send_access("lock")

    async def async_unlock(self, **kwargs) -> None:
        await self._send_access("unlock")


class V3ParkedTracker(V3BaseEntity, TrackerEntity):
    """V2-compatible GPS entity for the car's last PARKED position, not live GPS."""

    entity_description = _product_description("device_tracker.position")
    # HA 2026.11 BaseTrackerEntity otherwise overrides the description.
    _attr_entity_category = None
    _attr_icon = "mdi:car"
    _attr_should_poll = False
    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_device_tracker_position"

    def _coordinates(self) -> tuple[float, float] | None:
        position = self.vehicle.position
        if not isinstance(position, dict):
            return None
        from .parking import parked_coordinates

        return parked_coordinates(position.get("latitude"), position.get("longitude"))

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        return self._coordinates() is not None

    @property
    def latitude(self) -> float | None:
        coords = self._coordinates()
        return coords[0] if coords else None

    @property
    def longitude(self) -> float | None:
        coords = self._coordinates()
        return coords[1] if coords else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        position = self.vehicle.position or {}
        captured = position.get("timestamp")
        row = self.vehicle.readings.get("position_last_updated", {})
        attrs = reading_freshness_attributes(
            {
                "value": captured,
                "captured": captured,
                "observed": row.get("observed"),
                "status": row.get("status", "unknown"),
            },
            allow_last_known=True,
        )
        return {
            **attrs,
            "position_source": "Audi last-known parked location, not live driving GPS",
            "position_captured_at": captured,
            "position_age_minutes": attrs["age_minutes"],
            "position_freshness": (
                "stale"
                if attrs["vehicle_freshness"] == "stale_last_known"
                else attrs["vehicle_freshness"]
            ),
        }


class V3ParkedInSensor(V3BaseEntity, SensorEntity):
    """Last reported parked position resolved only against local HA zones."""

    entity_description = _product_description("sensor.parked_in")
    _attr_icon = "mdi:map-marker"

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_parked_in"

    def _coordinates(self):
        from .parking import parked_coordinates

        position = self.vehicle.position or {}
        return parked_coordinates(position.get("latitude"), position.get("longitude"))

    @property
    def available(self):
        return (
            getattr(self.vehicle, "inventory_present", True)
            and self._coordinates() is not None
        )

    @property
    def native_value(self):
        from homeassistant.components.zone import async_active_zone

        coordinates = self._coordinates()
        if coordinates is None or not self.available or self.hass is None:
            return None
        zone = async_active_zone(self.hass, *coordinates)
        return zone.name if zone is not None else None

    @property
    def extra_state_attributes(self):
        row = self.vehicle.readings.get("position_last_updated", {})
        return {
            **reading_freshness_attributes(row, allow_last_known=True),
            "position_source": "Audi last reported parking position / local HA zone",
        }


class V3ParkingAddressSensor(V3BaseEntity, SensorEntity):
    """Optional address of the last reported parking position, not live GPS."""

    entity_description = _product_description("sensor.parking_address")
    _attr_icon = "mdi:map-marker-outline"

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_sensor_parking_address"

    @property
    def native_value(self):
        status = getattr(self.coordinator.engine, "status", None)
        return status.parking_address(self.vehicle) if status is not None else None

    @property
    def available(self):
        return self.native_value is not None

    @property
    def extra_state_attributes(self):
        row = self.vehicle.readings.get("position_last_updated", {})
        return {
            **reading_freshness_attributes(row, allow_last_known=True),
            "position_source": "Audi last reported parking position",
            "attribution": "© OpenStreetMap contributors",
            "address_precision": "approximate",
        }


class V3ChargeTargetNumber(V3BaseEntity, NumberEntity):
    """V2 global charge-target identity; command gated by V3 route evidence."""

    entity_description = _product_description("number.target_state_of_charge")
    _attr_device_class = NumberDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 20
    _attr_native_max_value = 100
    _attr_native_step = 5
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_number_target_state_of_charge"

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        # A previously observed target remains evidence of this control,
        # not the effective setting after an unconfirmed mutation.
        reported = last_known_observation(
            _control_reading(self.coordinator, self.vehicle, "targetstateOfCharge")
        ).get("value")
        return (
            self.native_value is not None or type(reported) in (int, float)
        ) and self.coordinator.engine.control_enabled(
            self.vehicle.vin, "set_target_soc", "charging"
        )

    @property
    def native_value(self) -> float | None:
        value, _ = _reading_projection(
            self.coordinator, self.vehicle, "targetstateOfCharge", allow_last_known=True
        )
        return (
            float(value)
            if (isinstance(value, (int, float)) and not isinstance(value, bool))
            else None
        )

    @property
    def extra_state_attributes(self):
        return self._control_attributes(
            "charging",
            ("set_target_soc",),
            attribute="targetstateOfCharge",
            source=_reading_projection(
                self.coordinator,
                self.vehicle,
                "targetstateOfCharge",
                allow_last_known=True,
            )[1],
            allow_last_known=True,
        )

    async def async_set_native_value(self, value: float) -> None:
        if not self.available:
            raise HomeAssistantError(
                "V3 charging target write not yet verified for this vehicle"
            )
        await self.coordinator.engine.send_setting(
            self.vehicle.vin, "set_target_soc", int(value)
        )
        self.async_write_ha_state()


class V3LocationChargeTargetNumber(V3ChargeTargetNumber):
    """V2 active or named charging profile target, using immutable profile ID."""

    def __init__(self, coordinator, vehicle, profile_id=None):
        super().__init__(coordinator, vehicle)
        self.profile_id = profile_id
        key = (
            "active_charging_profile_target_soc"
            if profile_id is None
            else f"charge_profile_{profile_id}_target_soc"
        )
        self._attr_unique_id = f"{vehicle.vin.lower()}_number_{key}"
        self.entity_description = _product_description(
            "number.active_charging_profile_target_soc"
            if profile_id is None
            else "number.charge_profile_{profile_id}_target_soc",
            profile_id=profile_id,
        )

    @property
    def native_value(self):
        profile_id = (
            self.vehicle.active_charging_profile_id
            if self.profile_id is None
            else self.profile_id
        )
        profile = unique_charging_profile(self.vehicle.charging_profiles, profile_id)
        value = profile.get("targetSOC_pct") if profile else None
        return float(value) if type(value) in (int, float) else None

    @property
    def available(self):
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        return (
            self.native_value is not None
            and self.coordinator.engine.control_enabled(
                self.vehicle.vin, "set_location_charge_target", "charging"
            )
        )

    @property
    def extra_state_attributes(self):
        # The profile target belongs to the profile snapshot, not global SoC.
        row = self.vehicle.readings.get("charging_profile_context_detail", {})
        return self._control_attributes(
            "charging",
            ("set_location_charge_target",),
            reading={
                "value": self.native_value,
                "captured": self.vehicle.charging_profiles_captured,
                "observed": row.get("observed"),
                "status": row.get("status", "unknown"),
            },
            source="vehicle" if self.native_value is not None else "unknown",
            allow_last_known=True,
            correlate=False,
        )

    async def async_set_native_value(self, value):
        if not self.available or not float(value).is_integer():
            raise HomeAssistantError("Audi charge profile not available")
        await self.coordinator.engine.send_control(
            self.vehicle.vin,
            "set_location_charge_target",
            "charging",
            params={"value": int(value), "profile_id": self.profile_id},
        )


class V3PreheaterSwitch(V3BaseEntity, SwitchEntity):
    """Historical preheater control, never infer state from cabin climate."""

    entity_description = _product_description("switch.preheater_active")
    _attr_icon = "mdi:radiator"

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_switch_preheater_active"

    @property
    def is_on(self):
        value, _ = _reading_projection(
            self.coordinator, self.vehicle, "preheater_active"
        )
        return value if type(value) is bool else None

    @property
    def available(self):
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        engine = self.coordinator.engine
        return self.coordinator.last_update_success and any(
            engine.control_enabled(self.vehicle.vin, aspect, "climate")
            for aspect in ("preheater_start", "preheater_stop")
        )

    @property
    def extra_state_attributes(self):
        return self._control_attributes(
            "climate",
            ("preheater_start", "preheater_stop"),
            attribute="preheater_active",
            source=_reading_projection(
                self.coordinator, self.vehicle, "preheater_active"
            )[1],
        )

    async def _send(self, aspect):
        try:
            await self.coordinator.engine.send_control(
                self.vehicle.vin, aspect, "climate"
            )
        except (RuntimeError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._send("preheater_start")

    async def async_turn_off(self, **kwargs):
        await self._send("preheater_stop")


class V3ClimateSettingSwitch(V3BaseEntity, SwitchEntity):
    def __init__(self, coordinator, vehicle, descriptor):
        super().__init__(coordinator, vehicle)
        key, self.reading, self.field = descriptor
        self._attr_unique_id = f"{vehicle.vin.lower()}_switch_{key}"
        self.entity_description = _product_description("switch." + key)

    @property
    def is_on(self):
        value, _ = _reading_projection(
            self.coordinator, self.vehicle, self.reading, allow_last_known=True
        )
        return value if type(value) is bool else None

    @property
    def available(self):
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        reported = last_known_observation(
            _control_reading(self.coordinator, self.vehicle, self.reading)
        ).get("value")
        return (self.is_on is not None or type(reported) is bool) and self._writable

    @property
    def _writable(self):
        # A native switch promises both directions. A route-level proof is
        # not proof of either individual setting value.
        return all(
            self.coordinator.engine.control_enabled(
                self.vehicle.vin, "set_settings", "climate", params={self.field: value}
            )
            for value in (False, True)
        )

    @property
    def extra_state_attributes(self):
        result = self._control_attributes(
            "climate",
            ("set_settings",),
            attribute=self.reading,
            source=_reading_projection(
                self.coordinator, self.vehicle, self.reading, allow_last_known=True
            )[1],
            allow_last_known=True,
        )
        writable = self._writable
        result["control_actions"]["set_settings"] = writable
        dispatch = result.get("control_dispatch", {}).get("set_settings")
        if dispatch is not None and not writable:
            dispatch["ready"] = False
            dispatch["reason"] = (
                dispatch["reason"] or "climate_setting_requires_discovery"
            )
        return result

    async def _write(self, value):
        if not self.available:
            raise HomeAssistantError("Audi climate setting unavailable")
        await self.coordinator.engine.send_control(
            self.vehicle.vin,
            "set_settings",
            "climate",
            params={self.field: value},
        )
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._write(True)

    async def async_turn_off(self, **kwargs):
        await self._write(False)


class V3ChargeModeSelect(V3BaseEntity, SelectEntity):
    """V2 select identity, independent preferred-mode source and command gate."""

    entity_description = _product_description("select.charge_mode")
    _attr_icon = "mdi:battery-clock"

    def __init__(self, coordinator: V3CleanCoordinator, vehicle: V3Vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_select_charge_mode"

    @property
    def available(self) -> bool:
        if not getattr(self.vehicle, "inventory_present", True):
            return False
        return bool(self.options) and self.coordinator.engine.control_enabled(
            self.vehicle.vin, "set_charge_mode", "charging"
        )

    @property
    def options(self) -> list[str]:
        profile = getattr(self.coordinator.engine, "profiles", {}).get(
            self.vehicle.vin.lower()
        )
        return supported_charge_modes(self.vehicle, profile)

    @property
    def current_option(self) -> str | None:
        value, _ = _reading_projection(
            self.coordinator, self.vehicle, "preferredChargeMode", allow_last_known=True
        )
        # HA select state must be one of its executable options. Retain the
        # independently observed mode in last_reported_state, not in options.
        return value if isinstance(value, str) and value in self.options else None

    @property
    def extra_state_attributes(self):
        return self._control_attributes(
            "charging",
            ("set_charge_mode",),
            attribute="preferredChargeMode",
            source=(
                _reading_projection(
                    self.coordinator, self.vehicle, "preferredChargeMode"
                )[1]
                if self.current_option is not None
                else "unknown"
            ),
            allow_last_known=True,
        )

    async def async_select_option(self, option: str) -> None:
        if not self.available or option not in self.options:
            raise HomeAssistantError(
                "V3 preferred charge mode is not verified for this vehicle"
            )
        await self.coordinator.engine.send_setting(
            self.vehicle.vin, "set_charge_mode", option
        )
        self.async_write_ha_state()


class V3LocationChargingCurrentSelect(V3BaseEntity, SelectEntity):
    """Observed active-profile AC current, separately verified for writes."""

    entity_description = _product_description("select.location_charging_current")
    _attr_icon = "mdi:current-ac"
    _attr_options = list(PROFILE_CURRENT_OPTIONS)

    def __init__(self, coordinator, vehicle):
        super().__init__(coordinator, vehicle)
        self._attr_unique_id = f"{vehicle.vin.lower()}_select_location_charging_current"

    @property
    def current_option(self):
        return active_profile_current(self.vehicle)

    @property
    def available(self):
        return (
            getattr(self.vehicle, "inventory_present", True)
            and self.current_option is not None
            and self.coordinator.engine.control_enabled(
                self.vehicle.vin, "set_location_charge_current", "charging"
            )
        )

    @property
    def extra_state_attributes(self):
        row = self.vehicle.readings.get("charging_profile_context_detail", {})
        return self._control_attributes(
            "charging",
            ("set_location_charge_current",),
            attribute="locationChargingCurrent",
            reading={**row, "value": self.current_option},
            source=(
                "vehicle"
                if self.current_option is not None
                and timestamp_is_fresh(row.get("captured"), datetime.now(UTC))
                else "last_known_vehicle"
                if self.current_option is not None
                else "unknown"
            ),
            allow_last_known=True,
        )

    async def async_select_option(self, option):
        if not self.available or option not in self.options:
            raise HomeAssistantError("Audi location AC current not verified")
        await self.coordinator.engine.send_control(
            self.vehicle.vin,
            "set_location_charge_current",
            "charging",
            params={
                "value": option,
                "profile_id": self.vehicle.active_charging_profile_id,
            },
        )
