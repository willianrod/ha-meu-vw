"""DataUpdateCoordinator for Meu VW vehicles."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import partial
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CLIENT_SECRET,
    CONF_ENABLE_COMMANDS,
    CONF_ENABLE_LOCATION_TRACKING,
    CONF_ENABLE_TRIPS,
    CONF_LOCATION_GRACE_PERIOD,
    CONF_LOCATION_POLL_INTERVAL,
    CONF_MOCK,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_REGION,
    CONF_SESSION,
    CONF_SESSION_TOKEN,
    CONF_SPIN,
    CONF_USERNAME,
    CONF_VIN,
    CONF_VINS,
    DEFAULT_ENABLE_LOCATION_TRACKING,
    DEFAULT_LOCATION_GRACE_PERIOD,
    DEFAULT_LOCATION_POLL_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_REGION,
    DOMAIN,
    MAX_LOCATION_GRACE_PERIOD,
    MAX_LOCATION_POLL_INTERVAL,
    MAX_POLL_INTERVAL,
    MIN_LOCATION_GRACE_PERIOD,
    MIN_LOCATION_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)
from .vwlib.auth import AuthError, AuthNetworkError, MemorySessionStore, Session
from .vwlib.capabilities import VehicleCapabilities
from .vwlib.client import (
    ApiError,
    CommandResult,
    VehicleClient,
    VehicleCommand,
    VehicleInfo,
    create_client,
)
from .vwlib.config import ClientConfig
from .vwlib.models import LocationReading, VehicleState

LOGGER = logging.getLogger(__name__)

MAX_LOCATION_BACKOFF_SECONDS = 900
MAX_RETRY_AFTER_SECONDS = 86400

LocationBatch = tuple[dict[str, LocationReading], Exception | None]


def _option_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _parse_retry_after(value: Any) -> float | None:
    """Parse an HTTP Retry-After value (seconds or HTTP-date) safely."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    if seconds <= 0:
        return 1.0
    return min(seconds, float(MAX_RETRY_AFTER_SECONDS))


def _is_transient_auth_error(exc: AuthError) -> bool:
    """Return True when an auth failure is transient and should be retried."""
    if isinstance(exc, AuthNetworkError):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and (status in (408, 425, 429) or status >= 500)


@dataclass(frozen=True)
class VehicleSnapshot:
    """Latest state/capabilities snapshot for one VIN."""

    info: VehicleInfo
    state: VehicleState
    capabilities: VehicleCapabilities


