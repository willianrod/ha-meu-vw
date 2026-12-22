"""Lock entity for Meu VW vehicles."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity
from .vwlib.client import VehicleCommand


class MeuVwLock(MeuVwEntity, LockEntity):
    """Central door lock exposed from the Carro Conectado lock status."""

    def __init__(self, coordinator: MeuVwCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "lock")
        self._attr_translation_key = "central_lock"

    @property
    def available(self) -> bool:
        state = self.vehicle_state
        return super().available and state is not None and state.doors_locked is not None

    @property
    def is_locked(self) -> bool | None:
        state = self.vehicle_state
        return None if state is None else state.doors_locked

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        state = self.vehicle_state
        if state is not None:
            attrs["doors_open"] = dict(state.doors_open)
            attrs["windows_open"] = dict(state.windows_open)
            if state.door_locks:
                attrs["door_locks"] = dict(state.door_locks)
            if state.clamp_state:
                attrs["clamp_state"] = state.clamp_state
        return attrs

    async def async_lock(self, **kwargs: Any) -> None:
        del kwargs
        await self.coordinator.async_send_command(self.vin, VehicleCommand.LOCK)

    async def async_unlock(self, **kwargs: Any) -> None:
        del kwargs
        await self.coordinator.async_send_command(self.vin, VehicleCommand.UNLOCK)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[MeuVwLock] = []
    for vin, snapshot in (coordinator.data or {}).items():
        if snapshot.capabilities.supports("lock_unlock", default=True):
            entities.append(MeuVwLock(coordinator, vin))
    async_add_entities(entities)
