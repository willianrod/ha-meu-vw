"""Command button entities for Meu VW vehicles."""

from __future__ import annotations

from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.setup import async_setup_component

from .const import DOMAIN
from .coordinator import MeuVwCoordinator
from .entity import MeuVwEntity
from .vwlib.capabilities import Powertrain
from .vwlib.client import VehicleCommand


class MeuVwCommandButton(MeuVwEntity, ButtonEntity):
    """A remote command button (honk, flash, engine start/stop)."""

    def __init__(
        self,
        coordinator: MeuVwCoordinator,
        vin: str,
        command: VehicleCommand,
        *,
        translation_key: str,
        icon: str,
    ) -> None:
        super().__init__(coordinator, vin, f"button_{translation_key}")
        self._command = command
        self._attr_translation_key = translation_key
        self._attr_icon = icon

    async def async_press(self) -> None:
        await self.coordinator.async_send_command(self.vin, self._command)


class MeuVwOpenZapayButton(MeuVwEntity, ButtonEntity):
    """Open the Zapay vehicle-debt page as a clickable persistent notification."""

    def __init__(self, coordinator: MeuVwCoordinator, vin: str, url: str) -> None:
        super().__init__(coordinator, vin, "button_open_zapay")
        self._attr_translation_key = "open_zapay"
        self._attr_icon = "mdi:open-in-new"
        self._url = url

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = super().extra_state_attributes
        attrs["url"] = self._url
        attrs["informational_only"] = True
        return attrs

    async def async_press(self) -> None:
        await async_setup_component(self.hass, "persistent_notification", {})
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "")
        if language.lower().startswith("pt"):
            message = f"Consulta de débitos veiculares no Zapay: [Abrir Zapay]({self._url})"
        else:
            message = f"Vehicle debt lookup on Zapay: [Open Zapay]({self._url})"
        persistent_notification.async_create(
            self.hass,
            message,
            title="Zapay",
            notification_id=f"ha_meu_vw_zapay_{self._vin_key}",
        )


def _command_buttons_for(snapshot) -> list[tuple[VehicleCommand, str, str]]:
    capabilities = snapshot.capabilities
    buttons: list[tuple[VehicleCommand, str, str]] = []
    if capabilities.is_supported("honk"):
        buttons.append((VehicleCommand.HONK, "honk", "mdi:bullhorn"))
    if capabilities.is_supported("flash"):
        buttons.append((VehicleCommand.FLASH, "flash", "mdi:car-light-high"))
    if capabilities.powertrain is not Powertrain.BEV:
        if capabilities.is_supported("engine_start"):
            buttons.append((VehicleCommand.ENGINE_START, "engine_start", "mdi:engine"))
        if capabilities.is_supported("engine_stop"):
            buttons.append((VehicleCommand.ENGINE_STOP, "engine_stop", "mdi:engine-off"))
    return buttons


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: MeuVwCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = []
    for vin, snapshot in (coordinator.data or {}).items():
        details = snapshot.state.vehicle_details
        url = details.get("zapay_url")
        if details.get("zapay_available") is True and isinstance(url, str) and url:
            entities.append(MeuVwOpenZapayButton(coordinator, vin, url))
    if coordinator.enable_commands:
        for vin, snapshot in (coordinator.data or {}).items():
            for command, translation_key, icon in _command_buttons_for(snapshot):
                entities.append(
                    MeuVwCommandButton(
                        coordinator,
                        vin,
                        command,
                        translation_key=translation_key,
                        icon=icon,
                    )
                )
    async_add_entities(entities)
