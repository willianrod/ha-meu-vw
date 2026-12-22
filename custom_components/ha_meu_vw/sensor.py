"""Sensor entities for Meu VW vehicles."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity
from .vwlib.models import VehicleState


@dataclass(frozen=True)
class SensorDescription:
    """Declarative sensor definition driven by vehicle capabilities."""

    key: str
    field: str | None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    unit: str | None = None
    icon: str | None = None
    precision: int | None = None
    value_fn: Callable[[VehicleState], Any] | None = None
    feature: str | None = None
    default_enabled: bool = True
    only_if_electrified: bool = False


SENSOR_DESCRIPTIONS: tuple[SensorDescription, ...] = (
    SensorDescription(
        key="odometer",
        field="odometer_km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        unit="km",
        icon="mdi:counter",
        precision=1,
    ),
    SensorDescription(
        key="battery_voltage",
        field="battery_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="V",
        icon="mdi:battery-12v-outline",
        precision=1,
    ),
    SensorDescription(
        key="fuel_level",
        field="fuel_level_percent",
        state_class=SensorStateClass.MEASUREMENT,
        unit="%",
        icon="mdi:gas-station",
        precision=0,
        feature="fuel",
    ),
    SensorDescription(
        key="fuel_consumption",
        field="fuel_consumption_kmpl",
        state_class=SensorStateClass.MEASUREMENT,
        unit="km/L",
        icon="mdi:fuel",
        precision=1,
        feature="fuel",
    ),
    SensorDescription(
        key="battery_level",
        field="battery_level_percent",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        unit="%",
        icon="mdi:car-electric",
        precision=0,
        feature="electric",
    ),
    SensorDescription(
        key="range",
        field="range_km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km",
        icon="mdi:map-marker-distance",
        precision=0,
    ),
    SensorDescription(
        key="electric_range",
        field="electric_range_km",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km",
        icon="mdi:map-marker-distance",
        precision=0,
        feature="electric",
    ),
    SensorDescription(
        key="charge_power",
        field="charge_power_kw",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        unit="kW",
        icon="mdi:ev-station",
        precision=1,
        feature="charging",
    ),
    SensorDescription(
        key="charge_time_remaining",
        field="charge_time_remaining_minutes",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        unit="min",
        icon="mdi:timer-sand",
        precision=0,
        feature="charging",
    ),
    SensorDescription(
        key="warnings",
        field=None,
        icon="mdi:alert-outline",
        value_fn=lambda state: len(state.warnings),
        feature="warnings",
    ),
    SensorDescription(
        key="next_service",
        field=None,
        icon="mdi:wrench-clock",
        unit="km",
        precision=0,
        value_fn=lambda state: state.service.get("next_service_km"),
    ),
    SensorDescription(
        key="warranty",
        field=None,
        icon="mdi:shield-check",
        value_fn=lambda state: (
            state.service.get("warranty_status") or state.service.get("warranty_until")
        ),
    ),
    SensorDescription(
        key="vehicle_health",
        field=None,
        icon="mdi:heart-pulse",
        value_fn=lambda state: state.health.get("status"),
    ),
    SensorDescription(
        key="recalls",
        field=None,
        icon="mdi:alert-decagram-outline",
        value_fn=lambda state: len(state.recalls),
    ),
    SensorDescription(
        key="vehicle_details",
        field=None,
        icon="mdi:car-info",
        value_fn=lambda state: (
            state.vehicle_details.get("model_code") or state.vehicle_details.get("model_year")
        ),
    ),
    SensorDescription(
        key="clamp_state",
        field="clamp_state",
        icon="mdi:car-key",
    ),
    SensorDescription(
        key="instrument_cluster_time",
        field="instrument_cluster_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-outline",
    ),
    SensorDescription(
        key="heading",
        field="heading",
        icon="mdi:compass",
    ),
)


class MeuVwSensor(MeuVwEntity, SensorEntity):
    """One normalized telemetry sensor on a vehicle device."""

    def __init__(
        self,
        coordinator: MeuVwCoordinator,
        vin: str,
        description: SensorDescription,
    ) -> None:
        super().__init__(coordinator, vin, f"sensor_{description.key}")
        self._description = description
        self._attr_translation_key = description.key
        self._attr_device_class = description.device_class
        self._attr_state_class = description.state_class
        self._attr_native_unit_of_measurement = description.unit
        self._attr_icon = description.icon
        if description.precision is not None:
            self._attr_suggested_display_precision = description.precision

    @property
    def native_value(self) -> Any:
        state = self.vehicle_state
        if state is None:
            return None
        if self._description.value_fn is not None:
            return self._description.value_fn(state)
        if self._description.field is None:
            return None
        return getattr(state, self._description.field, None)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        state = self.vehicle_state
        if state is None:
            return attrs
        key = self._description.key
        if key == "warnings":
            attrs["warnings"] = list(state.warnings)
        elif key in ("next_service", "warranty"):
            attrs.update(state.service)
        elif key == "vehicle_health":
            attrs.update(state.health)
        elif key == "vehicle_details":
            attrs.update(state.vehicle_details)
        elif key == "recalls":
            attrs["recalls"] = [dict(item) for item in state.recalls]
        return attrs


def _should_create(description: SensorDescription, capabilities: Any) -> bool:
    if description.feature is None:
        return True
    return capabilities.supports(description.feature, default=description.default_enabled)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[MeuVwSensor] = []
    for vin, snapshot in (coordinator.data or {}).items():
        for description in SENSOR_DESCRIPTIONS:
            if description.feature == "electric" and (snapshot.capabilities.electric is not True):
                continue
            if description.feature == "charging" and (snapshot.capabilities.charging is not True):
                continue
            if _should_create(description, snapshot.capabilities):
                entities.append(MeuVwSensor(coordinator, vin, description))
    async_add_entities(entities)
