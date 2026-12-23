"""Sensor entities for Meu VW vehicles."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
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
from .vwlib.models import StateValidationError, VehicleState, parse_timestamp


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


def _service_plan_description(state: VehicleState) -> str | None:
    plan = state.service.get("plan")
    if not isinstance(plan, Mapping):
        return None
    description = plan.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()
    return None


def _service_dealer_name(state: VehicleState) -> str | None:
    dealer = state.service.get("dealer")
    if not isinstance(dealer, Mapping):
        return None
    for key in ("name", "full_name"):
        value = dealer.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _trip_mapping(state: VehicleState, key: str) -> Mapping[str, Any]:
    trips = state.trips
    if not isinstance(trips, Mapping):
        return {}
    value = trips.get(key)
    return value if isinstance(value, Mapping) else {}


def _trip_summary_value(state: VehicleState, key: str) -> Any:
    return _trip_mapping(state, "summary").get(key)


def _trip_last_value(state: VehicleState, key: str) -> Any:
    return _trip_mapping(state, "last_trip").get(key)


def _trip_last_timestamp(state: VehicleState, key: str) -> datetime | None:
    value = _trip_last_value(state, key)
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return parse_timestamp(value)
        except StateValidationError:
            return None
    return None


def _attr_plan(state: VehicleState) -> str | None:
    return _service_plan_description(state)


def _attr_dealer(state: VehicleState) -> str | None:
    return _service_dealer_name(state)


def _attr_trip(state: VehicleState, key: str) -> Any:
    return _trip_summary_value(state, key)


def _attr_last_trip(state: VehicleState, key: str) -> Any:
    return _trip_last_value(state, key)


def _attr_last_trip_ts(state: VehicleState, key: str) -> datetime | None:
    return _trip_last_timestamp(state, key)


def _zapay_value(state: VehicleState) -> str | None:
    if state.vehicle_details.get("zapay_available") is True:
        url = state.vehicle_details.get("zapay_url")
        if isinstance(url, str) and url:
            return url
    return None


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
        key="ethanol_level",
        field="ethanol_level_percent",
        state_class=SensorStateClass.MEASUREMENT,
        unit="%",
        icon="mdi:leaf",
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
        key="service_plan",
        field=None,
        icon="mdi:clipboard-text-outline",
        value_fn=_attr_plan,
    ),
    SensorDescription(
        key="service_dealer",
        field=None,
        icon="mdi:storefront-outline",
        value_fn=_attr_dealer,
    ),
    SensorDescription(
        key="trip_distance_month",
        field=None,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km",
        icon="mdi:road-variant",
        precision=1,
        value_fn=lambda state: _attr_trip(state, "distance_km"),
    ),
    SensorDescription(
        key="trip_count_month",
        field=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:counter",
        value_fn=lambda state: _attr_trip(state, "trip_count"),
    ),
    SensorDescription(
        key="trip_avg_fuel_economy",
        field=None,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km/L",
        icon="mdi:fuel",
        precision=1,
        feature="fuel",
        value_fn=lambda state: _attr_trip(state, "avg_fuel_economy_kmpl"),
    ),
    SensorDescription(
        key="trip_avg_speed",
        field=None,
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km/h",
        icon="mdi:speedometer",
        precision=1,
        value_fn=lambda state: _attr_trip(state, "avg_speed_kmh"),
    ),
    SensorDescription(
        key="last_trip_distance",
        field=None,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km",
        icon="mdi:car-arrow",
        precision=1,
        value_fn=lambda state: _attr_last_trip(state, "distance_km"),
    ),
    SensorDescription(
        key="last_trip_fuel_economy",
        field=None,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km/L",
        icon="mdi:fuel",
        precision=1,
        feature="fuel",
        value_fn=lambda state: _attr_last_trip(state, "fuel_economy_kmpl"),
    ),
    SensorDescription(
        key="last_trip_avg_speed",
        field=None,
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        unit="km/h",
        icon="mdi:speedometer",
        precision=1,
        value_fn=lambda state: _attr_last_trip(state, "avg_speed_kmh"),
    ),
    SensorDescription(
        key="last_trip_stops",
        field=None,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:map-marker-path",
        value_fn=lambda state: _attr_last_trip(state, "stops"),
    ),
    SensorDescription(
        key="last_trip_start",
        field=None,
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-start",
        value_fn=lambda state: _attr_last_trip_ts(state, "start"),
    ),
    SensorDescription(
        key="last_trip_end",
        field=None,
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:clock-end",
        value_fn=lambda state: _attr_last_trip_ts(state, "end"),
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
        key="zapay",
        field=None,
        icon="mdi:receipt-text-outline",
        value_fn=_zapay_value,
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
        elif key == "service_plan":
            attrs.update(state.service)
            attrs.setdefault("plan", {})
            attrs.setdefault("offers", [])
            attrs.setdefault("dealer", {})
            attrs.setdefault("seals", {})
            attrs.setdefault("scheduled", {"scheduled": False})
            attrs.setdefault("recalls", [])
            attrs.setdefault("recall_count", 0)
            attrs.setdefault("has_recall", False)
            attrs.setdefault("recall_scheduled", False)
        elif key == "service_dealer":
            dealer = state.service.get("dealer")
            if isinstance(dealer, Mapping):
                dealer_attrs = dict(dealer)
                attrs["dealer"] = dealer_attrs
                attrs.update(dealer_attrs)
            else:
                attrs.setdefault("dealer", {})
        elif key == "trip_distance_month":
            attrs["trips"] = dict(state.trips)
        elif key == "vehicle_health":
            attrs.update(state.health)
        elif key == "vehicle_details":
            attrs.update(state.vehicle_details)
        elif key == "zapay":
            attrs["available"] = state.vehicle_details.get("zapay_available") is True
            attrs["informational_only"] = True
            attrs["note"] = (
                "Link only: Meu VW opens the Zapay website for vehicle-debt lookup; "
                "no automatic debt polling."
            )
            url = state.vehicle_details.get("zapay_url")
            if isinstance(url, str) and url:
                attrs["url"] = url
        elif key == "recalls":
            attrs["recalls"] = [dict(item) for item in state.recalls]
            attrs["recall_count"] = len(state.recalls)
            attrs["has_recall"] = bool(state.recalls)
            attrs["recall_scheduled"] = bool(state.service.get("recall_scheduled", False))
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
