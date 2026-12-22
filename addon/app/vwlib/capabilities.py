"""Model-agnostic vehicle capability and powertrain detection.

The Meu VW API is shared by many Volkswagen vehicles (ICE, flex, TSI/GTI,
SUVs, pickups and BEV/PHEV where the app exposes them). Rather than hardcoding
one model, capabilities are derived from what the API returns:

* explicit capability/privilege flags (``capabilityStatus`` style values),
* vehicle model/version metadata when present,
* powertrain-specific telemetry/status fields (fuel vs. traction battery /
  charging data).

Every capability is tri-state: ``True`` (supported), ``False`` (explicitly
unsupported) or ``None`` (unknown). Callers should use :meth:`supports` for
benign features (unknown falls back to enabled) and
:meth:`requires_explicit_support` for potentially disruptive commands. This
gives unknown/legacy models a graceful fallback instead of crashing or hiding
all telemetry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Powertrain(StrEnum):
    """Coarse powertrain classification used to pick capability defaults."""

    ICE = "ice"
    FLEX = "flex"
    BEV = "bev"
    PHEV = "phev"
    UNKNOWN = "unknown"


_TRUE_VALUES = {
    "true",
    "1",
    "yes",
    "on",
    "enabled",
    "active",
    "available",
    "capability_available",
    "capabilityavailable",
    "supported",
    "ok",
}
_FALSE_VALUES = {
    "false",
    "0",
    "no",
    "off",
    "disabled",
    "inactive",
    "unavailable",
    "not_available",
    "notavailable",
    "not_available_for_vehicle",
    "not_enabled",
    "notsupported",
    "unsupported",
    "none",
    "no_capability",
}


def _parse_flag_value(value: Any) -> bool | None:
    """Interpret a capability flag value, returning None when inconclusive."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower().replace("-", "_").replace(" ", "_")
        if not text:
            return None
        if text in _TRUE_VALUES:
            return True
        if text in _FALSE_VALUES:
            return False
        if "not_available" in text or "unavailable" in text or "disabled" in text:
            return False
        if "available" in text or "enabled" in text:
            return True
    return None


def _normalize_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


_FLAG_VALUE_KEYS = (
    "capabilitystatus",
    "capability",
    "status",
    "enabled",
    "available",
    "value",
    "supported",
    "active",
)


def _flag_from_mapping(mapping: Mapping[str, Any]) -> bool | None:
    for key, value in mapping.items():
        normalized = _normalize_key(str(key))
        if normalized in _FLAG_VALUE_KEYS:
            parsed = _parse_flag_value(value)
            if parsed is not None:
                return parsed
    return None


def _find_flag(payload: Any, aliases: tuple[str, ...]) -> bool | None:
    """Search nested payloads for a capability flag matching *aliases*.

    Returns the first conclusive boolean found (depth-first). Mappings under a
    matching key are also checked for common value keys such as
    ``capabilityStatus``.
    """
    targets = {_normalize_key(alias) for alias in aliases}

    def walk(node: Any, depth: int = 0) -> bool | None:
        if depth > 12:
            return None
        if isinstance(node, Mapping):
            for key, value in node.items():
                normalized = _normalize_key(str(key))
                if normalized in targets:
                    parsed = _parse_flag_value(value)
                    if parsed is not None:
                        return parsed
                    if isinstance(value, Mapping):
                        parsed = _flag_from_mapping(value)
                        if parsed is not None:
                            return parsed
                if isinstance(value, (Mapping, list)):
                    parsed = walk(value, depth + 1)
                    if parsed is not None:
                        return parsed
        elif isinstance(node, list):
            for item in node:
                parsed = walk(item, depth + 1)
                if parsed is not None:
                    return parsed
        return None

    return walk(payload)


_POWERTRAIN_KEYS = (
    "fueltype",
    "fuel",
    "enginetype",
    "engine",
    "energytype",
    "powertrain",
    "propulsion",
    "propulsiontype",
    "tractiontype",
    "motortype",
    "vehicletype",
    "combustiontype",
    "eletrictype",
    "electrictype",
)


def _find_powertrain_values(payload: Any) -> list[str]:
    """Collect string values of explicit powertrain/fuel-type fields."""
    found: list[str] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                normalized = _normalize_key(str(key))
                if normalized in _POWERTRAIN_KEYS:
                    if isinstance(value, str) and value.strip():
                        found.append(value.strip())
                    elif isinstance(value, Mapping):
                        for nested_key in ("name", "value", "description", "type"):
                            nested = value.get(nested_key)
                            if isinstance(nested, str) and nested.strip():
                                found.append(nested.strip())
                if isinstance(value, (Mapping, list)):
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(payload)
    return found