class MeuVwCoordinator(DataUpdateCoordinator[dict[str, VehicleSnapshot]]):
    """Poll all vehicles belonging to one Meu VW account."""

    @staticmethod
    def _selected_vins(entry: ConfigEntry) -> set[str]:
        raw_vins = entry.options.get(CONF_VINS)
        if isinstance(raw_vins, (list, tuple, set)):
            values = {str(item).strip().upper() for item in raw_vins if str(item).strip()}
            if values:
                return values
        legacy = str(entry.options.get(CONF_VIN, entry.data.get(CONF_VIN, "")) or "").strip()
        return {legacy.upper()} if legacy else set()

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.options_snapshot = dict(entry.options)
        self.enable_commands = bool(
            entry.options.get(
                CONF_ENABLE_COMMANDS,
                entry.data.get(CONF_ENABLE_COMMANDS, True),
            )
        )
        self.enable_trips = bool(
            entry.options.get(
                CONF_ENABLE_TRIPS,
                entry.data.get(CONF_ENABLE_TRIPS, True),
            )
        )
        self.selected_vins = self._selected_vins(entry)
        self._poll_interval = _option_int(
            entry.options.get(
                CONF_POLL_INTERVAL,
                entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            ),
            default=DEFAULT_POLL_INTERVAL,
            minimum=MIN_POLL_INTERVAL,
            maximum=MAX_POLL_INTERVAL,
        )
        self.enable_location_tracking = bool(
            entry.options.get(
                CONF_ENABLE_LOCATION_TRACKING,
                entry.data.get(
                    CONF_ENABLE_LOCATION_TRACKING,
                    DEFAULT_ENABLE_LOCATION_TRACKING,
                ),
            )
        )
        self.location_poll_interval = _option_int(
            entry.options.get(
                CONF_LOCATION_POLL_INTERVAL,
                entry.data.get(CONF_LOCATION_POLL_INTERVAL, DEFAULT_LOCATION_POLL_INTERVAL),
            ),
            default=DEFAULT_LOCATION_POLL_INTERVAL,
            minimum=MIN_LOCATION_POLL_INTERVAL,
            maximum=MAX_LOCATION_POLL_INTERVAL,
        )
        self.location_grace_period = _option_int(
            entry.options.get(
                CONF_LOCATION_GRACE_PERIOD,
                entry.data.get(CONF_LOCATION_GRACE_PERIOD, DEFAULT_LOCATION_GRACE_PERIOD),
            ),
            default=DEFAULT_LOCATION_GRACE_PERIOD,
            minimum=MIN_LOCATION_GRACE_PERIOD,
            maximum=MAX_LOCATION_GRACE_PERIOD,
        )
        self._session_store = MemorySessionStore(self._stored_session(entry))
        self.client = self._build_client(entry, self._session_store)
        self._last_persisted_session = entry.data.get(CONF_SESSION)
        self._next_full_poll_at: float | None = None
        self._next_location_poll_at: float | None = None
        self._tracking_on_vins: set[str] = set()
        self._tracking_grace_until: dict[str, float] = {}
        self._location_failures = 0
        self._api_backoff_until: float | None = None
        self._force_full_refresh = False
        self._last_poll_mode = "full"
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=self._poll_interval),
            always_update=False,
        )

    @staticmethod
    def _stored_session(entry: ConfigEntry) -> Session | None:
        raw = entry.data.get(CONF_SESSION)
        if not isinstance(raw, dict):
            return None
        try:
            return Session.from_dict(raw)
        except AuthError:
            LOGGER.warning("Stored Meu VW session is invalid; re-authenticating")
            return None

    @staticmethod
    def _build_client(entry: ConfigEntry, store: MemorySessionStore) -> VehicleClient:
        config = ClientConfig(
            mock=bool(entry.data.get(CONF_MOCK, False)),
            username=entry.data.get(CONF_USERNAME, ""),
            password=entry.data.get(CONF_PASSWORD, ""),
            session_token=entry.data.get(CONF_SESSION_TOKEN, ""),
            client_secret=entry.data.get(CONF_CLIENT_SECRET, ""),
            spin=entry.options.get(CONF_SPIN, entry.data.get(CONF_SPIN, "")),
            enable_trips=bool(
                entry.options.get(
                    CONF_ENABLE_TRIPS,
                    entry.data.get(CONF_ENABLE_TRIPS, True),
                )
            ),
            region=entry.data.get(CONF_REGION, DEFAULT_REGION),
            vin=entry.options.get(CONF_VIN, entry.data.get(CONF_VIN, "")) or "",
        )
        return create_client(config, session_store=store)

    def _poll_vehicles(self) -> dict[str, VehicleSnapshot]:
        client = self.client
        client.login()
        infos = client.list_vehicles()
        if self.selected_vins:
            infos = [info for info in infos if info.vin.upper() in self.selected_vins]
            if not infos:
                configured = ", ".join(sorted(self.selected_vins))
                raise UpdateFailed(
                    f"Configured vehicle(s) {configured} not found in the Meu VW garage"
                )
        if not infos:
            raise UpdateFailed(
                "No vehicles returned by Meu VW; check that the car is added to the "
                "account and Carro Conectado is active"
            )
        snapshots: dict[str, VehicleSnapshot] = {}
        last_error: Exception | None = None
        for info in infos:
            try:
                state = client.get_telemetry(info.vin)
            except ApiError as exc:
                if exc.status_code == 429:
                    # Rate limit is account-wide; stop the full poll and let
                    # the coordinator back off instead of hitting other cars.
                    raise
                # One disconnected/unsupported car must not hide the others.
                last_error = exc
                LOGGER.warning("Skipping vehicle %s during poll: %s", info.vin, exc)
                continue
            capabilities = client.get_capabilities(info.vin)
            snapshots[info.vin] = VehicleSnapshot(
                info=info,
                state=state,
                capabilities=capabilities,
            )
        if not snapshots and last_error is not None:
            raise last_error
        if not snapshots:
            raise UpdateFailed("No Meu VW vehicle data could be polled")
        return snapshots

    def _current_data(self) -> dict[str, VehicleSnapshot]:
        return self.data if isinstance(self.data, dict) else {}

    def _supports_location_updates(self) -> bool:
        return callable(getattr(self.client, "get_latest_location", None))

    def _active_tracking_vins(self) -> list[str]:
        return sorted(self._tracking_on_vins | set(self._tracking_grace_until))

    def _prune_location_tracking(self, now: float) -> None:
        for vin, until in list(self._tracking_grace_until.items()):
            if now >= until:
                self._tracking_grace_until.pop(vin, None)

    def _update_tracking_from_snapshots(
        self,
        data: dict[str, VehicleSnapshot],
        now: float,
    ) -> None:
        current_vins = set(data)
        self._tracking_on_vins.intersection_update(current_vins)
        for vin in list(self._tracking_grace_until):
            if vin not in current_vins:
                self._tracking_grace_until.pop(vin, None)
        if not self.enable_location_tracking or not self._supports_location_updates():
            self._tracking_on_vins.clear()
            self._tracking_grace_until.clear()
            return
        for vin, snapshot in data.items():
            signal = snapshot.state.car_on
            was_on = vin in self._tracking_on_vins
            if signal is True:
                self._tracking_on_vins.add(vin)
                self._tracking_grace_until.pop(vin, None)
            elif was_on:
                # Keep fast location polling for a grace window after the
                # status poll first observes the ignition/engine off.
                self._tracking_on_vins.discard(vin)
                if self.location_grace_period > 0:
                    self._tracking_grace_until[vin] = now + self.location_grace_period

    def _fetch_latest_locations(self, vins: list[str]) -> LocationBatch:
        readings: dict[str, LocationReading] = {}
        for vin in vins:
            try:
                reading = self.client.get_latest_location(vin)
            except Exception as exc:  # executor worker; coordinator handles backoff
                return readings, exc
            if reading is not None:
                readings[vin] = reading
        return readings, None

    def _merge_location_readings(
        self,
        readings: dict[str, LocationReading],
    ) -> dict[str, VehicleSnapshot]:
        base = self._current_data()
        if not base or not readings:
            return base
        captured_at = datetime.now(UTC)
        merged = dict(base)
        changed = False
        for vin, reading in readings.items():
            snapshot = base.get(vin)
            if snapshot is None:
                continue
            new_state = snapshot.state.with_location(reading, captured_at=captured_at)
            if new_state is not snapshot.state and new_state != snapshot.state:
                merged[vin] = replace(snapshot, state=new_state)
                changed = True
        return merged if changed else base

    def _location_backoff_delay(self, error: Exception) -> float:
        retry_after = _parse_retry_after(getattr(error, "retry_after", None))
        if retry_after is not None:
            return retry_after
        failures = max(1, self._location_failures)
        base = max(60, self.location_poll_interval)
        exponent = min(failures - 1, 5)
        return float(min(base * (2**exponent), MAX_LOCATION_BACKOFF_SECONDS))

    async def _async_update_locations(
        self,
        vins: list[str],
        now: float,
    ) -> dict[str, VehicleSnapshot]:
        self._last_poll_mode = "location"
        try:
            readings, error = await self.hass.async_add_executor_job(
                self._fetch_latest_locations,
                vins,
            )
        except Exception as exc:  # defensive: executor wrapper itself failed
            readings, error = {}, exc
        data = self._merge_location_readings(readings)
        if error is None:
            self._location_failures = 0
            self._next_location_poll_at = now + self.location_poll_interval
            return data
        if isinstance(error, AuthError) and not _is_transient_auth_error(error):
            raise ConfigEntryAuthFailed(str(error)) from error
        self._location_failures += 1
        status = getattr(error, "status_code", None)
        rate_limited = status == 429
        delay = self._location_backoff_delay(error)
        if rate_limited:
            self._api_backoff_until = now + delay
            LOGGER.warning(
                "Meu VW latestLocation rate limited (HTTP 429); backing off %.0fs",
                delay,
            )
        else:
            LOGGER.warning(
                "Meu VW latestLocation poll failed: %s; retrying in %.0fs",
                error,
                delay,
            )
        self._next_location_poll_at = now + delay
        # Cached data is kept and entities stay available during transient
        # location-only failures; only HTTP 429 blocks all requests.
        return data

    def _schedule_next(self, now: float) -> None:
        candidates: list[float] = []
        if self._api_backoff_until is not None:
            if self._api_backoff_until > now:
                candidates.append(self._api_backoff_until)
            else:
                self._api_backoff_until = None
        if self._next_full_poll_at is not None:
            candidates.append(self._next_full_poll_at)
        if self._active_tracking_vins():
            if self._next_location_poll_at is None:
                self._next_location_poll_at = now + self.location_poll_interval
            candidates.append(self._next_location_poll_at)
        else:
            self._next_location_poll_at = None
        next_at = min(candidates) if candidates else now + self._poll_interval
        self.update_interval = timedelta(seconds=max(1.0, next_at - now))

    async def _async_update_full(self, now: float) -> dict[str, VehicleSnapshot]:
        self._force_full_refresh = False
        self._last_poll_mode = "full"
        try:
            try:
                data = await self.hass.async_add_executor_job(self._poll_vehicles)
            except AuthError as exc:
                self.update_interval = timedelta(seconds=self._poll_interval)
                if _is_transient_auth_error(exc):
                    raise UpdateFailed(
                        f"Meu VW authentication temporarily unavailable: {exc}"
                    ) from exc
                raise ConfigEntryAuthFailed(str(exc)) from exc
            except ApiError as exc:
                status = getattr(exc, "status_code", None)
                if status in (401, 403):
                    self.update_interval = timedelta(seconds=self._poll_interval)
                    raise ConfigEntryAuthFailed(str(exc)) from exc
                if status == 429:
                    delay = _parse_retry_after(getattr(exc, "retry_after", None))
                    if delay is None:
                        delay = float(max(self._poll_interval, 60))
                    self._api_backoff_until = now + delay
                    self.update_interval = timedelta(seconds=delay)
                    raise UpdateFailed(str(exc), retry_after=delay) from exc
                self.update_interval = timedelta(seconds=self._poll_interval)
                raise UpdateFailed(str(exc)) from exc
            except UpdateFailed:
                self.update_interval = timedelta(seconds=self._poll_interval)
                raise
            except Exception as exc:
                self.update_interval = timedelta(seconds=self._poll_interval)
                raise UpdateFailed(f"Unexpected error polling Meu VW: {exc}") from exc

            self._api_backoff_until = None
            self._location_failures = 0
            self._next_full_poll_at = now + self._poll_interval
            self._update_tracking_from_snapshots(data, now)
            if self._active_tracking_vins():
                self._next_location_poll_at = now + self.location_poll_interval
                self.update_interval = timedelta(seconds=self.location_poll_interval)
            else:
                self._next_location_poll_at = None
                self.update_interval = timedelta(seconds=self._poll_interval)
            return data
        finally:
            # Persist a rotated session even if a later API call fails, so a
            # one-time refresh token is never lost.
            self._persist_session()

    async def _async_update_data(self) -> dict[str, VehicleSnapshot]:
        now = monotonic()
        if self._api_backoff_until is not None:
            remaining = self._api_backoff_until - now
            if remaining > 0:
                self._last_poll_mode = "backoff"
                self.update_interval = timedelta(seconds=max(1.0, remaining))
                if self.data is None:
                    raise UpdateFailed(
                        f"Meu VW API backoff active; retrying in {remaining:.0f}s",
                        retry_after=max(1.0, remaining),
                    )
                return self._current_data()
            self._api_backoff_until = None
        self._prune_location_tracking(now)
        full_due = (
            self._force_full_refresh
            or self.data is None
            or self._next_full_poll_at is None
            or now >= self._next_full_poll_at
        )
        if full_due:
            return await self._async_update_full(now)
        active = self._active_tracking_vins()
        location_due = self._next_location_poll_at is None or now >= self._next_location_poll_at
        data = self._current_data()
        if active and location_due:
            data = await self._async_update_locations(active, now)
        self._schedule_next(now)
        return data

    async def async_request_full_refresh(self) -> None:
        """Request an immediate full telemetry poll (not just a location tick)."""
        self._force_full_refresh = True
        await self.async_request_refresh()

    def _persist_session(self) -> None:
        session = getattr(self.client, "session", None)
        if not isinstance(session, Session):
            return
        payload = session.to_dict()
        if payload == self._last_persisted_session:
            return
        self._last_persisted_session = payload
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={**self.entry.data, CONF_SESSION: payload},
        )

    def vehicle_for_vin(self, vin: str | None) -> str:
        """Resolve a VIN, defaulting to the single vehicle when unambiguous."""
        data = self.data or {}
        if vin:
            wanted = vin.strip().upper()
            for existing in data:
                if existing.upper() == wanted:
                    return existing
            raise HomeAssistantError(f"Unknown Meu VW VIN: {vin}")
        if len(data) == 1:
            return next(iter(data))
        if not data:
            raise HomeAssistantError("No Meu VW vehicle data available yet")
        raise HomeAssistantError("This Meu VW account has multiple vehicles; specify a VIN")

    async def async_send_command(
        self,
        vin: str,
        command: VehicleCommand,
        *,
        spin: str | None = None,
    ) -> CommandResult:
        if not self.enable_commands:
            raise HomeAssistantError(
                "Remote commands are disabled in the Meu VW integration options"
            )
        resolved = self.vehicle_for_vin(vin)
        spin_value = spin
        if command in (VehicleCommand.ENGINE_START, VehicleCommand.ENGINE_STOP):
            spinner = (
                spin_value
                or self.entry.options.get(CONF_SPIN, "")
                or self.entry.data.get(CONF_SPIN, "")
            )
            spin_value = spinner or None
        try:
            try:
                result = await self.hass.async_add_executor_job(
                    partial(
                        self.client.send_command,
                        resolved,
                        command,
                        spin=spin_value,
                    )
                )
            except AuthError as exc:
                if _is_transient_auth_error(exc):
                    raise HomeAssistantError(
                        f"Meu VW authentication temporarily unavailable: {exc}"
                    ) from exc
                raise ConfigEntryAuthFailed(str(exc)) from exc
            except ApiError as exc:
                raise HomeAssistantError(str(exc)) from exc
            except ValueError as exc:
                raise HomeAssistantError(str(exc)) from exc
            if not result.success:
                raise HomeAssistantError(result.message or f"{command.value} failed")
        finally:
            self._persist_session()
        await self.async_request_full_refresh()
        return result

    async def async_shutdown_client(self) -> None:
        close = getattr(self.client, "close", None)
        if callable(close):
            await self.hass.async_add_executor_job(close)

    def diagnostics_data(self) -> dict[str, Any]:
        data = self.data or {}
        vehicles: list[dict[str, Any]] = []
        for vin, snapshot in data.items():
            vehicles.append(
                {
                    "vin": vin,
                    "info": {
                        "vin": snapshot.info.vin,
                        "nickname": snapshot.info.nickname,
                        "model": snapshot.info.model,
                        "version_name": snapshot.info.version_name,
                        "model_year": snapshot.info.model_year,
                        "license_plate": snapshot.info.license_plate,
                    },
                    "capabilities": snapshot.capabilities.to_dict(),
                    "state": snapshot.state.to_dict(),
                }
            )
        now = monotonic()
        return {
            "selected_vins": sorted(self.selected_vins),
            "enable_commands": self.enable_commands,
            "enable_trips": self.enable_trips,
            "update_interval_seconds": self._poll_interval,
            "location_tracking": {
                "enabled": self.enable_location_tracking,
                "location_poll_interval_seconds": self.location_poll_interval,
                "grace_period_seconds": self.location_grace_period,
                "on_vins": sorted(self._tracking_on_vins),
                "grace_vins": sorted(self._tracking_grace_until),
                "location_failures": self._location_failures,
                "api_backoff_remaining_seconds": (
                    max(0.0, round(self._api_backoff_until - now, 1))
                    if self._api_backoff_until is not None
                    else 0.0
                ),
                "last_poll_mode": self._last_poll_mode,
            },
            "vehicles": vehicles,
        }
