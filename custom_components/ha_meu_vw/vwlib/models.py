"""Normalized vehicle data model for Volkswagen Meu VW (Brazil) vehicles.

The Meu VW app is used by many Volkswagen models sold in Brazil: combustion
(TSI/GTI), flex-fuel, SUVs and pickups, and (where the app/API exposes them)
BEV/PHEV vehicles. This module defines a canonical, model-agnostic state shape
that the rest of the integration and the add-on work with.

Every powertrain-specific field is optional. Missing or unsupported values are
``None`` (or empty maps / tuple); a source that does not report a field simply
leaves it empty instead of failing the poll. :meth:`VehicleState.from_dict`
accepts tolerant upstream-ish representations (numeric strings, ``LOCKED`` /
``UNLOCKED``, ``OPEN`` / ``CLOSED``, ``online`` / ``offline``, ISO timestamps,
warning objects, etc.).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any


class StateValidationError(ValueError):
    """Raised when a canonical telemetry payload cannot be normalized."""


def parse_timestamp(value: Any, field_name: str = "captured_at") -> datetime:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise StateValidationError(f"{field_name}: timestamp is empty")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise StateValidationError(
                f"{field_name}: invalid ISO-8601 timestamp {value!r}"
            ) from exc
    else:
        raise StateValidationError(
            f"{field_name}: expected ISO-8601 string, got {type(value).__name__}"
        )

    if parsed.tzinfo is None:
        raise StateValidationError(f"{field_name}: timestamp must include a timezone")
    return parsed.astimezone(UTC)


def format_timestamp(value: datetime) -> str:
    """Format a datetime as UTC ISO-8601 with a trailing ``Z``."""
    if value.tzinfo is None:
        raise StateValidationError("timestamp must include a timezone")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _optional_timestamp(value: Any, name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return parse_timestamp(value, name)


def _optional_float(value: Any, name: str) -> float | None:
    """Parse a number or numeric string (upstream values are often strings)."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise StateValidationError(f"{name}: expected number or null, got {value!r}")
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            result = float(text)
        except ValueError as exc:
            raise StateValidationError(
                f"{name}: expected number or numeric string, got {value!r}"
            ) from exc
    else:
        raise StateValidationError(f"{name}: expected number or numeric string, got {value!r}")
    if not math.isfinite(result):
        raise StateValidationError(f"{name}: must be a finite number")
    return result


def _optional_lock_state(value: Any, name: str = "doors_locked") -> bool | None:
    """Parse canonical bools or the API's ``LOCKED``/``UNLOCKED`` strings."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return None
        if text in {"locked", "lock", "true", "closed", "securado"}:
            return True
        if text in {"unlocked", "unlock", "false", "open", "aberto"}:
            return False
    raise StateValidationError(f"{name}: expected boolean, LOCKED/UNLOCKED, or null, got {value!r}")


def _optional_online(value: Any, name: str = "online") -> bool | None:
    """Parse canonical bools, booleans-as-numbers and online/offline strings."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return None
        if text in {"online", "true", "1", "connected", "device.connected", "yes", "on"}:
            return True
        if text in {"offline", "false", "0", "disconnected", "device.disconnected", "no", "off"}:
            return False
    raise StateValidationError(f"{name}: expected boolean, online/offline, or null, got {value!r}")


def _optional_bool(value: Any, name: str) -> bool | None:
    """Parse tolerant boolean-ish values for generic binary state fields."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return None
        if text in {"true", "1", "yes", "on", "active", "charging", "plugged", "connected"}:
            return True
        if text in {
            "false",
            "0",
            "no",
            "off",
            "inactive",
            "not_charging",
            "not charging",
            "unplugged",
            "disconnected",
            "idle",
            "stopped",
        }:
            return False
    raise StateValidationError(f"{name}: expected boolean-ish value or null, got {value!r}")


def _openings_map(value: Any, name: str) -> dict[str, bool]:
    """Parse a door/window map with boolean, OPEN/CLOSED or enum values.

    Keys are preserved as received (e.g. ``frontLeft``, ``trunk``, ``sunRoof``).
    """
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise StateValidationError(f"{name}: expected object of booleans/statuses")
    result: dict[str, bool] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise StateValidationError(f"{name}: keys must be non-empty strings")
        if isinstance(item, bool):
            result[key] = item
        elif isinstance(item, str):
            text = item.strip().lower()
            if text in {"open", "aberto", "true", "1", "ajar"}:
                result[key] = True
            elif text in {"closed", "fechado", "false", "0", "locked"}:
                result[key] = False
            else:
                raise StateValidationError(
                    f"{name}.{key}: expected boolean or OPEN/CLOSED, got {item!r}"
                )
        else:
            raise StateValidationError(
                f"{name}.{key}: expected boolean or OPEN/CLOSED, got {item!r}"
            )
    return result


def _status_bool_map(
    value: Any,
    name: str,
    *,
    true_values: frozenset[str],
    false_values: frozenset[str],
) -> dict[str, bool]:
    """Parse a keyed status map (e.g. per-door locks, lights), skipping unsupported keys."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise StateValidationError(f"{name}: expected object of booleans/statuses")
    result: dict[str, bool] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise StateValidationError(f"{name}: keys must be non-empty strings")
        if isinstance(item, bool):
            result[key] = item
        elif isinstance(item, str):
            text = item.strip().lower()
            if text in true_values:
                result[key] = True
            elif text in false_values:
                result[key] = False
            # Values such as UNSUPPORTED/UNKNOWN are ignored so the entity is omitted.
        else:
            raise StateValidationError(
                f"{name}.{key}: expected boolean or status string, got {item!r}"
            )
    return result