def _powertrain_from_text(text: str) -> Powertrain | None:
    lowered = text.lower()
    if re.search(r"\bphev\b|plug[- ]?in|h[ií]brido|hybrid|\bgte\b|\be-?hybrid\b", lowered):
        return Powertrain.PHEV
    if re.search(
        r"\bbev\b|\belectric\b|\bel[eé]tric|\b100%\s*el|\bid\.\s?(?:3|4|5|6|7|buzz)\b|\be-?golf\b|\be-?up\b",
        lowered,
    ):
        return Powertrain.BEV
    if re.search(r"\bflex\b|total\s*flex", lowered):
        return Powertrain.FLEX
    if re.search(
        r"\btsi\b|\bgti\b|\bice\b|gasoline|gasolina|diesel|combustion|combust",
        lowered,
    ):
        return Powertrain.ICE
    return None


def _powertrain_from_model(text: str) -> Powertrain | None:
    """Fallback classification from model/version/nickname text."""
    if not text:
        return None
    classified = _powertrain_from_text(text)
    if classified is not None:
        return classified
    # Known combustion model families sold in Brazil. This only drives defaults
    # (fuel telemetry vs. EV); capability flags and payload data still win.
    if re.search(
        r"\bnivus\b|\bpolo\b|\bvirtus\b|\bt-?cross\b|\btaos\b|\bsaveiro\b|\bamarok\b|"
        r"\bgol\b|\bvoyage\b|\bfox\b|\bspace\w*\b|\bup!\b|\bjetta\b|\btiguan\b|"
        r"\bpassat\b|\bgolf\b|\btsi\b|\bgti\b",
        text.lower(),
    ):
        return Powertrain.ICE
    return None


def _has_any_key(payload: Any, keys: tuple[str, ...]) -> bool:
    normalized_targets = {_normalize_key(key) for key in keys}

    def walk(node: Any, depth: int = 0) -> bool:
        if depth > 12:
            return False
        if isinstance(node, Mapping):
            for key, value in node.items():
                if (
                    _normalize_key(str(key)) in normalized_targets
                    and value is not None
                    and value != ""
                ):
                    return True
                if isinstance(value, (Mapping, list)) and walk(value, depth + 1):
                    return True
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (Mapping, list)) and walk(item, depth + 1):
                    return True
        return False

    return walk(payload)


_FUEL_KEYS = ("fuellevel", "fuel_level", "fuelllevel", "fuelpercent", "fuelLevelPercent")
_EV_KEYS = (
    "soc",
    "batterylevel",
    "battery_level",
    "stateofcharge",
    "state_of_charge",
    "highvoltagebattery",
    "high_voltage_battery",
    "tractionbattery",
    "chargingstatus",
    "charging_status",
    "chargingstate",
    "charging_state",
    "charger",
    "plugstatus",
    "plug_status",
    "pluggedin",
    "plugged_in",
    "electricrange",
    "electric_range",
    "remainingrange",
    "batterypercentage",
    "battery_percentage",
)


_CHARGING_KEYS = (
    "charging",
    "ischarging",
    "chargingstatus",
    "charging_status",
    "chargingstate",
    "charging_state",
    "chargestate",
    "pluggedin",
    "plugged_in",
    "plugconnected",
    "plug_status",
    "plugstatus",
    "chargingplugconnected",
    "plugged",
    "chargepower",
    "chargingpower",
    "chargepowerkw",
    "chargingpowerkw",
    "chargerate",
    "chargetimeremaining",
    "chargingtimeremaining",
    "remainingchargingtime",
    "timetofullcharge",
)


def _texts_from_payload(payload: Any, keys: tuple[str, ...]) -> list[str]:
    targets = {_normalize_key(key) for key in keys}
    results: list[str] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                if _normalize_key(str(key)) in targets and isinstance(value, str):
                    if value.strip():
                        results.append(value.strip())
                elif isinstance(value, (Mapping, list)):
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (Mapping, list)):
                    walk(item, depth + 1)

    walk(payload)
    return results


def _telemetry_active(config_payload: Any) -> bool | None:
    if not isinstance(config_payload, Mapping):
        return None
    telemetry = config_payload.get("telemetry")
    if not isinstance(telemetry, Mapping):
        return None
    if "status" not in telemetry:
        return None
    status = telemetry.get("status")
    if status in (1, "1", True, "active", "ACTIVE"):
        return True
    if status in (0, "0", False, "inactive", "INACTIVE", None):
        return False
    return None


