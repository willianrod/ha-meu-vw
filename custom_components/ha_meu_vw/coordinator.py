"""DataUpdateCoordinator for Meu VW vehicles."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CLIENT_SECRET,
    CONF_ENABLE_COMMANDS,
    CONF_ENABLE_TRIPS,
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
    DEFAULT_POLL_INTERVAL,
    DEFAULT_REGION,
    DOMAIN,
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
from .vwlib.models import VehicleState

LOGGER = logging.getLogger(__name__)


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
        self._poll_interval = int(
            entry.options.get(
                CONF_POLL_INTERVAL,
                entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            )
        )
        self._session_store = MemorySessionStore(self._stored_session(entry))
        self.client = self._build_client(entry, self._session_store)
        self._last_persisted_session = entry.data.get(CONF_SESSION)
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=self._poll_interval),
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

    async def _async_update_data(self) -> dict[str, VehicleSnapshot]:
        try:
            try:
                data = await self.hass.async_add_executor_job(self._poll_vehicles)
            except AuthError as exc:
                if _is_transient_auth_error(exc):
                    raise UpdateFailed(
                        f"Meu VW authentication temporarily unavailable: {exc}"
                    ) from exc
                raise ConfigEntryAuthFailed(str(exc)) from exc
            except ApiError as exc:
                status = getattr(exc, "status_code", None)
                if status in (401, 403):
                    raise ConfigEntryAuthFailed(str(exc)) from exc
                raise UpdateFailed(str(exc)) from exc
            except UpdateFailed:
                raise
            except Exception as exc:
                raise UpdateFailed(f"Unexpected error polling Meu VW: {exc}") from exc
            return data
        finally:
            # Persist a rotated session even if a later API call fails, so a
            # one-time refresh token is never lost.
            self._persist_session()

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
        await self.async_request_refresh()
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
        return {
            "selected_vins": sorted(self.selected_vins),
            "enable_commands": self.enable_commands,
            "enable_trips": self.enable_trips,
            "update_interval_seconds": self._poll_interval,
            "vehicles": vehicles,
        }
