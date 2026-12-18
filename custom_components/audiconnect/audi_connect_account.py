from __future__ import annotations

import asyncio
import logging
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime, timedelta, UTC
from typing import Any

from aiohttp import ClientResponseError, ClientSession

from .audi_api import AudiAPI
from .audi_services import AudiAuthError, AudiService
from .util import get_attr, log_exception, parse_datetime, parse_float, parse_int
import builtins

POSITION_404_MAX_BACKOFF_SECONDS = 3600

_LOGGER = logging.getLogger(__name__)

MAX_RESPONSE_ATTEMPTS = 10
REQUEST_STATUS_SLEEP = 5

# Ceiling for the exponential backoff between login attempts, so a larger retry
# count can never stretch a single login into an unbounded wait.
MAX_LOGIN_RETRY_DELAY = 60

ACTION_LOCK = "lock"
ACTION_CLIMATISATION = "climatisation"
ACTION_CHARGER = "charger"
ACTION_WINDOW_HEATING = "window_heating"
ACTION_PRE_HEATER = "pre_heater"
ACTION_ENGINE = "engine"

_INACTIVE_PREHEATER_STATES = frozenset({"off", "invalid", "unsupported", "error", ""})


class AudiConnectObserver(ABC):
    @abstractmethod
    async def handle_notification(self, vin: str, action: str) -> None:
        pass