@dataclass(frozen=True)
class VehicleCapabilities:
    """Tri-state feature support for one vehicle.

    ``True`` = supported, ``False`` = explicitly unsupported, ``None`` =
    unknown (fall back gracefully).
    """

    powertrain: Powertrain = Powertrain.UNKNOWN
    lock_unlock: bool | None = None
    honk: bool | None = None
    flash: bool | None = None
    engine_start: bool | None = None
    engine_stop: bool | None = None
    telemetry: bool | None = None
    fuel: bool | None = None
    electric: bool | None = None
    charging: bool | None = None
    location: bool | None = None
    online: bool | None = None
    warnings: bool | None = None
    flags: Mapping[str, bool] = field(default_factory=dict)

    def supports(self, feature: str, *, default: bool = True) -> bool:
        """Return whether a benign feature/entity should be exposed.

        Unknown (``None``) returns *default* (True by default) so unknown
        models still get the baseline telemetry UI.
        """
        value = getattr(self, feature, None)
        if value is None:
            return default
        return bool(value)

    def is_supported(self, feature: str) -> bool:
        """Return True only when support is explicitly confirmed."""
        return getattr(self, feature, None) is True

    @property
    def is_combustion(self) -> bool:
        return self.powertrain in (Powertrain.ICE, Powertrain.FLEX)

    @property
    def is_electrified(self) -> bool:
        return self.powertrain in (Powertrain.BEV, Powertrain.PHEV)

    def to_dict(self) -> dict[str, Any]:
        return {
            "powertrain": self.powertrain.value,
            "lock_unlock": self.lock_unlock,
            "honk": self.honk,
            "flash": self.flash,
            "engine_start": self.engine_start,
            "engine_stop": self.engine_stop,
            "telemetry": self.telemetry,
            "fuel": self.fuel,
            "electric": self.electric,
            "charging": self.charging,
            "location": self.location,
            "online": self.online,
            "warnings": self.warnings,
            "flags": dict(self.flags),
        }


