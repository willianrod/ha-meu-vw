"""Base entity for Meu VW vehicles."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL_FALLBACK
from .coordinator import MeuVwCoordinator, VehicleSnapshot
from .vwlib.capabilities import VehicleCapabilities
from .vwlib.client import VehicleInfo
from .vwlib.models import VehicleState


class MeuVwEntity(CoordinatorEntity[MeuVwCoordinator]):
    """Entity tied to one VIN on one config entry."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MeuVwCoordinator,
        vin: str,
        entity_key: str,
        name: str | None = None,
    ) -> None:
        super().__init__(coordinator)
        self.vin = vin
        self._vin_key = vin.strip().upper()
        self._entity_key = entity_key
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{self._vin_key}_{entity_key}"
        if name is not None:
            self._attr_name = name

    @property
    def snapshot(self) -> VehicleSnapshot | None:
        return self.coordinator.data.get(self.vin) if self.coordinator.data else None

    @property
    def vehicle_info(self) -> VehicleInfo | None:
        data = self.snapshot
        return data.info if data else None

    @property
    def vehicle_state(self) -> VehicleState | None:
        data = self.snapshot
        return data.state if data else None

    @property
    def capabilities(self) -> VehicleCapabilities:
        data = self.snapshot
        if data is not None:
            return data.capabilities
        return VehicleCapabilities()

    @property
    def available(self) -> bool:
        return super().available and self.snapshot is not None

    @property
    def device_info(self) -> DeviceInfo:
        info = self.vehicle_info
        vin = self.vin
        model = info.model if info and info.model else MODEL_FALLBACK
        if info and info.version_name:
            model = f"{model} {info.version_name}"
        vin_suffix = vin[-6:].upper() if len(vin) > 6 else vin.upper()
        device_name = (
            info.nickname if info and info.nickname else None
        ) or f"{model} ({vin_suffix})"
        device: DeviceInfo = {
            "identifiers": {(DOMAIN, vin.upper())},
            "manufacturer": MANUFACTURER,
            "name": device_name,
            "model": model,
            "serial_number": vin,
            "configuration_url": "https://github.com/willianrod/ha-meu-vw",
        }
        if info and info.model_year:
            device["hw_version"] = str(info.model_year)
        return device

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"vin": self.vin}
        info = self.vehicle_info
        if info:
            if info.model:
                attrs["model"] = info.model
            if info.version_name:
                attrs["version_name"] = info.version_name
            if info.license_plate:
                attrs["license_plate"] = info.license_plate
        return attrs
