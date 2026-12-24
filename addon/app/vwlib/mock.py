"""Deterministic mock backend for local development, HACS mock mode and tests.

The mock reads a canonical fixture and simulates login, vehicle listing,
telemetry polling and remote commands. It never touches the network.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from importlib import resources
from typing import Any

from .auth import AuthError, MockAuthClient, Session
from .capabilities import Powertrain, VehicleCapabilities
from .client import CommandResult, VehicleClient, VehicleCommand, VehicleInfo
from .models import LocationReading, VehicleState

MOCK_VIN = "VWMOCK00000000001"
MOCK_NICKNAME = "Meu VW (mock)"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware_utc(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def load_sample_payload() -> dict[str, Any]:
    """Return a fresh copy of the packaged canonical telemetry fixture."""
    resource = resources.files("vwlib") / "fixtures" / "sample_telemetry.json"
    with resource.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("sample_telemetry.json must contain a JSON object")
    return data


class MockVehicleClient(VehicleClient):
    """In-memory vehicle client with deterministic state and command handling."""

    def __init__(
        self,
        *,
        vin: str | None = None,
        clock: Callable[[], datetime] | None = None,
        fixture: Mapping[str, Any] | None = None,
        auth: MockAuthClient | None = None,
        model: str = "Mock Vehicle",
        version_name: str = "Mock",
        spin: str = "",
    ) -> None:
        self._clock = clock or _utcnow
        self._auth = auth or MockAuthClient(clock=self._clock)
        self._fixture = dict(fixture) if fixture is not None else None
        self._vin_override = vin
        self._state: VehicleState | None = None
        self._model = model
        self._version_name = version_name
        self._spin = spin
        self._logged_in = False
        self.command_history: list[tuple[str, VehicleCommand]] = []
        self._capabilities: VehicleCapabilities | None = None

    def _ensure_loaded(self) -> VehicleState:
        """Load the sample fixture lazily so construction never blocks the loop.

        Home Assistant builds the client on the event loop; callers poll in an
        executor, so deferring the packaged fixture read here keeps setup free
        of synchronous disk I/O.
        """
        if self._state is not None:
            return self._state
        payload = dict(load_sample_payload() if self._fixture is None else self._fixture)
        if self._vin_override:
            payload["vin"] = self._vin_override
        self._state = VehicleState.from_dict(payload)
        self._capabilities = self._build_capabilities()
        return self._state

    def _loaded_capabilities(self) -> VehicleCapabilities:
        self._ensure_loaded()
        assert self._capabilities is not None
        return self._capabilities

    def _build_capabilities(self) -> VehicleCapabilities:
        state = self._state
        assert state is not None
        electric = (
            state.battery_level_percent is not None
            or state.charging is not None
            or state.plugged_in is not None
            or state.electric_range_km is not None
        )
        fuel = state.fuel_level_percent is not None or state.fuel_consumption_kmpl is not None
        if electric and fuel:
            powertrain = Powertrain.PHEV
        elif electric:
            powertrain = Powertrain.BEV
        else:
            powertrain = Powertrain.FLEX
        return VehicleCapabilities(
            powertrain=powertrain,
            lock_unlock=True,
            honk=True,
            flash=True,
            engine_start=True,
            engine_stop=True,
            telemetry=True,
            fuel=fuel or powertrain is Powertrain.FLEX,
            electric=electric,
            charging=electric,
            location=True,
            online=True,
            warnings=True,
            flags={"mock": True},
        )

    @property
    def vin(self) -> str:
        return self._ensure_loaded().vin

    @property
    def auth(self) -> MockAuthClient:
        return self._auth

    @property
    def session(self) -> Session | None:
        return self._auth.session if hasattr(self._auth, "session") else None

    def login(self) -> None:
        self._auth.login("mock", "mock")
        self._logged_in = True

    def list_vehicles(self) -> list[VehicleInfo]:
        self._require_login()
        state = self._ensure_loaded()
        return [
            VehicleInfo(
                vin=state.vin,
                nickname=MOCK_NICKNAME,
                model=self._model,
                version_name=self._version_name,
                capabilities=self._loaded_capabilities(),
            )
        ]

    def get_capabilities(self, vin: str) -> VehicleCapabilities:
        self._require_login()
        state = self._ensure_loaded()
        if vin != state.vin:
            raise ValueError(f"unknown vehicle VIN {vin!r}")
        return self._loaded_capabilities()

    def get_telemetry(self, vin: str) -> VehicleState:
        self._require_login()
        state = self._ensure_loaded()
        if vin != state.vin:
            raise ValueError(f"unknown vehicle VIN {vin!r}")
        return replace(state, captured_at=_aware_utc(self._clock))

    def get_latest_location(self, vin: str) -> LocationReading | None:
        """Return the mock fixture's current GPS location without moving."""
        self._require_login()
        state = self._ensure_loaded()
        if vin != state.vin:
            raise ValueError(f"unknown vehicle VIN {vin!r}")
        return LocationReading(
            latitude=state.latitude,
            longitude=state.longitude,
            location_at=state.location_at,
            heading=state.heading,
            location_source=state.location_source,
        )

    def send_command(
        self,
        vin: str,
        command: VehicleCommand,
        *,
        spin: str | None = None,
        pairing: Mapping[str, Any] | None = None,
    ) -> CommandResult:
        del pairing
        self._require_login()
        state = self._ensure_loaded()
        if vin != state.vin:
            raise ValueError(f"unknown vehicle VIN {vin!r}")
        if not isinstance(command, VehicleCommand):
            raise ValueError(f"unsupported command {command!r}")
        if command is VehicleCommand.LOCK:
            self._state = replace(state, doors_locked=True)
        elif command is VehicleCommand.UNLOCK:
            self._state = replace(state, doors_locked=False)
        elif command is VehicleCommand.ENGINE_START:
            if self._spin and spin and str(spin) != self._spin:
                return CommandResult(success=False, message="SPIN rejected (mock)")
            self._state = replace(state, engine_running=True)
        elif command is VehicleCommand.ENGINE_STOP:
            self._state = replace(state, engine_running=False)
        self.command_history.append((vin, command))
        return CommandResult(success=True, message=f"{command.value} simulated")

    def _require_login(self) -> None:
        if not self._logged_in:
            raise AuthError("mock client is not logged in; call login() first")
