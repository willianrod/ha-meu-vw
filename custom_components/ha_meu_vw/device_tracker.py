"""GPS device tracker for Meu VW vehicles."""

from __future__ import annotations

from homeassistant.components.device_tracker import SourceType
from homeassistant.components.device_tracker.config_entry import TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity


class MeuVwTracker(MeuVwEntity, TrackerEntity):
    """Device tracker using the vehicle's last known lat/lon."""

    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator: MeuVwCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "device_tracker")
        self._attr_translation_key = "location"

    @property
    def available(self) -> bool:
        state = self.vehicle_state
        return (
            super().available
            and state is not None
            and state.latitude is not None
            and state.longitude is not None
        )

    @property
    def latitude(self) -> float | None:
        state = self.vehicle_state
        return None if state is None else state.latitude

    @property
    def longitude(self) -> float | None:
        state = self.vehicle_state
        return None if state is None else state.longitude

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        attrs = dict(super().extra_state_attributes)
        state = self.vehicle_state
        if state is not None:
            if state.location_at is not None:
                attrs["location_timestamp"] = state.location_at.isoformat()
            if state.heading:
                attrs["heading"] = state.heading
            if state.location_source:
                attrs["location_source"] = state.location_source
        return attrs


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[MeuVwTracker] = []
    for vin, snapshot in (coordinator.data or {}).items():
        if snapshot.capabilities.supports("location", default=True):
            entities.append(MeuVwTracker(coordinator, vin))
    async_add_entities(entities)
