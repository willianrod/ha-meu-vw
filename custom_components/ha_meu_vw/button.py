"""Command button entities for Meu VW vehicles."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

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
    if not coordinator.enable_commands:
        return
    entities: list[MeuVwCommandButton] = []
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