def _lock_map(value: Any, name: str = "door_locks") -> dict[str, bool]:
    """Parse per-door lock status (LOCKED/UNLOCKED) into booleans."""
    return _status_bool_map(
        value,
        name,
        true_values=frozenset({"locked", "lock", "true", "1", "closed"}),
        false_values=frozenset({"unlocked", "unlock", "false", "0", "open"}),
    )


def _lights_map(value: Any, name: str = "lights") -> dict[str, bool]:
    """Parse light status (ON/OFF) into booleans; unsupported keys are skipped."""
    return _status_bool_map(
        value,
        name,
        true_values=frozenset({"on", "true", "1", "active"}),
        false_values=frozenset({"off", "false", "0", "inactive"}),
    )


def _optional_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise StateValidationError(f"{name}: expected integer or null, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError as exc:
            raise StateValidationError(f"{name}: expected integer or null, got {value!r}") from exc
    raise StateValidationError(f"{name}: expected integer or null, got {value!r}")


def _optional_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise StateValidationError(f"{name}: expected string or null, got {value!r}")
    text = value.strip()
    return text or None


def _optional_mapping(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise StateValidationError(f"{name}: expected object or null")
    return dict(value)


def _mappings_tuple(value: Any, name: str) -> tuple[Mapping[str, Any], ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise StateValidationError(f"{name}: expected list of objects")
    result: list[Mapping[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise StateValidationError(f"{name}[{index}]: expected object, got {item!r}")
        result.append(dict(item))
    return tuple(result)


def _warnings_tuple(value: Any, name: str = "warnings") -> tuple[str, ...]:
    """Parse a warning list from strings or upstream warning objects.

    The observed upstream warning shapes are the Meu VW Connect telemetry
    objects (``title`` / ``description`` / ``alerta``) and older app fixture
    objects (``alert`` / ``msgSubCategoryDesc``). Canonical warnings are plain
    strings: prefer the most descriptive non-empty field in the order
    ``msgSubCategoryDesc``, ``description``, ``title``, ``alert``, ``alerta``,
    ``warning``. A single string is accepted as a one-element tuple.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, (bytes, bytearray)) or not isinstance(value, Sequence):
        raise StateValidationError(f"{name}: expected list of warnings")

    result: list[str] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            text = item.strip()
            if text:
                result.append(text)
        elif isinstance(item, Mapping):
            text = ""
            for key in (
                "msgSubCategoryDesc",
                "description",
                "title",
                "alert",
                "alerta",
                "warning",
                "message",
            ):
                candidate = item.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    text = candidate.strip()
                    break
            if text:
                result.append(text)
        else:
            raise StateValidationError(
                f"{name}[{index}]: expected string or warning object, got {item!r}"
            )
    return tuple(result)


def _check_range(
    name: str,
    value: float | None,
    low: float | None = None,
    high: float | None = None,
) -> None:
    if value is None:
        return
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
    ):
        raise StateValidationError(f"{name}: must be a finite number")
    number = float(value)
    if low is not None and number < low:
        raise StateValidationError(f"{name}: must be >= {low}, got {number}")
    if high is not None and number > high:
        raise StateValidationError(f"{name}: must be <= {high}, got {number}")


# Canonical field names in serialization order. New powertrain fields are all
# optional; older producers that omit them still parse cleanly.
_OPTIONAL_NUMBERS: tuple[tuple[str, float | None, float | None], ...] = (
    ("odometer_km", 0.0, None),
    ("fuel_level_percent", 0.0, 100.0),
    ("ethanol_level_percent", 0.0, 100.0),
    ("fuel_consumption_kmpl", 0.0, None),
    ("battery_voltage", 0.0, None),
    ("battery_level_percent", 0.0, 100.0),
    ("range_km", 0.0, None),
    ("electric_range_km", 0.0, None),
    ("charge_power_kw", 0.0, None),
    ("charge_time_remaining_minutes", 0.0, None),
    ("latitude", -90.0, 90.0),
    ("longitude", -180.0, 180.0),
)

_OPTIONAL_BOOLS: tuple[str, ...] = (
    "doors_locked",
    "online",
    "charging",
    "plugged_in",
    "engine_running",
)

_OPTIONAL_TIMESTAMPS: tuple[str, ...] = (
    "location_at",
    "status_at",
    "instrument_cluster_at",
    "online_checked_at",
)

_CLAMP_ON_VALUES = frozenset(
    {
        "ON",
        "TRUE",
        "1",
        "ACTIVE",
        "RUNNING",
        "STARTED",
        "IGNITION_ON",
        "ENGINE_ON",
        "CAR_ON",
        "CLAMP_ON",
    }
)
_CLAMP_OFF_VALUES = frozenset(
    {
        "OFF",
        "FALSE",
        "0",
        "INACTIVE",
        "STOPPED",
        "IDLE",
        "IGNITION_OFF",
        "ENGINE_OFF",
        "CAR_OFF",
        "CLAMP_OFF",
    }
)


@dataclass(frozen=True)
class LocationReading:
    """Location-only update parsed from ``latestLocation``.

    ``location_at`` is the upstream ``eventTimeStamp`` (or equivalent). Fields
    absent from a response stay ``None`` so a caller can preserve the cached
    value instead of overwriting it with an invented timestamp or blank.
    """

    latitude: float | None = None
    longitude: float | None = None
    location_at: datetime | None = None
    heading: str | None = None
    location_source: str | None = None


@dataclass(frozen=True)
class VehicleState:
    """Canonical, normalized snapshot of one vehicle.

    Common fields (available across powertrains where the API exposes them):
    ``odometer_km``, ``battery_voltage`` (12 V), ``doors_locked``,
    ``doors_open``, ``windows_open``, ``latitude`` / ``longitude`` /
    ``location_at``, ``online``, ``warnings`` and ``status_at``.

    Combustion / flex fields: ``fuel_level_percent``,
    ``fuel_consumption_kmpl`` (upstream ``long_fuel_consumption``; unit inferred
    as km/L until verified live).

    Electric / hybrid fields: ``battery_level_percent`` (traction battery
    state of charge), ``range_km`` / ``electric_range_km``, ``charging``,
    ``plugged_in``, ``charge_power_kw`` and
    ``charge_time_remaining_minutes``. They stay ``None`` when the vehicle/API
    does not report them.
    """

    vin: str
    captured_at: datetime
    odometer_km: float | None = None
    fuel_level_percent: float | None = None
    ethanol_level_percent: float | None = None
    fuel_consumption_kmpl: float | None = None
    battery_voltage: float | None = None
    battery_level_percent: float | None = None
    range_km: float | None = None
    electric_range_km: float | None = None
    charging: bool | None = None
    plugged_in: bool | None = None
    charge_power_kw: float | None = None
    charge_time_remaining_minutes: float | None = None
    engine_running: bool | None = None
    doors_locked: bool | None = None
    doors_open: Mapping[str, bool] = field(default_factory=dict)
    windows_open: Mapping[str, bool] = field(default_factory=dict)
    latitude: float | None = None
    longitude: float | None = None
    location_at: datetime | None = None
    online: bool | None = None
    warnings: tuple[str, ...] = ()
    status_at: datetime | None = None
    # Extended live-verified fields (2026-12-22 endpoint sweep).
    door_locks: Mapping[str, bool] = field(default_factory=dict)
    lights: Mapping[str, bool] = field(default_factory=dict)
    heading: str | None = None
    location_source: str | None = None
    clamp_state: str | None = None
    instrument_cluster_at: datetime | None = None
    online_checked_at: datetime | None = None
    online_status_code: int | None = None
    service: Mapping[str, Any] = field(default_factory=dict)
    health: Mapping[str, Any] = field(default_factory=dict)
    vehicle_details: Mapping[str, Any] = field(default_factory=dict)
    trips: Mapping[str, Any] = field(default_factory=dict)
    recalls: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.vin, str) or not self.vin.strip():
            raise StateValidationError("vin: required non-empty string")
        if not isinstance(self.captured_at, datetime):
            raise StateValidationError("captured_at: required datetime")
        if self.captured_at.tzinfo is None:
            raise StateValidationError("captured_at: timestamp must include a timezone")
        for name in _OPTIONAL_TIMESTAMPS:
            value = getattr(self, name)
            if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
                raise StateValidationError(f"{name}: timestamp must include a timezone")
        for name in _OPTIONAL_BOOLS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise StateValidationError(f"{name}: expected boolean or null")
        if isinstance(self.warnings, str) or not isinstance(self.warnings, tuple):
            raise StateValidationError("warnings: expected tuple of strings")
        if any(not isinstance(item, str) for item in self.warnings):
            raise StateValidationError("warnings: expected tuple of strings")

        for name, low, high in _OPTIONAL_NUMBERS:
            _check_range(name, getattr(self, name), low=low, high=high)

        for name, mapping in (
            ("doors_open", self.doors_open),
            ("windows_open", self.windows_open),
            ("door_locks", self.door_locks),
            ("lights", self.lights),
        ):
            if not isinstance(mapping, Mapping):
                raise StateValidationError(f"{name}: expected object of booleans")
            for key, item in mapping.items():
                if not isinstance(key, str) or not isinstance(item, bool):
                    raise StateValidationError(f"{name}.{key}: expected boolean")
        for name in ("service", "health", "vehicle_details", "trips"):
            if not isinstance(getattr(self, name), Mapping):
                raise StateValidationError(f"{name}: expected object")
        if not isinstance(self.recalls, tuple) or any(
            not isinstance(item, Mapping) for item in self.recalls
        ):
            raise StateValidationError("recalls: expected tuple of objects")
        for name in ("heading", "location_source", "clamp_state"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise StateValidationError(f"{name}: expected string or null")
        if self.online_status_code is not None and (
            not isinstance(self.online_status_code, int)
            or isinstance(self.online_status_code, bool)
        ):
            raise StateValidationError("online_status_code: expected integer or null")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VehicleState:
        """Build a state from the canonical dictionary representation.

        Numeric values may be numbers or numeric strings (blank string/null is
        treated as missing). Unknown keys are ignored so the canonical schema
        can grow without breaking older producers.
        """
        if not isinstance(data, Mapping):
            raise StateValidationError("telemetry payload must be an object")

        vin = data.get("vin")
        if not isinstance(vin, str) or not vin.strip():
            raise StateValidationError("vin: required non-empty string")
        captured_at = parse_timestamp(data.get("captured_at"))

        kwargs: dict[str, Any] = {
            "vin": vin.strip(),
            "captured_at": captured_at,
            "doors_open": _openings_map(data.get("doors_open"), "doors_open"),
            "windows_open": _openings_map(data.get("windows_open"), "windows_open"),
            "door_locks": _lock_map(data.get("door_locks"), "door_locks"),
            "lights": _lights_map(data.get("lights"), "lights"),
            "warnings": _warnings_tuple(data.get("warnings")),
            "latitude": _optional_float(data.get("latitude"), "latitude"),
            "longitude": _optional_float(data.get("longitude"), "longitude"),
            "heading": _optional_text(data.get("heading"), "heading"),
            "location_source": _optional_text(data.get("location_source"), "location_source"),
            "clamp_state": _optional_text(data.get("clamp_state"), "clamp_state"),
            "online_status_code": _optional_int(
                data.get("online_status_code"), "online_status_code"
            ),
            "service": _optional_mapping(data.get("service"), "service"),
            "health": _optional_mapping(data.get("health"), "health"),
            "vehicle_details": _optional_mapping(data.get("vehicle_details"), "vehicle_details"),
            "trips": _optional_mapping(data.get("trips"), "trips"),
            "recalls": _mappings_tuple(data.get("recalls"), "recalls"),
        }
        for name, _low, _high in _OPTIONAL_NUMBERS:
            if name in ("latitude", "longitude"):
                continue
            kwargs[name] = _optional_float(data.get(name), name)
        kwargs["doors_locked"] = (
            _optional_lock_state(data.get("doors_locked"))
            if data.get("doors_locked") is not None
            else None
        )
        for name in ("online", "charging", "plugged_in", "engine_running"):
            if name == "online":
                kwargs[name] = _optional_online(data.get(name))
            else:
                kwargs[name] = _optional_bool(data.get(name), name)
        for name in _OPTIONAL_TIMESTAMPS:
            kwargs[name] = _optional_timestamp(data.get(name), name)
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        """Return the canonical JSON-serializable dictionary."""
        result: dict[str, Any] = {
            "vin": self.vin,
            "captured_at": format_timestamp(self.captured_at),
            "odometer_km": self.odometer_km,
            "fuel_level_percent": self.fuel_level_percent,
            "ethanol_level_percent": self.ethanol_level_percent,
            "fuel_consumption_kmpl": self.fuel_consumption_kmpl,
            "battery_voltage": self.battery_voltage,
            "battery_level_percent": self.battery_level_percent,
            "range_km": self.range_km,
            "electric_range_km": self.electric_range_km,
            "charging": self.charging,
            "plugged_in": self.plugged_in,
            "charge_power_kw": self.charge_power_kw,
            "charge_time_remaining_minutes": self.charge_time_remaining_minutes,
            "engine_running": self.engine_running,
            "doors_locked": self.doors_locked,
            "doors_open": dict(self.doors_open),
            "windows_open": dict(self.windows_open),
            "latitude": self.latitude,
            "longitude": self.longitude,
            "location_at": (
                format_timestamp(self.location_at) if self.location_at is not None else None
            ),
            "online": self.online,
            "warnings": list(self.warnings),
            "status_at": (format_timestamp(self.status_at) if self.status_at is not None else None),
            "door_locks": dict(self.door_locks),
            "lights": dict(self.lights),
            "heading": self.heading,
            "location_source": self.location_source,
            "clamp_state": self.clamp_state,
            "instrument_cluster_at": (
                format_timestamp(self.instrument_cluster_at)
                if self.instrument_cluster_at is not None
                else None
            ),
            "online_checked_at": (
                format_timestamp(self.online_checked_at)
                if self.online_checked_at is not None
                else None
            ),
            "online_status_code": self.online_status_code,
            "service": dict(self.service),
            "health": dict(self.health),
            "vehicle_details": dict(self.vehicle_details),
            "trips": dict(self.trips),
            "recalls": [dict(item) for item in self.recalls],
        }
        return result

    def to_json(self) -> str:
        """Return compact, deterministic JSON suitable for a state payload."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def to_location_dict(self) -> dict[str, float] | None:
        """Return the GPS payload for a device tracker, if known."""
        if self.latitude is None or self.longitude is None:
            return None
        return {"latitude": self.latitude, "longitude": self.longitude}

    @property
    def car_on(self) -> bool | None:
        """Best-effort car-on/ignition signal for adaptive location polling.

        Live 2026-12-22 status payloads include ``clampState`` (observed
        ``OFF``); the app bytecode does not parse it, so ``ON`` is the
        documented assumption for the active value. When ``clampState`` is
        missing/unrecognized, tolerant ``engine_running`` aliases already
        mapped from status/telemetry are used as the fallback signal. Unknown/
        missing values stay ``None`` so callers default to normal (slow)
        polling instead of hammering VW.
        """
        ignition: bool | None = None
        if isinstance(self.clamp_state, str) and self.clamp_state.strip():
            normalized = self.clamp_state.strip().upper().replace("-", "_").replace(" ", "_")
            if normalized in _CLAMP_ON_VALUES:
                ignition = True
            elif normalized in _CLAMP_OFF_VALUES:
                ignition = False
        if ignition is not None:
            return ignition
        if self.engine_running is not None:
            return self.engine_running
        return None

    def with_location(
        self,
        reading: LocationReading,
        *,
        captured_at: datetime | None = None,
    ) -> VehicleState:
        """Merge a location-only reading without losing cached fields.

        Missing coordinates/timestamp/heading/source in the reading keep the
        cached values. A reading whose timestamp is older than the cached
        ``location_at`` is ignored as stale. Returns ``self`` unchanged when
        nothing new is present so adaptive polling causes no needless state
        churn.
        """
        updates: dict[str, Any] = {}
        if reading.latitude is not None and reading.longitude is not None:
            if (
                reading.location_at is not None
                and self.location_at is not None
                and reading.location_at < self.location_at
            ):
                return self
            updates["latitude"] = reading.latitude
            updates["longitude"] = reading.longitude
            if reading.location_at is not None:
                updates["location_at"] = reading.location_at
        if reading.heading is not None:
            updates["heading"] = reading.heading
        if reading.location_source is not None:
            updates["location_source"] = reading.location_source
        changes = {name: value for name, value in updates.items() if getattr(self, name) != value}
        if not changes:
            return self
        if captured_at is not None:
            changes["captured_at"] = captured_at
        return replace(self, **changes)