class AudiConnectAccount:
    """Representation of an Audi Connect Account."""

    def __init__(
        self,
        session: ClientSession,
        country: str,
        spin: str | None,
        api_level: int,
        excluded_vins: list[str] | None = None,
        refresh_token: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self._api = AudiAPI(session)
        self._audi_service = AudiService(self._api, country, spin, api_level)

        # Either a device-code refresh token (Europe) or username/password
        # (regions where Audi has not enforced Play Integrity attestation).
        self._refresh_token = refresh_token
        self._username = username
        self._password = password
        self._loggedin = False
        self._support_vehicle_refresh = True
        self._logintime: float = 0
        self._session_lock = asyncio.Lock()
        self._rejected_session_generation: float | None = None
        self._last_auth_recovery_attempt: float | None = None

        self._connect_retries = 3
        self._connect_delay = 10

        self._update_listeners: list[Any] = []
        self._on_refresh_token_update: Callable[[str], None] | None = None

        self._vehicles: list[AudiConnectVehicle] = []
        self._audi_vehicles: list[Any] = []
        self._excluded_vins = [v.lower() for v in (excluded_vins or [])]

        self._observers: list[AudiConnectObserver] = []

        # Per-vehicle, in-memory diagnostic probe results; no raw response data.
        self._readonly_probe_reports: dict[str, dict[str, Any]] = {}
        self._readonly_probe_attempted: dict[str, float] = {}
        self._readonly_probe_lock = asyncio.Lock()

    async def probe_read_only_api(
        self, vin: str, *, extended: bool = False
    ) -> dict[str, Any]:
        """Explicit, rate-limited diagnostic GET probes; never a vehicle action."""
        vin_key = vin.lower()
        if not self._loggedin:
            raise RuntimeError("Audi connection is not authenticated")
        if not any(vehicle.vin.lower() == vin_key for vehicle in self._vehicles):
            raise ValueError("Vehicle is not present in this Audi account")

        async with self._readonly_probe_lock:
            now = time.monotonic()
            last_attempt = self._readonly_probe_attempted.get(vin_key)
            if last_attempt is not None and now - last_attempt < 900:
                report = self._readonly_probe_reports.get(vin_key)
                expected_mode = "extended" if extended else "core"
                if report is not None and report.get("mode") == expected_mode:
                    return report
                raise RuntimeError(
                    "API diagnostic probe cooldown is active; retry later"
                )
            # Record before dispatch so repeated failed scans cannot hammer Audi.
            self._readonly_probe_attempted[vin_key] = now
            report = await self._audi_service.probe_known_read_only_paths(
                vin, extended=extended
            )
            self._readonly_probe_reports[vin_key] = report
            return report

    def get_read_only_probe_report(self, vin: str) -> dict[str, Any] | None:
        """Return only the sanitized previous report, never start new traffic."""
        return self._readonly_probe_reports.get(vin.lower())

    @property
    def refresh_token(self) -> str | None:
        """Return the current IDK refresh token."""
        return self._refresh_token

    def account_identifier(self) -> str | None:
        """Return a stable identifier for the signed-in account."""
        return self._audi_service.get_id_token_subject()

    def set_refresh_token_listener(self, callback: Callable[[str], None]) -> None:
        """Register a callback invoked with the new refresh token when it rotates."""
        self._on_refresh_token_update = callback

    def _sync_refresh_token(self) -> None:
        new_token = self._audi_service.current_refresh_token()
        if new_token and new_token != self._refresh_token:
            self._refresh_token = new_token
            if self._on_refresh_token_update is not None:
                self._on_refresh_token_update(new_token)

    async def get_auth0_authorization_url(self, code_challenge: str, state: str) -> str:
        """Return the interactive myAudi authorization URL."""
        return await self._audi_service.get_auth0_authorization_url(
            code_challenge, state
        )

    async def login_with_auth0_code(self, code: str, code_verifier: str) -> None:
        """Complete an interactive Auth0 login."""
        self._refresh_token = await self._audi_service.login_with_auth0_code(
            code, code_verifier
        )
        self._loggedin = True
        self._logintime = time.time()

    async def request_device_code(self) -> dict[str, Any]:
        """Start the device authorization grant (used by config/reauth flow)."""
        return await self._audi_service.request_device_code()

    async def poll_device_token(self, device_code: str) -> str:
        """Poll once for device-code approval; capture the session on success."""
        status = await self._audi_service.poll_device_token(device_code)
        if status == "ok":
            self._loggedin = True
            self._logintime = time.time()
            self._sync_refresh_token()
        return status

    @property
    def vehicles(self) -> list[AudiConnectVehicle]:
        """Return the list of discovered vehicles."""
        return self._vehicles

    def add_observer(self, observer: AudiConnectObserver) -> None:
        self._observers.append(observer)

    async def notify(self, vin: str, action: str) -> None:
        for observer in self._observers:
            await observer.handle_notification(vin, action)

    @property
    def uses_password_login(self) -> bool:
        """True when this account authenticates with username/password."""
        return not self._refresh_token and bool(self._username and self._password)

    async def login(self):
        """Serialize login requests from legacy callers."""
        async with self._session_lock:
            if not self._loggedin:
                await self._login()

    async def _login(self):
        if not self._refresh_token and not self.uses_password_login:
            raise AudiAuthError("No stored authorization; reauthentication is required")
        for i in range(self._connect_retries):
            self._loggedin = await self.try_login(i == self._connect_retries - 1)
            if self._loggedin is True:
                self._logintime = time.time()
                break

            if i < self._connect_retries - 1:
                # Back off between attempts. When the Audi service is having a
                # bad day, hammering it at a fixed interval neither helps us nor
                # them. The last attempt logs the real error, so the ones in
                # between stay at debug and don't fill the log on every poll.
                delay = min(self._connect_delay * 2**i, MAX_LOGIN_RETRY_DELAY)
                _LOGGER.debug(
                    "LOGIN: Login to Audi service failed, retrying in %s seconds",
                    delay,
                )
                await asyncio.sleep(delay)

    async def try_login(self, logError):
        try:
            if self._refresh_token:
                _LOGGER.debug("LOGIN: Refreshing Audi session from stored token...")
                new_refresh_token = await self._audi_service.login_with_refresh_token(
                    self._refresh_token
                )
                if new_refresh_token and new_refresh_token != self._refresh_token:
                    self._refresh_token = new_refresh_token
                    if self._on_refresh_token_update is not None:
                        self._on_refresh_token_update(new_refresh_token)
            else:
                _LOGGER.debug("LOGIN: Signing in to the Audi service with credentials")
                await self._audi_service.login(self._username, self._password)
            _LOGGER.debug("LOGIN: Audi session established")
            return True
        except AudiAuthError:
            # Credentials/token rejected: propagate so Home Assistant starts reauth
            # instead of retrying something that can never work.
            raise
        except Exception as exception:  # noqa: BLE001
            # A rejected token or credentials raised AudiAuthError above, so this
            # is a failure that a new sign-in won't fix (an outage, or a change on
            # Audi's side). Don't point the user at reconfiguring: removing the
            # entry can leave them unable to add it back until the cause is fixed.
            if logError:
                _LOGGER.error(
                    "LOGIN: Failed to establish an Audi session: %s. "
                    "Will keep retrying. If this persists, check the Audi Connect "
                    "issue tracker before removing the integration; re-adding it "
                    "may not be possible while the cause is on Audi's side.",
                    str(exception),
                )
            return False

    @property
    def authentication_service(self) -> AudiService:
        """Expose the shared credential service, not vehicle polling."""
        return self._audi_service

    @property
    def session_generation(self) -> float:
        """Local marker of the latest login or token renewal."""
        return self._logintime

    def note_native_auth_rejection(self, generation: float) -> None:
        """Request one bounded renewal of a rejected primary Auth0 session."""
        if (
            self._loggedin
            and self._audi_service.uses_auth0
            and generation == self._logintime
        ):
            self._rejected_session_generation = generation

    async def ensure_session(self) -> bool:
        """Own login and token renewal for both runtime polling paths."""
        async with self._session_lock:
            if not self._loggedin:
                await self._login()
            if not self._loggedin:
                return False
            elapsed_sec = time.time() - self._logintime
            now = time.monotonic()
            force = (
                self._rejected_session_generation == self._logintime
                and self._audi_service.uses_auth0
                and (
                    self._last_auth_recovery_attempt is None
                    or now - self._last_auth_recovery_attempt >= 900
                )
            )
            self._rejected_session_generation = None
            if force:
                self._last_auth_recovery_attempt = now
                refreshed = await self._audi_service.refresh_token_if_necessary(
                    elapsed_sec, force=True
                )
            else:
                refreshed = await self._audi_service.refresh_token_if_necessary(
                    elapsed_sec
                )
            if refreshed:
                self._logintime = time.time()
                self._sync_refresh_token()
            # A failed forced renewal is an unavailable session, not a new
            # credential rejection. Do not send another request in that call.
            return not force or refreshed

    async def update(self, vinlist):
        if not await self.ensure_session():
            return False

        """Update the state of all vehicles."""
        try:
            if len(self._audi_vehicles) > 0:
                for vehicle in self._audi_vehicles:
                    if vehicle.vin and vehicle.vin.lower() in self._excluded_vins:
                        continue
                    await self.add_or_update_vehicle(vehicle, vinlist)

            else:
                vehicles_response = await self._audi_service.get_vehicle_information()
                self._audi_vehicles = vehicles_response.vehicles
                self._vehicles = []
                for vehicle in self._audi_vehicles:
                    if vehicle.vin and vehicle.vin.lower() in self._excluded_vins:
                        _LOGGER.debug("Skipping excluded vehicle VIN: %s", vehicle.vin)
                        continue
                    await self.add_or_update_vehicle(vehicle, vinlist)

            for listener in self._update_listeners:
                listener()

            # TR/2021-12-01: do not set to False as refresh_token is used
            # self._loggedin = False

            return True

        except OSError:
            # Force a re-login in case of failure/exception
            self._loggedin = False
            _LOGGER.exception("Failed to update Audi Connect vehicle data")
            return False

    async def add_or_update_vehicle(self, vehicle, vinlist):
        if vehicle.vin is not None and (
            vinlist is None or vehicle.vin.lower() in vinlist
        ):
            vupd = [x for x in self._vehicles if x.vin == vehicle.vin.lower()]
            if len(vupd) > 0:
                if await vupd[0].update() is False:
                    self._loggedin = False
            else:
                try:
                    audiVehicle = AudiConnectVehicle(self._audi_service, vehicle)
                    if await audiVehicle.update() is False:
                        self._loggedin = False
                    self._vehicles.append(audiVehicle)
                except Exception:
                    pass

    async def refresh_vehicle_data(self, vin: str):
        redacted_vin = "*" * (len(vin) - 4) + vin[-4:]
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        if not self._support_vehicle_refresh:
            _LOGGER.debug(
                "Vehicle refresh support is disabled for VIN: %s. Exiting update process.",
                redacted_vin,
            )
            return "disabled"

        try:
            _LOGGER.debug(
                "Sending command to refresh vehicle data for VIN: %s",
                redacted_vin,
            )

            await self._audi_service.refresh_vehicle_data(vin)

            _LOGGER.debug(
                "Successfully refreshed vehicle data for VIN: %s",
                redacted_vin,
            )

            return True

        except builtins.TimeoutError:
            _LOGGER.debug(
                "TimeoutError encountered while refreshing vehicle data for VIN: %s.",
                redacted_vin,
            )
            return False
        except ClientResponseError as cre:
            if cre.status == 404:
                _LOGGER.debug(
                    "VEHICLE REFRESH: ClientResponseError with status %s for VIN: %s. Vehicle does not support vehicle refresh — disabling.",
                    cre.status,
                    redacted_vin,
                )
                self._support_vehicle_refresh = False
                return "disabled"
            elif cre.status in (403, 502):
                _LOGGER.debug(
                    "VEHICLE REFRESH: Received status %s while refreshing vehicle data for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
                return False
            elif cre.status != 204:
                _LOGGER.debug(
                    "VEHICLE REFRESH: ClientResponseError with status %s while refreshing vehicle data for VIN: %s. Error: %s",
                    cre.status,
                    redacted_vin,
                    cre,
                )
                return False
            else:
                _LOGGER.debug(
                    "VEHICLE REFRESH: Refresh vehicle data currently not available for VIN: %s. Received 204 status.",
                    redacted_vin,
                )
                return False

        except Exception as e:
            _LOGGER.error(
                "VEHICLE REFRESH: An unexpected error occurred while refreshing vehicle data for VIN: %s. Error: %s",
                redacted_vin,
                e,
            )
            return False

    async def set_vehicle_lock(self, vin: str, lock: bool, *, refresh: bool = True):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending %s command to vehicle %s",
                "lock" if lock else "unlock",
                vin,
            )

            await self._audi_service.set_vehicle_lock(vin, lock)

            _LOGGER.debug(
                "Audi %s request acknowledged by gateway; physical door state "
                "awaiting verification",
                "lock" if lock else "unlock",
            )

            return True

        except Exception as exception:
            action = "lock" if lock else "unlock"
            masked_vin = "*" * max(0, len(vin) - 4) + vin[-4:]
            log_exception(exception, f"Unable to {action} vehicle {masked_vin}")
            return False
        finally:
            if refresh:
                try:
                    await self.notify(vin, ACTION_LOCK)
                except Exception:
                    _LOGGER.warning("Cloud refresh after Audi access request failed")

    async def set_location_charge_target(self, vin: str, profile_id, target_soc: int):
        """Set a location charging profile's target SoC (the governing value)."""
        if not self._loggedin:
            await self.login()
        if not self._loggedin:
            return False
        try:
            _LOGGER.debug(
                "Setting location charge target to %d%% (profile %s) for %s",
                target_soc,
                profile_id,
                vin,
            )
            await self._audi_service.set_location_charge_target(
                vin, profile_id, target_soc
            )
            return True
        except Exception as exception:
            log_exception(
                exception,
                f"Unable to set location charge target for vehicle {vin}",
            )
            return False

    async def set_location_max_charging_current(
        self, vin: str, profile_id, max_charging_current: str
    ) -> bool:
        """Set a location charging profile's AC charging current
        ("max" or "reduced")."""
        if not self._loggedin:
            await self.login()
        if not self._loggedin:
            return False
        try:
            _LOGGER.debug(
                "Setting location AC charging current to %s (profile %s) for %s",
                max_charging_current,
                profile_id,
                vin,
            )
            await self._audi_service.set_location_max_charging_current(
                vin, profile_id, max_charging_current
            )
            return True
        except Exception as exception:
            log_exception(
                exception,
                f"Unable to set location AC charging current for vehicle {vin}",
            )
            return False

    async def set_charge_mode(self, vin: str, mode: str):
        """Set the preferred charge mode (manual or timer)."""
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug("Setting charge mode to %s for vehicle %s", mode, vin)
            await self._audi_service.set_preferred_charge_mode(vin, mode)
            return True
        except Exception as exception:
            log_exception(exception, f"Unable to set charge mode for vehicle {vin}")
            return False

    async def set_climatisation_setting(self, vin: str, field: str, value) -> bool:
        """Change one climatisation setting, leaving the others as they are."""
        if not self._loggedin:
            await self.login()
        if not self._loggedin:
            return False

        try:
            _LOGGER.debug("Setting %s=%s for vehicle %s", field, value, vin)
            await self._audi_service.set_climatisation_settings(
                vin.lower(), **{field: value}
            )
            return True
        except Exception as exception:
            log_exception(exception, f"Unable to set {field} for vehicle {vin}")
            return False
        finally:
            try:
                await self.notify(vin, ACTION_CLIMATISATION)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after a climatisation setting for %s: %s",
                    vin,
                    ex,
                )

    async def flash_lights(self, vin: str, duration_s: int = 10) -> bool:
        """Flash the vehicle's lights. Never sounds the horn."""
        if not self._loggedin:
            await self.login()
        if not self._loggedin:
            return False

        vehicle = next((v for v in self.vehicles if v.vin.lower() == vin.lower()), None)
        position = getattr(vehicle, "position", None) if vehicle else None
        latitude = (position or {}).get("latitude")
        longitude = (position or {}).get("longitude")
        if latitude is None or longitude is None:
            # The API requires it, so failing here is clearer than a 400 from
            # the far end.
            _LOGGER.warning(
                "Cannot flash lights for %s: the car has not reported a position",
                vin,
            )
            return False

        try:
            _LOGGER.debug("Flashing lights for vehicle %s", vin)
            await self._audi_service.flash_lights(vin, latitude, longitude, duration_s)
            return True
        except Exception as exception:
            log_exception(exception, f"Unable to flash lights for vehicle {vin}")
            return False

    async def set_target_state_of_charge(self, vin: str, target_soc: int):
        """Set the target state of charge for the vehicle battery."""
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Setting target state of charge to %d%% for vehicle %s",
                target_soc,
                vin,
            )

            await self._audi_service.set_target_state_of_charge(vin, target_soc)

            _LOGGER.debug(
                "Successfully set target state of charge to %d%% for vehicle %s",
                target_soc,
                vin,
            )

            return True

        except Exception as exception:
            log_exception(
                exception,
                f"Unable to set target state of charge for vehicle {vin}",
            )
            return False

    async def set_vehicle_climatisation(self, vin: str, activate: bool):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending command to %s climatisation for vehicle %s",
                "start" if activate else "stop",
                vin,
            )

            await self._audi_service.set_climatisation(vin, activate)

            _LOGGER.debug(
                "Successfully %s climatisation for vehicle %s",
                "started" if activate else "stopped",
                vin,
            )

            return True

        except Exception as exception:
            log_exception(
                exception,
                "Unable to {action} climatisation of vehicle {vin}".format(
                    action="start" if activate else "stop", vin=vin
                ),
            )
        finally:
            try:
                await self.notify(vin, ACTION_CLIMATISATION)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after climatisation for %s: %s", vin, ex
                )

    async def start_climate_control(
        self,
        vin: str,
        temp_f: int | None = None,
        temp_c: int | None = None,
        glass_heating: bool | None = None,
        seat_fl: bool | None = None,
        seat_fr: bool | None = None,
        seat_rl: bool | None = None,
        seat_rr: bool | None = None,
        climatisation_at_unlock: bool | None = None,
        climatisation_mode: str | None = None,
    ):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending command to start climate control for vehicle %s with settings - "
                "Temp(F): %s, Temp(C): %s, Glass Heating: %s, Seat FL: %s, "
                "Seat FR: %s, Seat RL: %s, Seat RR: %s, "
                "Climatisation at Unlock: %s, Climatisation Mode: %s",
                vin,
                temp_f,
                temp_c,
                glass_heating,
                seat_fl,
                seat_fr,
                seat_rl,
                seat_rr,
                climatisation_at_unlock,
                climatisation_mode,
            )

            confirmed = await self._audi_service.start_climate_control(
                vin,
                temp_f,
                temp_c,
                glass_heating,
                seat_fl,
                seat_fr,
                seat_rl,
                seat_rr,
                climatisation_at_unlock,
                climatisation_mode,
            )

            if confirmed is True:
                _LOGGER.debug("Successfully started climate control of vehicle %s", vin)
            elif confirmed is False:
                _LOGGER.debug(
                    "Climate start accepted for vehicle %s but not confirmed "
                    "within the vehicle-status polling window",
                    vin,
                )
            else:
                _LOGGER.debug(
                    "Climate start request sent for vehicle %s; "
                    "vehicle confirmation unavailable",
                    vin,
                )

            return True

        except Exception:
            _LOGGER.exception(
                "Unable to start climate control of vehicle %s",
                vin,
            )
            return False
        finally:
            try:
                await self.notify(vin, ACTION_CLIMATISATION)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after climate control for %s: %s", vin, ex
                )

    async def set_battery_charger(self, vin: str, activate: bool, timer: bool):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending command to %s%s charger for vehicle %s",
                "start" if activate else "stop",
                " timed" if timer else "",
                vin,
            )

            confirmed = await self._audi_service.set_battery_charger(
                vin, activate, timer
            )

            if confirmed is True:
                _LOGGER.debug(
                    "Successfully %s%s charger for vehicle %s",
                    "started" if activate else "stopped",
                    " timed" if timer else "",
                    vin,
                )
            elif confirmed is False:
                _LOGGER.debug(
                    "Charging %s%s accepted for vehicle %s but not confirmed "
                    "within the vehicle-status polling window",
                    "start" if activate else "stop",
                    " timed" if timer else "",
                    vin,
                )
            else:
                _LOGGER.debug(
                    "Charging %s%s request submitted for vehicle %s; "
                    "vehicle confirmation unavailable",
                    "start" if activate else "stop",
                    " timed" if timer else "",
                    vin,
                )

            return True

        except Exception as exception:
            log_exception(
                exception,
                "Unable to {action} charger of vehicle {vin}".format(
                    action="start" if activate else "stop", vin=vin
                ),
            )
        finally:
            try:
                await self.notify(vin, ACTION_CHARGER)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after charger action for %s: %s", vin, ex
                )

    async def trigger_vehicle_wakeup(self, vin: str) -> bool:
        """User-initiated wake request, not background polling or confirmation."""
        if not self._loggedin:
            await self.login()
        if not self._loggedin:
            return False
        try:
            await self._audi_service.trigger_vehicle_wakeup(vin)
            return True
        except Exception:
            _LOGGER.warning(
                "Audi wake-up request failed (no VIN or authentication details logged)"
            )
            return False

    async def set_vehicle_window_heating(self, vin: str, activate: bool):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending command to %s window heating for vehicle %s",
                "start" if activate else "stop",
                vin,
            )

            await self._audi_service.set_window_heating(vin, activate)

            _LOGGER.debug(
                "Successfully %s window heating for vehicle %s",
                "started" if activate else "stopped",
                vin,
            )

            return True

        except Exception as exception:
            log_exception(
                exception,
                "Unable to {action} window heating of vehicle {vin}".format(
                    action="start" if activate else "stop", vin=vin
                ),
            )
        finally:
            try:
                await self.notify(vin, ACTION_WINDOW_HEATING)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after window heating for %s: %s", vin, ex
                )

    async def set_vehicle_pre_heater(self, vin: str, activate: bool, **kwargs):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug(
                "Sending command to %s pre-heater for vehicle %s",
                "start" if activate else "stop",
                vin,
            )

            # Pass **kwargs down
            await self._audi_service.set_pre_heater(vin, activate, **kwargs)

            _LOGGER.debug(
                "Successfully %s pre-heater for vehicle %s",
                "started" if activate else "stopped",
                vin,
            )

            return True

        except Exception as exception:
            log_exception(
                exception,
                "Unable to {action} pre-heater of vehicle {vin}".format(
                    action="start" if activate else "stop", vin=vin
                ),
            )
        finally:
            try:
                await self.notify(vin, ACTION_PRE_HEATER)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after pre-heater for %s: %s", vin, ex
                )

    async def start_engine(self, vin: str):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug("Sending command to start engine for vehicle %s", vin)

            await self._audi_service.start_engine(vin)

            _LOGGER.debug("Successfully started engine of vehicle %s", vin)

            return True

        except Exception as exception:
            log_exception(
                exception,
                f"Unable to start engine of vehicle {vin}",
            )
        finally:
            try:
                await self.notify(vin, ACTION_ENGINE)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after engine start for %s: %s", vin, ex
                )

    async def stop_engine(self, vin: str):
        if not self._loggedin:
            await self.login()

        if not self._loggedin:
            return False

        try:
            _LOGGER.debug("Sending command to stop engine for vehicle %s", vin)

            await self._audi_service.stop_engine(vin)

            _LOGGER.debug("Successfully stopped engine of vehicle %s", vin)

            return True

        except Exception as exception:
            log_exception(
                exception,
                f"Unable to stop engine of vehicle {vin}",
            )
        finally:
            try:
                await self.notify(vin, ACTION_ENGINE)
            except Exception as ex:
                _LOGGER.warning(
                    "Cloud refresh failed after engine stop for %s: %s", vin, ex
                )