def derive_capabilities(
    *,
    info_payload: Mapping[str, Any] | None = None,
    config_payload: Mapping[str, Any] | None = None,
    status_data: Mapping[str, Any] | None = None,
    telemetry_data: Mapping[str, Any] | None = None,
    model_text: str = "",
) -> VehicleCapabilities:
    """Derive vehicle capabilities from raw API payloads.

    Never raises on missing/unknown shapes; anything not found stays ``None``
    or ``Powertrain.UNKNOWN``.
    """
    sources = [payload for payload in (info_payload, config_payload) if payload]

    def find(aliases: tuple[str, ...]) -> bool | None:
        for source in sources:
            found = _find_flag(source, aliases)
            if found is not None:
                return found
        return None

    lock_unlock = find(
        (
            "lockAndUnlockALL",
            "lockAndUnlock",
            "lockunlock",
            "remoteLockUnlock",
            "remoteLock",
            "doorLock",
            "lockUnlock",
            "lock",
        )
    )
    # shared honkflash capability or individual flags
    honkflash = find(
        (
            "honkAndFlashALL",
            "honkAndFlash",
            "honkflash",
            "honkFlash",
            "remoteHonkFlash",
            "jingle",
            "remoteJingle",
            "honkandflash",
        )
    )
    honk = find(("honk", "remoteHonk", "honkOnly"))
    if honk is None:
        honk = honkflash
    flash = find(("flash", "flashlights", "flashLights", "remoteFlash", "lights"))
    if flash is None:
        flash = honkflash

    engine_start = find(
        (
            "remoteStartALL",
            "remoteStartAll",
            "remoteStart",
            "engineStart",
            "remoteEngineStart",
            "startEngine",
            "onTurnOn",
        )
    )
    engine_stop = find(
        (
            "remoteStopALL",
            "remoteStopAll",
            "remoteStop",
            "engineStop",
            "remoteEngineStop",
            "stopEngine",
            "onTurnOff",
        )
    )
    if engine_stop is None:
        engine_stop = engine_start

    telemetry = _telemetry_active(config_payload)
    if telemetry is None and telemetry_data:
        telemetry = True

    # --- powertrain detection -------------------------------------------------
    powertrain: Powertrain | None = None
    texts = _find_powertrain_values(info_payload) + _find_powertrain_values(config_payload)
    if status_data or telemetry_data:
        texts += _find_powertrain_values(status_data) + _find_powertrain_values(telemetry_data)
    for text in texts:
        powertrain = _powertrain_from_text(text)
        if powertrain is not None:
            break

    if powertrain is None:
        model_texts = _texts_from_payload(
            info_payload,
            ("vehicleModel", "model", "vehicleVersionName", "version", "nickname", "engine"),
        )
        if model_text:
            model_texts.append(model_text)
        # Explicit powertrain markers (e.g. version "eHybrid", "GTE", "Flex",
        # "ID.4") win over generic model-family matching ("Tiguan").
        for text in model_texts:
            candidate = _powertrain_from_text(text)
            if candidate is not None:
                powertrain = candidate
                break
        if powertrain is None:
            for text in model_texts:
                candidate = _powertrain_from_model(text)
                if candidate is not None:
                    powertrain = candidate
                    break

    fuel_data = _has_any_key(telemetry_data, _FUEL_KEYS) or _has_any_key(status_data, _FUEL_KEYS)
    ev_data = _has_any_key(telemetry_data, _EV_KEYS) or _has_any_key(status_data, _EV_KEYS)

    is_electric = find(
        (
            "isElectric",
            "isElectricVehicle",
            "electricVehicle",
            "isElectricWithoutDsp",
        )
    )
    # ``config.vehicle.isElectric`` (and the sobConfig fallback marker) is the
    # only powertrain discriminator the app reads directly. Trust it over
    # model-name heuristics; a PHEV is still detected from explicit eHybrid/GTE
    # markers above.
    if is_electric is True and powertrain is not Powertrain.PHEV:
        powertrain = Powertrain.BEV

    if powertrain is None:
        if ev_data and fuel_data:
            powertrain = Powertrain.PHEV
        elif ev_data:
            powertrain = Powertrain.BEV
        elif fuel_data:
            powertrain = Powertrain.ICE
        else:
            powertrain = Powertrain.UNKNOWN

    # --- data-derived feature defaults ---------------------------------------
    charging_data = _has_any_key(telemetry_data, _CHARGING_KEYS) or _has_any_key(
        status_data, _CHARGING_KEYS
    )
    explicit_charging_flag = find(
        ("charging", "remoteCharging", "charge", "chargeManagement", "electricCharging")
    )
    if powertrain is Powertrain.BEV:
        fuel: bool | None = False
        electric: bool | None = True
        charging: bool | None = (
            explicit_charging_flag
            if explicit_charging_flag is not None
            else (True if charging_data else None)
        )
    elif powertrain is Powertrain.PHEV:
        fuel = True
        electric = True
        charging = (
            explicit_charging_flag
            if explicit_charging_flag is not None
            else (True if charging_data else None)
        )
    elif powertrain in (Powertrain.ICE, Powertrain.FLEX):
        fuel = True
        electric = False
        charging = False
    else:
        fuel = True if fuel_data else None
        electric = True if ev_data else None
        charging = (
            explicit_charging_flag
            if explicit_charging_flag is not None
            else (True if charging_data else None)
        )

    # Master gates from the app's own capability logic:
    #   modules.carnet=false / carnet missing => no Carnet remote commands.
    #   vehicle.hasCarnet=false / vehicle.hasVwPlay=false => corresponding
    #   features are unavailable.
    modules = config_payload.get("modules") if isinstance(config_payload, Mapping) else None
    vehicle = config_payload.get("vehicle") if isinstance(config_payload, Mapping) else None
    carnet = config_payload.get("carnet") if isinstance(config_payload, Mapping) else None
    carnet_gate = True
    if isinstance(modules, Mapping) and modules.get("carnet") is False:
        carnet_gate = False
    if isinstance(vehicle, Mapping) and vehicle.get("hasCarnet") is False:
        carnet_gate = False
    if (
        config_payload is not None
        and carnet is None
        and isinstance(modules, Mapping)
        and modules.get("carnet") is not True
    ):
        carnet_gate = False
    if not carnet_gate:
        lock_unlock = False
        honk = False
        flash = False
        engine_start = False
        engine_stop = False
    if isinstance(modules, Mapping) and (
        modules.get("telemetry") is False or modules.get("vwplay") is False
    ):
        telemetry = False
    if isinstance(vehicle, Mapping) and vehicle.get("hasVwPlay") is False:
        telemetry = False

    # Explicit capability flags win over model-derived defaults.
    explicit_charging = find(
        ("charging", "remoteCharging", "charge", "chargeManagement", "electricCharging")
    )
    if explicit_charging is not None:
        charging = explicit_charging

    if lock_unlock is None and config_payload:
        modules = config_payload.get("modules")
        if isinstance(modules, Mapping) and modules.get("carnet") is False:
            lock_unlock = False
        elif "carnet" in config_payload or modules:
            lock_unlock = None  # unknown: keep graceful fallback

    flags: dict[str, bool] = {}
    for name, value in (
        ("lock_unlock", lock_unlock),
        ("honk", honk),
        ("flash", flash),
        ("engine_start", engine_start),
        ("engine_stop", engine_stop),
        ("telemetry", telemetry),
        ("fuel", fuel),
        ("electric", electric),
        ("charging", charging),
    ):
        if value is not None:
            flags[name] = value

    return VehicleCapabilities(
        powertrain=powertrain,
        lock_unlock=lock_unlock,
        honk=honk,
        flash=flash,
        engine_start=engine_start,
        engine_stop=engine_stop,
        telemetry=telemetry,
        fuel=fuel,
        electric=electric,
        charging=charging,
        flags=flags,
    )
