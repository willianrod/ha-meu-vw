"""Binary sensor entities for Meu VW vehicles."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity
from .vwlib.capabilities import Powertrain
from .vwlib.models import VehicleState

_KEY_LABELS: dict[str, str] = {
    "frontLeft": "Front left",
    "frontRight": "Front right",
    "rearLeft": "Rear left",
    "rearRight": "Rear right",
    "trunk": "Trunk",
    "tailgate": "Tailgate",
    "hood": "Hood",
    "bonnet": "Bonnet",
    "sunRoof": "Sunroof",
    "sunroof": "Sunroof",
    "left": "Left",
    "right": "Right",
    "rear": "Rear",
}


def _humanize_key(key: str) -> str:
    if key in _KEY_LABELS:
        return _KEY_LABELS[key]
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).replace("_", " ").split()
    return " ".join(part.capitalize() for part in parts) or key


def _snake(key: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "opening"


class MeuVwBinarySensor(MeuVwEntity, BinarySensorEntity):
    """Binary sensor for an aggregate, opening or vehicle flag."""

    def __init__(
        self,
        coordinator: MeuVwCoordinator,
        vin: str,
        entity_key: str,
        *,
        name: str | None = None,
        translation_key: str | None = None,
        device_class: BinarySensorDeviceClass | None = None,
        icon: str | None = None,
        value_fn: Callable[[VehicleState], bool | None],
    ) -> None:
        super().__init__(coordinator, vin, entity_key, name=name)
        if translation_key is not None:
            self._attr_translation_key = translation_key
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._value_fn = value_fn

    @property
    def is_on(self) -> bool | None:
        state = self.vehicle_state
        if state is None:
            return None
        return self._value_fn(state)


def _any_open(mapping: Any) -> bool | None:
    if not mapping:
        return None
    return any(bool(value) for value in mapping.values())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[MeuVwBinarySensor] = []

    for vin, snapshot in (coordinator.data or {}).items():
        capabilities = snapshot.capabilities
        state = snapshot.state

        entities.append(
            MeuVwBinarySensor(
                coordinator,
                vin,
                "binary_doors_open",
                translation_key="doors_open",
                device_class=BinarySensorDeviceClass.OPENING,
                value_fn=lambda s: _any_open(s.doors_open),
            )
        )
        entities.append(
            MeuVwBinarySensor(
                coordinator,
                vin,
                "binary_windows_open",
                translation_key="windows_open",
                device_class=BinarySensorDeviceClass.OPENING,
                value_fn=lambda s: _any_open(s.windows_open),
            )
        )

        # Per-door and per-window entities driven by whatever keys the API
        # returned for this model (e.g. sunRoof, trunk, tailgate, hood).
        for key in sorted(state.doors_open):
            slug = _snake(key)
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    f"door_{slug}",
                    name=f"{_humanize_key(key)} door",
                    device_class=BinarySensorDeviceClass.DOOR,
                    value_fn=lambda s, k=key: s.doors_open.get(k),
                )
            )
        for key in sorted(state.windows_open):
            slug = _snake(key)
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    f"window_{slug}",
                    name=f"{_humanize_key(key)} window",
                    device_class=BinarySensorDeviceClass.WINDOW,
                    value_fn=lambda s, k=key: s.windows_open.get(k),
                )
            )

        if capabilities.supports("online", default=True):
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    "binary_online",
                    translation_key="online",
                    device_class=BinarySensorDeviceClass.CONNECTIVITY,
                    value_fn=lambda s: s.online,
                )
            )

        if capabilities.charging is True:
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    "binary_charging",
                    translation_key="charging",
                    device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
                    value_fn=lambda s: s.charging,
                )
            )
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    "binary_plugged_in",
                    translation_key="plugged_in",
                    device_class=BinarySensorDeviceClass.PLUG,
                    value_fn=lambda s: s.plugged_in,
                )
            )

        # Engine running is meaningful for combustion/hybrid (and unknown)
        # vehicles; a BEV has no combustion engine.
        if capabilities.powertrain is not Powertrain.BEV:
            entities.append(
                MeuVwBinarySensor(
                    coordinator,
                    vin,
                    "binary_engine_running",
                    translation_key="engine_running",
                    device_class=BinarySensorDeviceClass.RUNNING,
                    value_fn=lambda s: s.engine_running,
                )
            )

    async_add_entities(entities)