class AudiConnectVehicle:
    def __init__(self, audi_service: AudiService, vehicle) -> None:
        self._audi_service = audi_service
        self._vehicle = vehicle
        self._vin = vehicle.vin.lower()
        self._vehicle.state = {}
        self._vehicle.fields = {}
        self._logged_errors = set()
        self._no_error = False

        self.support_status_report = True
        self.support_position = True
        self._position_404_count = 0
        self._position_retry_after = 0.0

        # Auth0 uses selectivestatus; the legacy fs-car polls reject its token.
        uses_auth0 = getattr(self._audi_service, "uses_auth0", False)
        self.support_climater = not uses_auth0
        self.support_preheater = not uses_auth0
        self.support_charger = not uses_auth0
        self.support_trip_data = not uses_auth0

        self.charging_complete_time_frozen = None

    @property
    def vin(self):
        return self._vin

    @property
    def _redacted_vin(self) -> str:
        """The last four characters only. A VIN identifies a specific car and
        its owner, and these messages end up in logs people paste into issues;
        the reporter of #862 had to redact it by hand."""
        vin = self._vehicle.vin
        return "*" * (len(vin) - 4) + vin[-4:]

    @property
    def csid(self):
        return self._vehicle.csid

    @property
    def title(self):
        return self._vehicle.title

    @property
    def model(self):
        return self._vehicle.model

    @property
    def model_source(self):
        return getattr(self._vehicle, "model_source", "unavailable")

    @property
    def model_year(self):
        return self._vehicle.model_year

    @property
    def model_family(self):
        return self._vehicle.model_family

    async def call_update(self, func, ntries: int):
        try:
            await func()
        except builtins.TimeoutError:
            if ntries > 1:
                await asyncio.sleep(2)
                await self.call_update(func, ntries - 1)
            else:
                raise

    async def update(self):
        info = ""
        try:
            self._no_error = True
            info = "statusreport"
            await self.call_update(self.update_vehicle_statusreport, 3)
            info = "shortterm"
            await self.call_update(self.update_vehicle_shortterm, 3)
            info = "longterm"
            await self.call_update(self.update_vehicle_longterm, 3)
            info = "position"
            await self.call_update(self.update_vehicle_position, 3)
            info = "climater"
            await self.call_update(self.update_vehicle_climater, 3)
            # info = "charger"
            # await self.call_update(self.update_vehicle_charger, 3)
            info = "preheater"
            await self.call_update(self.update_vehicle_preheater, 3)
            # Return True on success, False on error
            return self._no_error
        except Exception as exception:
            log_exception(
                exception,
                f"Unable to update vehicle data {info} of {self._redacted_vin}",
            )

    def log_exception_once(self, exception, message):
        self._no_error = False
        err = message + ": " + str(exception).rstrip("\n")
        if err not in self._logged_errors:
            self._logged_errors.add(err)
            _LOGGER.error(err, exc_info=True)

    async def update_vehicle_statusreport(self):
        if not self.support_status_report:
            return

        try:
            status = await self._audi_service.get_stored_vehicle_data(self._vehicle.vin)
            # #793: on a CARIAD outage this comes back 200, but every job is an
            # error object instead of a value, so it parses to nothing. Assigning
            # that would wipe every field and the entities quietly disappear, while
            # the update still reports success. Same handling as the 403/502 case
            # below: keep the last known values, mark the update failed so it
            # surfaces, and skip the overwrite.
            if status.all_jobs_errored:
                self._no_error = False
                _LOGGER.warning(
                    "Vehicle status report for %s came back with only errors "
                    "(transient CARIAD outage); keeping the last known values.",
                    self._vehicle.vin,
                )
                return
            if not status.data_fields and not status.states:
                # HTTP 200/207 may still carry no usable vehicle measurement.
                # Never discard cached fields or claim a fully refreshed car.
                self._no_error = False
                _LOGGER.debug(
                    "Vehicle status response contained no usable data; "
                    "keeping previous state and fields."
                )
                return
            new_fields = {field.name: field.value for field in status.data_fields}
            if status.error_count or getattr(status, "partial_response", False):
                # Some CARIAD jobs may fail while other ones succeed with HTTP 200.
                # Preserve unaffected fields rather than removing sensors after
                # every partial response. A cached value is NOT freshly measured.
                self._vehicle.fields.update(new_fields)
            else:
                self._vehicle.fields = new_fields

            # The newest source measurement can remain old while an HTTP request
            # succeeds. A partial/untimestamped response must never reset the
            # vehicle to the 1970 sentinel or claim a fresh car reading.
            prior = self._vehicle.state.get("last_update_time")
            last_observed = (
                prior
                if isinstance(prior, datetime) and prior.tzinfo and prior.year >= 2020
                else datetime(1970, 1, 1, tzinfo=UTC)
            )
            for field in status.data_fields:
                if not field.measure_time:
                    continue
                new_time = parse_datetime(field.measure_time)
                if new_time and new_time.tzinfo and new_time.year >= 2020:
                    last_observed = max(last_observed, new_time)
            for state in status.states:
                timestamp = state.get("measure_time")
                if not timestamp:
                    continue
                new_time = parse_datetime(timestamp)
                if new_time and new_time.tzinfo and new_time.year >= 2020:
                    last_observed = max(last_observed, new_time)
            self._vehicle.state["last_update_time"] = last_observed

            # Keep previous per-feature readings when CARIAD reports only a
            # partial response; the global latest timestamp is not their age.
            for state in status.states:
                self._vehicle.state[state["name"]] = state["value"]

        except builtins.TimeoutError:
            raise
        except ClientResponseError as resp_exception:
            if resp_exception.status == 404:
                self.support_status_report = False
            elif resp_exception.status in (403, 502):
                # Transient CARIAD gateway error; the cached state is kept and the
                # next poll normally recovers. Logged at debug like the other
                # endpoints, not as an error, to avoid noise.
                _LOGGER.debug(
                    "Received status 502 while obtaining the vehicle status report "
                    "of %s. This is typically transient and may resolve on its own.",
                    self._vehicle.vin,
                )
            else:
                self.log_exception_once(
                    resp_exception,
                    f"Unable to obtain the vehicle status report of {self._redacted_vin}",
                )
        except Exception as exception:
            self.log_exception_once(
                exception,
                f"Unable to obtain the vehicle status report of {self._redacted_vin}",
            )

    async def update_vehicle_position(self):
        # Redact all but the last 4 characters of the VIN
        redacted_vin = self._redacted_vin
        _LOGGER.debug(
            "POSITION: Starting update_vehicle_position for VIN: %s", redacted_vin
        )

        if not self.support_position:
            _LOGGER.debug(
                "POSITION: Vehicle position support is disabled for VIN: %s. Exiting update process.",
                redacted_vin,
            )
            return
        if time.monotonic() < self._position_retry_after:
            _LOGGER.debug(
                "POSITION: Waiting for bounded retry after HTTP 404 for VIN: %s.",
                redacted_vin,
            )
            return

        try:
            _LOGGER.debug(
                "POSITION: Attempting to retrieve stored vehicle position for VIN: %s",
                redacted_vin,
            )
            resp = await self._audi_service.get_stored_position(self._vehicle.vin)
            # To enable detailed logging of raw vehicle position data for debugging purposes:
            # 1. Remove the '#' from the start of the _LOGGER.debug line below.
            # 2. Save the file.
            # 3. Restart Home Assistant to apply the changes.
            # Note: This will log sensitive data. To stop logging this data:
            # 1. Add the '#' back at the start of the _LOGGER.debug line.
            # 2. Save the file and restart Home Assistant again.
            # _LOGGER.debug("POSITION - UNREDACTED SENSITIVE DATA: Raw vehicle position data: %s", resp)
            if resp is not None:
                redacted_lat = re.sub(r"\d", "#", str(resp["data"]["lat"]))
                redacted_lon = re.sub(r"\d", "#", str(resp["data"]["lon"]))

                # Check if 'carCapturedTimestamp' is available in the data
                if "carCapturedTimestamp" in resp["data"]:
                    timestamp = parse_datetime(resp["data"]["carCapturedTimestamp"])
                    parktime = parse_datetime(resp["data"]["carCapturedTimestamp"])
                else:
                    # Log and use None timestamp and parktime
                    timestamp = None
                    parktime = None
                    _LOGGER.debug(
                        "POSITION: Timestamp not available for vehicle position data of VIN: %s.",
                        redacted_vin,
                    )
                _LOGGER.debug(
                    "POSITION: Vehicle position data received for VIN: %s, lat: %s, lon: %s, timestamp: %s, parktime: %s",
                    redacted_vin,
                    redacted_lat,
                    redacted_lon,
                    timestamp,
                    parktime,
                )

                self._vehicle.state["position"] = {
                    "latitude": resp["data"]["lat"],
                    "longitude": resp["data"]["lon"],
                    "timestamp": timestamp,
                    "parktime": parktime,
                }

                self._vehicle.state["is_moving"] = False
                self._position_404_count = 0
                self._position_retry_after = 0.0

                _LOGGER.debug(
                    "POSITION: Vehicle position updated successfully for VIN: %s",
                    redacted_vin,
                )
            else:
                _LOGGER.warning(
                    "POSITION: No vehicle position data received for VIN: %s. Response was None.",
                    redacted_vin,
                )

        except builtins.TimeoutError:
            _LOGGER.warning(
                "POSITION: TimeoutError encountered while updating vehicle position for VIN: %s.",
                redacted_vin,
            )
            raise
        except ClientResponseError as cre:
            if cre.status == 404:
                self._position_404_count = min(self._position_404_count + 1, 7)
                backoff = min(
                    60 * 2 ** (self._position_404_count - 1),
                    POSITION_404_MAX_BACKOFF_SECONDS,
                )
                self._position_retry_after = time.monotonic() + backoff
                _LOGGER.debug(
                    "POSITION: HTTP 404 for VIN: %s; keeping position capability "
                    "and retrying on a later scheduled poll (cooldown %ss).",
                    redacted_vin,
                    backoff,
                )
            elif cre.status in (403, 502):
                _LOGGER.debug(
                    "POSITION: Received status %s while updating vehicle position for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
            elif cre.status != 204:
                _LOGGER.warning(
                    "POSITION: ClientResponseError with status %s for VIN: %s. Error: %s",
                    cre.status,
                    redacted_vin,
                    cre,
                )
            else:
                _LOGGER.debug(
                    "POSITION: Vehicle position currently not available for VIN: %s (Is moving?!). Received 204 status.",
                    redacted_vin,
                )
                # We receive a 204 when the vehicle is moving; the endpoint
                # remains supported even though no location is available.
                self._vehicle.state["is_moving"] = True
                self._position_404_count = 0
                self._position_retry_after = 0.0

        except Exception as e:
            _LOGGER.error(
                "POSITION: An unexpected error occurred while updating vehicle position for VIN: %s. Error: %s",
                redacted_vin,
                e,
            )

    async def update_vehicle_climater(self):
        redacted_vin = self._redacted_vin
        if not self.support_climater:
            return

        try:
            result = await self._audi_service.get_climater(self._vehicle.vin)
            if result:
                self._vehicle.state["climatisationState"] = get_attr(
                    result,
                    "climater.status.climatisationStatusData.climatisationState.content",
                )
                tmp = get_attr(
                    result,
                    "climater.status.temperatureStatusData.outdoorTemperature.content",
                )
                if tmp is not None:
                    self._vehicle.state["outdoorTemperature"] = round(
                        float(tmp) / 10 - 273, 1
                    )
                else:
                    self._vehicle.state["outdoorTemperature"] = None

                remainingClimatisationTime = get_attr(
                    result,
                    "climater.status.climatisationStatusData.remainingClimatisationTime.content",
                )
                self._vehicle.state["remainingClimatisationTime"] = (
                    remainingClimatisationTime
                )
                _LOGGER.debug(
                    "CLIMATER: remainingClimatisationTime: %s",
                    remainingClimatisationTime,
                )

                vehicleParkingClock = get_attr(
                    result,
                    "climater.status.vehicleParkingClockStatusData.vehicleParkingClock.content",
                )
                self._vehicle.state["vehicleParkingClock"] = parse_datetime(
                    vehicleParkingClock
                )
                _LOGGER.debug("CLIMATER: vehicleParkingClock: %s", vehicleParkingClock)

                isMirrorHeatingActive = get_attr(
                    result,
                    "climater.status.climatisationStatusData.climatisationElementStates.isMirrorHeatingActive.content",
                )
                self._vehicle.state["isMirrorHeatingActive"] = isMirrorHeatingActive
                _LOGGER.debug(
                    "CLIMATER: isMirrorHeatingActive: %s", isMirrorHeatingActive
                )

            else:
                _LOGGER.debug(
                    "No climater data received for VIN: %s. Response was None.",
                    redacted_vin,
                )

        except builtins.TimeoutError:
            _LOGGER.debug(
                "TimeoutError encountered while updating climater for VIN: %s.",
                redacted_vin,
            )
            raise
        except ClientResponseError as cre:
            if cre.status == 404:
                _LOGGER.debug(
                    "CLIMATER: ClientResponseError with status %s for VIN: %s. Vehicle does not support climater — disabling.",
                    cre.status,
                    redacted_vin,
                )
                self.support_climater = False
            elif cre.status in (403, 502):
                _LOGGER.debug(
                    "CLIMATER: Received status %s while updating climater for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
            elif cre.status != 204:
                _LOGGER.debug(
                    "ClientResponseError with status %s while updating climater for VIN: %s. Error: %s",
                    cre.status,
                    redacted_vin,
                    cre,
                )
            else:
                _LOGGER.debug(
                    "Climater currently not available for VIN: %s. Received 204 status.",
                    redacted_vin,
                )

        except Exception as e:
            _LOGGER.error(
                "An unexpected error occurred while updating climater for VIN: %s. Error: %s",
                redacted_vin,
                e,
            )

    async def update_vehicle_preheater(self):
        redacted_vin = self._redacted_vin
        if not self.support_preheater:
            return

        try:
            result = await self._audi_service.get_preheater(self._vehicle.vin)
            if result:
                self._vehicle.state["preheaterState"] = get_attr(
                    result,
                    "statusResponse",
                )

        except builtins.TimeoutError:
            raise
        except ClientResponseError as cre:
            if cre.status == 404:
                _LOGGER.debug(
                    "PREHEATER: ClientResponseError with status %s for VIN: %s. Preheater not available — disabling.",
                    cre.status,
                    redacted_vin,
                )
                self.support_preheater = False
            elif cre.status in (401, 403, 502):
                # Gateway or account-side refusal that may not be permanent (a
                # temporary API ban answers 401 too), so keep the feature enabled
                # and let the next poll recover. Left as an error, a 401 logged a
                # traceback on every restart with nothing to switch off (#862).
                _LOGGER.debug(
                    "PREHEATER: Received status %s while updating preheater for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
            else:
                self.log_exception_once(
                    cre,
                    f"Unable to obtain the vehicle preheater state for {self._redacted_vin}",
                )
        except Exception as exception:
            self.log_exception_once(
                exception,
                f"Unable to obtain the vehicle preheater state for {self._redacted_vin}",
            )

    async def update_vehicle_charger(self):
        redacted_vin = self._redacted_vin
        if not self.support_charger:
            return

        try:
            result = await self._audi_service.get_charger(self._vehicle.vin)
            if result:
                self._vehicle.state["maxChargeCurrent"] = get_attr(
                    result, "charger.settings.maxChargeCurrent.content"
                )

                self._vehicle.state["chargingState"] = get_attr(
                    result, "charger.status.chargingStatusData.chargingState.content"
                )
                self._vehicle.state["actualChargeRate"] = get_attr(
                    result, "charger.status.chargingStatusData.actualChargeRate.content"
                )
                if self._vehicle.state["actualChargeRate"] is not None:
                    self._vehicle.state["actualChargeRate"] = float(
                        self._vehicle.state["actualChargeRate"]
                    )
                self._vehicle.state["actualChargeRateUnit"] = get_attr(
                    result, "charger.status.chargingStatusData.chargeRateUnit.content"
                )
                self._vehicle.state["chargingPower"] = get_attr(
                    result, "charger.status.chargingStatusData.chargingPower.content"
                )
                self._vehicle.state["chargingMode"] = get_attr(
                    result, "charger.status.chargingStatusData.chargingMode.content"
                )

                self._vehicle.state["energyFlow"] = get_attr(
                    result, "charger.status.chargingStatusData.energyFlow.content"
                )

                self._vehicle.state["engineTypeFirstEngine"] = get_attr(
                    result,
                    "charger.status.cruisingRangeStatusData.engineTypeFirstEngine.content",
                )
                self._vehicle.state["engineTypeSecondEngine"] = get_attr(
                    result,
                    "charger.status.cruisingRangeStatusData.engineTypeSecondEngine.content",
                )
                self._vehicle.state["hybridRange"] = get_attr(
                    result, "charger.status.cruisingRangeStatusData.hybridRange.content"
                )
                self._vehicle.state["primaryEngineRange"] = get_attr(
                    result,
                    "charger.status.cruisingRangeStatusData.primaryEngineRange.content",
                )
                self._vehicle.state["secondaryEngineRange"] = get_attr(
                    result,
                    "charger.status.cruisingRangeStatusData.secondaryEngineRange.content",
                )

                self._vehicle.state["stateOfCharge"] = get_attr(
                    result, "charger.status.batteryStatusData.stateOfCharge.content"
                )
                self._vehicle.state["remainingChargingTime"] = get_attr(
                    result,
                    "charger.status.batteryStatusData.remainingChargingTime.content",
                )
                self._vehicle.state["plugState"] = get_attr(
                    result, "charger.status.plugStatusData.plugState.content"
                )
                self._vehicle.state["plugLockState"] = get_attr(
                    result, "charger.status.plugStatusData.plugLockState.content"
                )
                self._vehicle.state["externalPower"] = get_attr(
                    result, "charger.status.plugStatusData.externalPower.content"
                )
                self._vehicle.state["plugledColor"] = get_attr(
                    result, "charger.status.plugStatusData.plugledColor.content"
                )

        except builtins.TimeoutError:
            raise
        except ClientResponseError as cre:
            if cre.status == 404:
                _LOGGER.debug(
                    "CHARGER: ClientResponseError with status %s for VIN: %s. Vehicle does not support charger — disabling.",
                    cre.status,
                    redacted_vin,
                )
                self.support_charger = False
            elif cre.status in (403, 502):
                _LOGGER.debug(
                    "CHARGER: Received status %s while updating charger for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
            else:
                self.log_exception_once(
                    cre,
                    f"Unable to obtain the vehicle charger state for {self._redacted_vin}",
                )
        except Exception as exception:
            self.log_exception_once(
                exception,
                f"Unable to obtain the vehicle charger state for {self._redacted_vin}",
            )

    async def update_vehicle_longterm(self):
        await self.update_vehicle_tripdata("longTerm")

    async def update_vehicle_shortterm(self):
        await self.update_vehicle_tripdata("shortTerm")

    async def update_vehicle_tripdata(self, kind: str):
        redacted_vin = self._redacted_vin
        if not self.support_trip_data:
            _LOGGER.debug(
                "TRIP DATA: Trip data support is disabled for VIN: %s. Exiting update process.",
                redacted_vin,
            )
            return
        try:
            td_cur, td_rst = await self._audi_service.get_tripdata(
                self._vehicle.vin, kind
            )
            self._vehicle.state[kind.lower() + "_current"] = {
                "tripID": td_cur.tripID,
                "averageElectricEngineConsumption": td_cur.averageElectricEngineConsumption,
                "averageFuelConsumption": td_cur.averageFuelConsumption,
                "averageSpeed": td_cur.averageSpeed,
                "mileage": td_cur.mileage,
                "startMileage": td_cur.startMileage,
                "traveltime": td_cur.traveltime,
                "timestamp": td_cur.timestamp,
                "overallMileage": td_cur.overallMileage,
                "zeroEmissionDistance": td_cur.zeroEmissionDistance,
            }
            self._vehicle.state[kind.lower() + "_reset"] = {
                "tripID": td_rst.tripID,
                "averageElectricEngineConsumption": td_rst.averageElectricEngineConsumption,
                "averageFuelConsumption": td_rst.averageFuelConsumption,
                "averageSpeed": td_rst.averageSpeed,
                "mileage": td_rst.mileage,
                "startMileage": td_rst.startMileage,
                "traveltime": td_rst.traveltime,
                "timestamp": td_rst.timestamp,
                "overallMileage": td_rst.overallMileage,
                "zeroEmissionDistance": td_rst.zeroEmissionDistance,
            }

        except builtins.TimeoutError:
            _LOGGER.debug(
                "TRIP DATA: TimeoutError encountered while updating trip data for VIN: %s.",
                redacted_vin,
            )
            raise
        except ClientResponseError as cre:
            if cre.status == 404:
                _LOGGER.debug(
                    "TRIP DATA: ClientResponseError with status %s for VIN: %s. Vehicle does not support trip data — disabling.",
                    cre.status,
                    redacted_vin,
                )
                self.support_trip_data = False
            elif cre.status in (403, 502):
                _LOGGER.debug(
                    "TRIP DATA: Received status %s while updating trip data for VIN: %s. This is typically transient and may resolve on its own.",
                    cre.status,
                    redacted_vin,
                )
            elif cre.status != 204:
                _LOGGER.debug(
                    "TRIP DATA: ClientResponseError with status %s while updating trip data for VIN: %s. Error: %s",
                    cre.status,
                    redacted_vin,
                    cre,
                )
            else:
                _LOGGER.debug(
                    "TRIP DATA: Trip data currently not available for VIN: %s. Received 204 status.",
                    redacted_vin,
                )

        except Exception as e:
            _LOGGER.error(
                "TRIP DATA: An unexpected error occurred while updating trip data for VIN: %s. Error: %s",
                redacted_vin,
                e,
            )

    @property
    def last_update_time(self):
        if self.last_update_time_supported:
            return self._vehicle.state.get("last_update_time")

    @property
    def last_update_time_supported(self):
        check = self._vehicle.state.get("last_update_time")
        if check:
            return True

    @property
    def service_inspection_time(self):
        """Return time left for service inspection"""
        if self.service_inspection_time_supported:
            return int(
                self._vehicle.fields.get("MAINTENANCE_INTERVAL_TIME_TO_INSPECTION")
            )

    @property
    def service_inspection_time_supported(self) -> bool:
        check = self._vehicle.fields.get("MAINTENANCE_INTERVAL_TIME_TO_INSPECTION")
        return parse_int(check) is not None

    @property
    def service_inspection_distance(self):
        """Return distance left for service inspection"""
        if self.service_inspection_distance_supported:
            return int(
                self._vehicle.fields.get("MAINTENANCE_INTERVAL_DISTANCE_TO_INSPECTION")
            )

    @property
    def service_inspection_distance_supported(self) -> bool:
        check = self._vehicle.fields.get("MAINTENANCE_INTERVAL_DISTANCE_TO_INSPECTION")
        return parse_int(check) is not None

    @property
    def service_adblue_distance(self):
        """Return distance left for service inspection"""
        if self.service_adblue_distance_supported:
            return int(self._vehicle.fields.get("ADBLUE_RANGE"))

    @property
    def service_adblue_distance_supported(self) -> bool:
        check = self._vehicle.fields.get("ADBLUE_RANGE")
        return parse_int(check) is not None

    @property
    def oil_change_time(self):
        """Return time left for oil change"""
        if self.oil_change_time_supported:
            return int(
                self._vehicle.fields.get("MAINTENANCE_INTERVAL_TIME_TO_OIL_CHANGE")
            )

    @property
    def oil_change_time_supported(self) -> bool:
        check = self._vehicle.fields.get("MAINTENANCE_INTERVAL_TIME_TO_OIL_CHANGE")
        return parse_int(check) is not None

    @property
    def oil_change_distance(self):
        """Return distance left for oil change"""
        if self.oil_change_distance_supported:
            return int(
                self._vehicle.fields.get("MAINTENANCE_INTERVAL_DISTANCE_TO_OIL_CHANGE")
            )

    @property
    def oil_change_distance_supported(self) -> bool:
        check = self._vehicle.fields.get("MAINTENANCE_INTERVAL_DISTANCE_TO_OIL_CHANGE")
        return parse_int(check) is not None

    @property
    def oil_level(self):
        """Return oil level percentage"""
        if self.oil_level_supported:
            return parse_float(
                self._vehicle.fields.get("OIL_LEVEL_DIPSTICKS_PERCENTAGE")
            )

    @property
    def oil_level_supported(self):
        """Check if oil level is supported."""
        check = self._vehicle.fields.get("OIL_LEVEL_DIPSTICKS_PERCENTAGE")
        return not isinstance(check, bool) and check is not None

    @property
    def oil_level_binary(self):
        """Return oil level binary."""
        if self.oil_level_binary_supported:
            return not self._vehicle.fields.get("OIL_LEVEL_DIPSTICKS_PERCENTAGE")

    @property
    def oil_level_binary_supported(self):
        """Check if oil level binary is supported."""
        return isinstance(
            self._vehicle.fields.get("OIL_LEVEL_DIPSTICKS_PERCENTAGE"), bool
        )

    @property
    def preheater_active(self):
        state = self._vehicle.state.get("climatisationState")
        legacy = self._vehicle.state.get("preheaterState")
        if legacy:
            report = legacy.get("climatisationStateReport") or {}
            if (legacy_state := report.get("climatisationState")) is not None:
                state = legacy_state
        if state is None:
            return None
        return str(state).lower() not in _INACTIVE_PREHEATER_STATES

    @property
    def preheater_active_supported(self):
        return self.preheater_active is not None

    @property
    def preheater_duration(self):
        if self.preheater_duration_supported:
            res = (
                self._vehicle.state["preheaterState"]
                .get("climatisationStateReport")
                .get("climatisationDuration")
            )
            return parse_int(res)

    @property
    def preheater_duration_supported(self):
        return self.preheater_state_supported

    @property
    def preheater_remaining_supported(self):
        return self.preheater_state_supported

    @property
    def preheater_remaining(self):
        if self.preheater_remaining_supported:
            res = (
                self._vehicle.state["preheaterState"]
                .get("climatisationStateReport")
                .get("remainingClimateTime")
            )
            return parse_int(res)

    @property
    def parking_light(self):
        """Return true if parking light is on"""
        if self.parking_light_supported:
            try:
                check = self._vehicle.fields.get("LIGHT_STATUS")
                return check[0]["status"] != "off" or check[1]["status"] != "off"
            except KeyError:
                return False

    @property
    def parking_light_supported(self):
        """Return true if parking light is supported"""
        check = self._vehicle.fields.get("LIGHT_STATUS")
        if check:
            return True

    @property
    def braking_status(self):
        """Return true if braking status is on"""
        if self.braking_status_supported:
            check = self._vehicle.fields.get("BRAKING_STATUS")
            return check != "2"

    @property
    def braking_status_supported(self):
        """Return true if braking status is supported"""
        check = self._vehicle.fields.get("BRAKING_STATUS")
        if check:
            return True

    @property
    def mileage(self):
        if self.mileage_supported:
            check = self._vehicle.fields.get("UTC_TIME_AND_KILOMETER_STATUS")
            return parse_int(check)

    @property
    def mileage_supported(self):
        """Return true if mileage is supported"""
        check = self._vehicle.fields.get("UTC_TIME_AND_KILOMETER_STATUS")
        if check and parse_int(check):
            return True

    @property
    def range(self):
        if self.range_supported:
            check = self._vehicle.fields.get("TOTAL_RANGE")
            return parse_int(check)

    @property
    def range_supported(self) -> bool:
        """Return true if range is supported"""
        check = self._vehicle.fields.get("TOTAL_RANGE")
        return parse_int(check) is not None

    @property
    def tank_level(self):
        if self.tank_level_supported:
            check = self._vehicle.fields.get("TANK_LEVEL_IN_PERCENTAGE")
            return parse_int(check)

    @property
    def tank_level_supported(self) -> bool:
        """Return true if tank_level is supported"""
        check = self._vehicle.fields.get("TANK_LEVEL_IN_PERCENTAGE")
        return parse_int(check) is not None

    @property
    def position(self):
        """Return position."""
        if self.position_supported:
            return self._vehicle.state.get("position")

    @property
    def position_supported(self):
        """Return true if vehicle has position."""
        check = self._vehicle.state.get("position")
        if check:
            return True

    @property
    def any_window_open_supported(self):
        """Return true if window state is supported"""
        checkLeftFront = self._vehicle.fields.get("STATE_LEFT_FRONT_WINDOW")
        checkLeftRear = self._vehicle.fields.get("STATE_LEFT_REAR_WINDOW")
        checkRightFront = self._vehicle.fields.get("STATE_RIGHT_FRONT_WINDOW")
        checkRightRear = self._vehicle.fields.get("STATE_RIGHT_REAR_WINDOW")
        checkSunRoof = self._vehicle.fields.get("STATE_SUN_ROOF_MOTOR_COVER", None)
        checkRoofCover = self._vehicle.fields.get("STATE_ROOF_COVER_WINDOW", None)
        acceptable_window_states = ["3", "0", None]
        if (
            checkLeftFront
            and checkLeftRear
            and checkRightFront
            and checkRightRear
            and (checkSunRoof in acceptable_window_states)
            and (checkRoofCover in acceptable_window_states)
        ):
            return True

    @property
    def any_window_open(self):
        if self.any_window_open_supported:
            checkLeftFront = self._vehicle.fields.get("STATE_LEFT_FRONT_WINDOW")
            checkLeftRear = self._vehicle.fields.get("STATE_LEFT_REAR_WINDOW")
            checkRightFront = self._vehicle.fields.get("STATE_RIGHT_FRONT_WINDOW")
            checkRightRear = self._vehicle.fields.get("STATE_RIGHT_REAR_WINDOW")
            checkSunRoof = self._vehicle.fields.get("STATE_SUN_ROOF_MOTOR_COVER", None)
            checkRoofCover = self._vehicle.fields.get("STATE_ROOF_COVER_WINDOW", None)
            acceptable_window_states = ["3", None]
            return not (
                checkLeftFront == "3"
                and checkLeftRear == "3"
                and checkRightFront == "3"
                and checkRightRear == "3"
                and (checkSunRoof in acceptable_window_states)
                and (checkRoofCover in acceptable_window_states)
            )

    @property
    def left_front_window_open_supported(self):
        return self._vehicle.fields.get("STATE_LEFT_FRONT_WINDOW")

    @property
    def left_front_window_open(self):
        if self.left_front_window_open_supported:
            return self._vehicle.fields.get("STATE_LEFT_FRONT_WINDOW") != "3"

    @property
    def right_front_window_open_supported(self):
        return self._vehicle.fields.get("STATE_RIGHT_FRONT_WINDOW")

    @property
    def right_front_window_open(self):
        if self.right_front_window_open_supported:
            return self._vehicle.fields.get("STATE_RIGHT_FRONT_WINDOW") != "3"

    @property
    def left_rear_window_open_supported(self):
        return self._vehicle.fields.get("STATE_LEFT_REAR_WINDOW")

    @property
    def left_rear_window_open(self):
        if self.left_rear_window_open_supported:
            return self._vehicle.fields.get("STATE_LEFT_REAR_WINDOW") != "3"

    @property
    def right_rear_window_open_supported(self):
        return self._vehicle.fields.get("STATE_RIGHT_REAR_WINDOW")

    @property
    def right_rear_window_open(self):
        if self.right_rear_window_open_supported:
            return self._vehicle.fields.get("STATE_RIGHT_REAR_WINDOW") != "3"

    @property
    def sun_roof_supported(self):
        return self._vehicle.fields.get("STATE_SUN_ROOF_MOTOR_COVER")

    @property
    def sun_roof(self):
        if self.sun_roof_supported:
            return self._vehicle.fields.get("STATE_SUN_ROOF_MOTOR_COVER") != "3"

    @property
    def roof_cover_supported(self):
        return self._vehicle.fields.get("STATE_ROOF_COVER_WINDOW")

    @property
    def roof_cover(self):
        if self.roof_cover_supported:
            return self._vehicle.fields.get("STATE_ROOF_COVER_WINDOW") != "3"

    @property
    def any_door_unlocked_supported(self):
        checkLeftFront = self._vehicle.fields.get("LOCK_STATE_LEFT_FRONT_DOOR")
        checkLeftRear = self._vehicle.fields.get("LOCK_STATE_LEFT_REAR_DOOR")
        checkRightFront = self._vehicle.fields.get("LOCK_STATE_RIGHT_FRONT_DOOR")
        checkRightRear = self._vehicle.fields.get("LOCK_STATE_RIGHT_REAR_DOOR")
        if checkLeftFront and checkLeftRear and checkRightFront and checkRightRear:
            return True

    @property
    def any_door_unlocked(self):
        if self.any_door_unlocked_supported:
            checkLeftFront = self._vehicle.fields.get("LOCK_STATE_LEFT_FRONT_DOOR")
            checkLeftRear = self._vehicle.fields.get("LOCK_STATE_LEFT_REAR_DOOR")
            checkRightFront = self._vehicle.fields.get("LOCK_STATE_RIGHT_FRONT_DOOR")
            checkRightRear = self._vehicle.fields.get("LOCK_STATE_RIGHT_REAR_DOOR")
            return not (
                checkLeftFront == "2"
                and checkLeftRear == "2"
                and checkRightFront == "2"
                and checkRightRear == "2"
            )

    @property
    def any_door_open_supported(self):
        checkLeftFront = self._vehicle.fields.get("OPEN_STATE_LEFT_FRONT_DOOR")
        checkLeftRear = self._vehicle.fields.get("OPEN_STATE_LEFT_REAR_DOOR")
        checkRightFront = self._vehicle.fields.get("OPEN_STATE_RIGHT_FRONT_DOOR")
        checkRightRear = self._vehicle.fields.get("OPEN_STATE_RIGHT_REAR_DOOR")
        if checkLeftFront and checkLeftRear and checkRightFront and checkRightRear:
            return True

    @property
    def any_door_open(self):
        if self.any_door_open_supported:
            checkLeftFront = self._vehicle.fields.get("OPEN_STATE_LEFT_FRONT_DOOR")
            checkLeftRear = self._vehicle.fields.get("OPEN_STATE_LEFT_REAR_DOOR")
            checkRightFront = self._vehicle.fields.get("OPEN_STATE_RIGHT_FRONT_DOOR")
            checkRightRear = self._vehicle.fields.get("OPEN_STATE_RIGHT_REAR_DOOR")
            return not (
                checkLeftFront == "3"
                and checkLeftRear == "3"
                and checkRightFront == "3"
                and checkRightRear == "3"
            )

    @property
    def left_front_door_open_supported(self):
        return self._vehicle.fields.get("OPEN_STATE_LEFT_FRONT_DOOR")

    @property
    def left_front_door_open(self):
        if self.left_front_door_open_supported:
            return self._vehicle.fields.get("OPEN_STATE_LEFT_FRONT_DOOR") != "3"

    @property
    def right_front_door_open_supported(self):
        return self._vehicle.fields.get("OPEN_STATE_RIGHT_FRONT_DOOR")

    @property
    def right_front_door_open(self):
        if self.right_front_door_open_supported:
            return self._vehicle.fields.get("OPEN_STATE_RIGHT_FRONT_DOOR") != "3"

    @property
    def left_rear_door_open_supported(self):
        return self._vehicle.fields.get("OPEN_STATE_LEFT_REAR_DOOR")

    @property
    def left_rear_door_open(self):
        if self.left_rear_door_open_supported:
            return self._vehicle.fields.get("OPEN_STATE_LEFT_REAR_DOOR") != "3"

    @property
    def right_rear_door_open_supported(self):
        return self._vehicle.fields.get("OPEN_STATE_RIGHT_REAR_DOOR")

    @property
    def right_rear_door_open(self):
        if self.right_rear_door_open_supported:
            return self._vehicle.fields.get("OPEN_STATE_RIGHT_REAR_DOOR") != "3"

    @property
    def doors_trunk_status_supported(self):
        return (
            self.any_door_open_supported
            and self.any_door_unlocked_supported
            and self.trunk_open_supported
            and self.trunk_unlocked_supported
        )

    @property
    def doors_trunk_status(self):
        if (
            self.any_door_open_supported
            and self.any_door_unlocked_supported
            and self.trunk_open_supported
            and self.trunk_unlocked_supported
        ):
            if self.any_door_open or self.trunk_open:
                return "Open"
            elif self.any_door_unlocked or self.trunk_unlocked:
                return "Closed"
            else:
                return "Locked"

    @property
    def trunk_unlocked(self):
        if self.trunk_unlocked_supported:
            check = self._vehicle.fields.get("LOCK_STATE_TRUNK_LID")
            return check != "2"

    @property
    def trunk_unlocked_supported(self):
        check = self._vehicle.fields.get("LOCK_STATE_TRUNK_LID")
        if check:
            return True

    @property
    def trunk_open(self):
        if self.trunk_open_supported:
            check = self._vehicle.fields.get("OPEN_STATE_TRUNK_LID")
            return check != "3"

    @property
    def trunk_open_supported(self):
        check = self._vehicle.fields.get("OPEN_STATE_TRUNK_LID")
        if check:
            return True

    @property
    def hood_open(self):
        if self.hood_open_supported:
            check = self._vehicle.fields.get("OPEN_STATE_HOOD")
            return check != "3"

    @property
    def hood_open_supported(self):
        check = self._vehicle.fields.get("OPEN_STATE_HOOD")
        if check:
            return True

    @property
    def charging_state(self):
        """Return charging state"""
        if self.charging_state_supported:
            return self._vehicle.state.get("chargingState")

    @property
    def charging_state_supported(self):
        check = self._vehicle.state.get("chargingState")
        if check:
            return True

    @property
    def charging_mode(self):
        """Return charging mode"""
        if self.charging_mode_supported:
            return self._vehicle.state.get("chargeMode")

    @property
    def charging_mode_supported(self):
        check = self._vehicle.state.get("chargeMode")
        return check is not None and check != "unsupported"

    @property
    def preferred_charge_mode(self):
        """Return the charge mode the car is set to, not the one in progress."""
        if self.preferred_charge_mode_supported:
            return self._vehicle.state.get("preferredChargeMode")

    @property
    def preferred_charge_mode_supported(self):
        check = self._vehicle.state.get("preferredChargeMode")
        return check is not None and check != "unsupported"

    @property
    def available_charge_modes(self):
        """Return the modes the car says it accepts, which can be empty."""
        modes = self._vehicle.state.get("availableChargeModes")
        return modes if isinstance(modes, list) else None

    @property
    def energy_flow(self):
        """Return charging mode"""
        if self.energy_flow_supported:
            return self._vehicle.state.get("energyFlow")

    @property
    def energy_flow_supported(self):
        check = self._vehicle.state.get("energyFlow")
        if check is not None:
            return True

    @property
    def charging_type(self):
        """Return charging type"""
        if self.charging_type_supported:
            return self._vehicle.state.get("chargeType")

    @property
    def charging_type_supported(self):
        check = self._vehicle.state.get("chargeType")
        if check and check != "unsupported":
            return True

    @property
    def charging_current_limit_a(self):
        """Modern numeric AC charging current limit reported by CARIAD."""
        value = self._vehicle.state.get("chargingCurrentLimitA")
        return parse_float(value) if value is not None else None

    @property
    def charging_current_limit_mode(self):
        return self._vehicle.state.get("chargingCurrentLimitMode")

    @property
    def charging_plug_auto_unlock(self):
        value = self._vehicle.state.get("chargingPlugAutoUnlock")
        if value == "on":
            return "enabled"
        if value == "off":
            return "disabled"
        return None

    @property
    def vehicle_reported_online(self):
        value = self._vehicle.state.get("vehicleReportedOnline")
        if value is True:
            return "online"
        if value is False:
            return "offline"
        return None

    @property
    def vehicle_reported_active(self):
        value = self._vehicle.state.get("vehicleReportedActive")
        if value is True:
            return "active"
        if value is False:
            return "inactive"
        return None

    @property
    def max_charge_current(self):
        """Return max charge current"""
        if self.max_charge_current_supported:
            try:
                return parse_float(self._vehicle.state.get("maxChargeCurrent"))
            except ValueError:
                return -1

    @property
    def max_charge_current_supported(self):
        check = self._vehicle.state.get("maxChargeCurrent")
        if check is not None:
            return True

    @property
    def actual_charge_rate(self):
        """Return actual charge rate"""
        if self.actual_charge_rate_supported:
            try:
                return parse_float(self._vehicle.state.get("actualChargeRate"))
            except ValueError:
                return -1

    @property
    def actual_charge_rate_supported(self):
        check = self._vehicle.state.get("actualChargeRate")
        if check is not None:
            return True

    @property
    def actual_charge_rate_unit(self):
        return "km/h"

    @property
    def charging_power(self):
        """Return charging power"""
        if self.charging_power_supported:
            try:
                return parse_float(self._vehicle.state.get("chargingPower"))
            except ValueError:
                return -1

    @property
    def charging_power_supported(self):
        check = self._vehicle.state.get("chargingPower")
        if check is not None:
            return True

    @property
    def primary_engine_type(self):
        """Return primary engine type"""
        if self.primary_engine_type_supported:
            return self._vehicle.state.get("engineTypeFirstEngine")

    @property
    def primary_engine_type_supported(self):
        check = self._vehicle.state.get("engineTypeFirstEngine")
        if check and check != "unsupported":
            return True

    @property
    def secondary_engine_type(self):
        """Return secondary engine type"""
        if self.secondary_engine_type_supported:
            return self._vehicle.state.get("engineTypeSecondEngine")

    @property
    def secondary_engine_type_supported(self):
        check = self._vehicle.state.get("engineTypeSecondEngine")
        if check and check != "unsupported":
            return True

    @property
    def primary_engine_range(self):
        """Return primary engine range"""
        if self.primary_engine_range_supported:
            return self._vehicle.state.get("primaryEngineRange")

    @property
    def primary_engine_range_supported(self):
        check = self._vehicle.state.get("primaryEngineRange")
        if check and check != "unsupported":
            return True

    @property
    def primary_engine_range_percent(self):
        """Return primary engine range"""
        if self.primary_engine_range_percent_supported:
            return self._vehicle.state.get("primaryEngineRangePercent")

    @property
    def primary_engine_range_percent_supported(self):
        check = self._vehicle.state.get("primaryEngineRangePercent")
        if check and check != "unsupported":
            return True

    @property
    def secondary_engine_range(self):
        """Return secondary engine range"""
        if self.secondary_engine_range_supported:
            return self._vehicle.state.get("secondaryEngineRange")

    @property
    def secondary_engine_range_supported(self):
        check = self._vehicle.state.get("secondaryEngineRange")
        if check is not None and check != "unsupported":
            return True

    @property
    def car_type(self):
        """Return secondary engine range"""
        if self.car_type_supported:
            return self._vehicle.state.get("carType")

    @property
    def car_type_supported(self):
        check = self._vehicle.state.get("carType")
        if check and check != "unsupported":
            return True

    @property
    def secondary_engine_range_percent(self):
        """Return secondary engine range"""
        if self.secondary_engine_range_percent_supported:
            return self._vehicle.state.get("secondaryEngineRangePercent")

    @property
    def secondary_engine_range_percent_supported(self):
        check = self._vehicle.state.get("secondaryEngineRangePercent")
        if check and check != "unsupported":
            return True

    @property
    def hybrid_range(self):
        """Return hybrid range"""
        if self.hybrid_range_supported:
            return self._vehicle.state.get("hybridRange")

    @property
    def hybrid_range_supported(self):
        check = self._vehicle.state.get("hybridRange")
        if check and check != "unsupported":
            return True

    @property
    def state_of_charge(self):
        """Return state of charge"""
        if self.state_of_charge_supported:
            return parse_int(self._vehicle.state.get("stateOfCharge"))

    @property
    def state_of_charge_supported(self):
        return parse_int(self._vehicle.state.get("stateOfCharge")) is not None

    @property
    def remaining_charging_time(self):
        """Return remaining charging time"""
        if self.remaining_charging_time_supported:
            return self._vehicle.state.get("remainingChargingTime", 0)

    @property
    def remaining_charging_time_unit(self):
        return "min"

    @property
    def remaining_charging_time_supported(self):
        return self.car_type in ["hybrid", "electric"]

    @property
    def charging_complete_time(self):
        """Return the datetime when charging is or was expected to be complete."""
        # Check if remaining charging time is not supported
        if not self.remaining_charging_time_supported:
            return None
        # If there's no last update or remaining time, we can't calculate
        if self.last_update_time is None or self.remaining_charging_time is None:
            return None
        # Calculate the complete time whenever there is a positive remaining time
        if self.remaining_charging_time > 0:
            calculated_time = self.last_update_time + timedelta(
                minutes=self.remaining_charging_time
            )
            self.charging_complete_time_frozen = (
                calculated_time  # Always update the frozen time
            )
            return calculated_time
        # If the remaining time is zero or negative, and no frozen time is set,
        # we have no knowledge of the last completion time, so return None
        if self.charging_complete_time_frozen is None:
            return None
        # Otherwise, return the frozen complete time
        return self.charging_complete_time_frozen

    @property
    def target_state_of_charge(self):
        """Return state of charge"""
        if self.target_state_of_charge_supported:
            return parse_int(self._vehicle.state.get("targetstateOfCharge"))

    @property
    def target_state_of_charge_supported(self):
        return parse_int(self._vehicle.state.get("targetstateOfCharge")) is not None

    @property
    def active_charging_profile_target_soc(self):
        """Return the target SoC of the location profile the car is parked in.

        This is the limit the car actually charges to. target_state_of_charge is
        the global setting, which a location profile overrides, so the two
        disagree whenever a profile is in force (upstream #722).
        """
        if self.active_charging_profile_target_soc_supported:
            return parse_int(self._vehicle.state.get("activeChargingProfileTargetSoc"))

    @property
    def active_charging_profile_target_soc_supported(self):
        return (
            parse_int(self._vehicle.state.get("activeChargingProfileTargetSoc"))
            is not None
        )

    @property
    def active_charging_profile_max_charging_current(self):
        """Return the AC charging current of the location profile the car is
        parked in: "max" or "reduced"."""
        if self.active_charging_profile_max_charging_current_supported:
            return self._vehicle.state.get("activeChargingProfileMaxChargingCurrent")

    @property
    def active_charging_profile_max_charging_current_supported(self):
        return self._vehicle.state.get("activeChargingProfileMaxChargingCurrent") in (
            "max",
            "reduced",
        )

    @property
    def active_charging_profile_name(self):
        """Return the name of the charging profile in force at this location."""
        if self.active_charging_profile_name_supported:
            return self._vehicle.state.get("activeChargingProfileName")

    @property
    def active_charging_profile_name_supported(self):
        return self._vehicle.state.get("activeChargingProfileName") is not None

    @property
    def active_charging_profile_id(self):
        if self.active_charging_profile_id_supported:
            return parse_int(self._vehicle.state.get("activeChargingProfileId"))

    @property
    def active_charging_profile_id_supported(self):
        return parse_int(self._vehicle.state.get("activeChargingProfileId")) is not None

    @property
    def active_charging_profile_min_soc(self):
        """Return the minimum SoC the profile tops up to regardless of schedule."""
        if self.active_charging_profile_min_soc_supported:
            return parse_int(self._vehicle.state.get("activeChargingProfileMinSoc"))

    @property
    def active_charging_profile_min_soc_supported(self):
        return (
            parse_int(self._vehicle.state.get("activeChargingProfileMinSoc"))
            is not None
        )

    @property
    def charging_profiles(self):
        """Return every location profile, for the attribute payload."""
        return self._vehicle.state.get("chargingProfiles")

    @property
    def charging_profiles_supported(self):
        return isinstance(self._vehicle.state.get("chargingProfiles"), list)

    @property
    def preferred_charging_time_start(self):
        if self.preferred_charging_time_start_supported:
            return self._vehicle.state.get("preferredChargingTimeStart")

    @property
    def preferred_charging_time_start_supported(self):
        return self._vehicle.state.get("preferredChargingTimeStart") is not None

    @property
    def preferred_charging_time_end(self):
        if self.preferred_charging_time_end_supported:
            return self._vehicle.state.get("preferredChargingTimeEnd")

    @property
    def preferred_charging_time_end_supported(self):
        return self._vehicle.state.get("preferredChargingTimeEnd") is not None

    @property
    def preferred_charging_time_enabled(self):
        return self._vehicle.state.get("preferredChargingTimeEnabled")

    @property
    def climatisation_timers(self):
        return self._vehicle.state.get("climatisationTimers")

    @property
    def climatisation_timer_count(self):
        return self._vehicle.state.get("climatisationTimerCount")

    @property
    def climatisation_timer_enabled_count(self):
        return self._vehicle.state.get("climatisationTimerEnabledCount")

    @property
    def next_climatisation_timer_local(self):
        return self._vehicle.state.get("nextClimatisationTimerLocal")

    @property
    def charging_timers(self):
        """Return the departure/charging timers, for the attribute payload."""
        return self._vehicle.state.get("chargingTimers")

    @property
    def charging_timers_supported(self):
        return isinstance(self._vehicle.state.get("chargingTimers"), list)

    @property
    def charging_timer_enabled_count(self):
        if self.charging_timer_enabled_count_supported:
            return parse_int(self._vehicle.state.get("chargingTimerEnabledCount"))

    @property
    def charging_timer_enabled_count_supported(self):
        return (
            parse_int(self._vehicle.state.get("chargingTimerEnabledCount")) is not None
        )

    @property
    def next_charging_timer_departure(self):
        return self._vehicle.state.get("nextChargingTimerDeparture")

    @property
    def plug_state(self):
        """Return plug state"""
        if self.plug_state_supported:
            check = self._vehicle.state.get("plugState")
            return check not in ("invalid", "disconnected")

    @property
    def plug_state_supported(self):
        check = self._vehicle.state.get("plugState")
        if check:
            return True

    @property
    def plug_lock_state(self):
        """Return plug lock state"""
        if self.plug_lock_state_supported:
            check = self._vehicle.state.get("plugLockState")
            return check != "locked"

    @property
    def plug_lock_state_supported(self):
        check = self._vehicle.state.get("plugLockState")
        if check:
            return True

    @property
    def external_power(self):
        """Return external Power"""
        if self.external_power_supported:
            external_power_status = self._vehicle.state.get("externalPower")
            if external_power_status == "unavailable":
                return "Not Ready"
            elif external_power_status == "ready":
                return "Ready"
            else:
                return external_power_status

    @property
    def external_power_supported(self):
        return self._vehicle.state.get("externalPower") is not None

    @property
    def plug_led_color(self):
        """Return plug LED Color"""
        if self.plug_led_color_supported:
            return self._vehicle.state.get("plugledColor")

    @property
    def plug_led_color_supported(self):
        check = self._vehicle.state.get("plugledColor")
        if check:
            return True

    @property
    def climatisation_state(self):
        if self.climatisation_state_supported:
            return self._vehicle.state.get("climatisationState")

    @property
    def capabilities(self) -> frozenset[str]:
        """What the car says it can do. Empty when it does not report the list,
        which every caller must treat as "unknown", never as "nothing"."""
        value = self._vehicle.state.get("userCapabilities")
        return frozenset(value) if isinstance(value, list) else frozenset()

    @property
    def impaired_capabilities(self) -> frozenset[str]:
        """Capabilities the car lists while also reporting an error against
        them. Listed is not the same as working."""
        value = self._vehicle.state.get("userCapabilitiesImpaired")
        return frozenset(value) if isinstance(value, list) else frozenset()

    def has_capability(self, capability: str) -> bool | None:
        """True, False, or None when the car reports no capability list at all.

        Three-valued deliberately: a caller that cannot tell "not capable" from
        "did not say" will delete entities on the vehicles that never report
        the list.
        """
        caps = self.capabilities
        if not caps:
            return None
        return capability in caps

    @property
    def climatisation_state_supported(self):
        check = self._vehicle.state.get("climatisationState")
        if check:
            return True

    @property
    def climatisation_target_temperature(self):
        """Return the target temperature the car is set to, in Celsius.

        Reported by the car, so it does not have to be held locally. Note the
        car stores half degrees even though the api_level 1 write truncates to
        whole ones.
        """
        if self.climatisation_target_temperature_supported:
            return self._vehicle.state.get("climatisationTargetTemperatureC")

    @property
    def climatisation_target_temperature_supported(self):
        return self._vehicle.state.get("climatisationTargetTemperatureC") is not None

    @property
    def climatisation_window_heating_enabled(self):
        return self._vehicle.state.get("climatisationWindowHeatingEnabled")

    @property
    def climatisation_window_heating_enabled_supported(self):
        return self._vehicle.state.get("climatisationWindowHeatingEnabled") is not None

    @property
    def climatisation_at_unlock(self):
        return self._vehicle.state.get("climatisationAtUnlock")

    @property
    def climatisation_at_unlock_supported(self):
        return self._vehicle.state.get("climatisationAtUnlock") is not None

    @property
    def climatisation_zone_front_left(self):
        return self._vehicle.state.get("climatisationZoneFrontLeft")

    @property
    def climatisation_zone_front_left_supported(self):
        return self._vehicle.state.get("climatisationZoneFrontLeft") is not None

    @property
    def climatisation_zone_front_right(self):
        return self._vehicle.state.get("climatisationZoneFrontRight")

    @property
    def climatisation_zone_front_right_supported(self):
        return self._vehicle.state.get("climatisationZoneFrontRight") is not None

    @property
    def climatisation_zone_rear_left(self):
        return self._vehicle.state.get("climatisationZoneRearLeft")

    @property
    def climatisation_zone_rear_left_supported(self):
        return self._vehicle.state.get("climatisationZoneRearLeft") is not None

    @property
    def climatisation_zone_rear_right(self):
        return self._vehicle.state.get("climatisationZoneRearRight")

    @property
    def climatisation_zone_rear_right_supported(self):
        return self._vehicle.state.get("climatisationZoneRearRight") is not None

    @property
    def outdoor_temperature(self):
        if self.outdoor_temperature_supported:
            return self._vehicle.state.get("outdoorTemperature")

    @property
    def outdoor_temperature_supported(self):
        check = self._vehicle.state.get("outdoorTemperature")
        if check:
            return True

    @property
    def glass_surface_heating(self):
        if self.glass_surface_heating_supported:
            return self._vehicle.state.get("isMirrorHeatingActive")

    @property
    def glass_surface_heating_supported(self):
        return self._vehicle.state.get("isMirrorHeatingActive") is not None

    @property
    def position_last_updated(self):
        """When the vehicle last reported the position, not when HA last polled.

        parkingposition carries its own carCapturedTimestamp and only moves when
        the car reports a new position, so a location can be hours old while the
        entity looks current. Exposing the capture time lets an automation decide
        whether a position is fresh enough to act on.
        """
        if self.position_last_updated_supported:
            return (self._vehicle.state.get("position") or {}).get("timestamp")

    @property
    def position_last_updated_supported(self):
        return (self._vehicle.state.get("position") or {}).get("timestamp") is not None

    @property
    def park_time(self):
        """Legacy true parking clock or a labeled last parked-position capture.

        CARIAD parkingposition supplies carCapturedTimestamp. It is the time
        Audi captured the *parked GPS position*, not a verified parking-start
        or engine-off event. Never claim a more precise meaning.
        """
        legacy = self._vehicle.state.get("vehicleParkingClock")
        if legacy is not None:
            return legacy
        position = self._vehicle.state.get("position") or {}
        if isinstance(position, dict):
            return position.get("parktime") or position.get("timestamp")
        return None

    @property
    def park_time_source(self):
        if self._vehicle.state.get("vehicleParkingClock") is not None:
            return "vehicle_parking_clock"
        if self.park_time is not None:
            return "last_parked_position_capture_estimate"
        return "unavailable"

    @property
    def park_time_supported(self):
        return self.park_time is not None

    @property
    def remaining_climatisation_time(self):
        if self.remaining_climatisation_time_supported:
            remaining_time = self._vehicle.state.get("remainingClimatisationTime")
            if remaining_time is not None and remaining_time < 0:
                return 0
            elif remaining_time is not None:
                return remaining_time
        return None

    @property
    def remaining_climatisation_time_supported(self):
        return self._vehicle.state.get("remainingClimatisationTime") is not None

    @property
    def preheater_state(self):
        check = self._vehicle.state.get("preheaterState")
        if check:
            return True

    @property
    def preheater_state_supported(self):
        check = self._vehicle.state.get("preheaterState")
        if check:
            return True

    @property
    def door_lock_status(self):
        """The car's own lock verdict for the whole vehicle, "locked" or
        "unlocked". Preferred over doors_trunk_status, which needs all four
        doors and so has nothing to say about a coupé."""
        if self.door_lock_status_supported:
            return self._vehicle.state.get("doorLockStatus")

    @property
    def door_lock_status_supported(self):
        check = self._vehicle.state.get("doorLockStatus")
        return check is not None and check != "unsupported"

    @property
    def warning_lights(self):
        """The warning lamps the car is showing, each a dict without its icon.
        An empty list means the car reports no warnings."""
        if self.warning_lights_supported:
            return self._vehicle.state.get("warningLights")

    @property
    def warning_lights_supported(self):
        return isinstance(self._vehicle.state.get("warningLights"), list)

    @property
    def lock_supported(self):
        """A property, not a method. As a method the support check saw a bound
        function, which is always truthy, and created the lock on every car
        including those with no S-PIN and no way to know the state (#861)."""
        return bool(
            self._audi_service._spin is not None
            and (self.door_lock_status_supported or self.doors_trunk_status_supported)
        )

    @property
    def shortterm_current(self):
        """Return shortterm."""
        if self.shortterm_current_supported:
            return self._vehicle.state.get("shortterm_current")

    @property
    def shortterm_current_supported(self):
        """Return true if vehicle has shortterm_current."""
        check = self._vehicle.state.get("shortterm_current")
        if check:
            return True

    @property
    def shortterm_reset(self):
        """Return shortterm."""
        if self.shortterm_reset_supported:
            return self._vehicle.state.get("shortterm_reset")

    @property
    def shortterm_reset_supported(self):
        """Return true if vehicle has shortterm_reset."""
        check = self._vehicle.state.get("shortterm_reset")
        if check:
            return True

    @property
    def longterm_current(self):
        """Return longterm."""
        if self.longterm_current_supported:
            return self._vehicle.state.get("longterm_current")

    @property
    def longterm_current_supported(self):
        """Return true if vehicle has longterm_current."""
        check = self._vehicle.state.get("longterm_current")
        if check:
            return True

    @property
    def longterm_reset(self):
        """Return longterm."""
        if self.longterm_reset_supported:
            return self._vehicle.state.get("longterm_reset")

    @property
    def longterm_reset_supported(self):
        """Return true if vehicle has longterm_reset."""
        check = self._vehicle.state.get("longterm_reset")
        if check:
            return True

    @property
    def is_moving(self):
        """Return true if the vehicle is moving."""
        if self.is_moving_supported:
            return self._vehicle.state.get("is_moving")

    @property
    def is_moving_supported(self):
        """Return true if vehicle can move."""
        return True
