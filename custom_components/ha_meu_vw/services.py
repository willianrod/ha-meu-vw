"""Domain services for Meu VW vehicles."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_VIN,
    DOMAIN,
    SERVICE_ENGINE_START,
    SERVICE_ENGINE_STOP,
    SERVICE_FLASH,
    SERVICE_HONK,
    SERVICE_LOCK,
    SERVICE_REFRESH,
    SERVICE_UNLOCK,
)
from .coordinator import MeuVwCoordinator
from .vwlib.client import VehicleCommand

LOGGER = logging.getLogger(__name__)

ATTR_ENTITY_ID = "entity_id"
ATTR_SPIN = "spin"

COMMAND_SERVICES: dict[str, VehicleCommand] = {
    SERVICE_LOCK: VehicleCommand.LOCK,
    SERVICE_UNLOCK: VehicleCommand.UNLOCK,
    SERVICE_HONK: VehicleCommand.HONK,
    SERVICE_FLASH: VehicleCommand.FLASH,
    SERVICE_ENGINE_START: VehicleCommand.ENGINE_START,
    SERVICE_ENGINE_STOP: VehicleCommand.ENGINE_STOP,
}

_COMMAND_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_VIN): cv.string,
        vol.Optional(ATTR_ENTITY_ID): vol.Any(cv.entity_id, vol.All(list, [cv.entity_id])),
        vol.Optional(ATTR_SPIN): cv.string,
    }
)


def _coordinators(hass: HomeAssistant) -> list[MeuVwCoordinator]:
    return list((hass.data.get(DOMAIN) or {}).values())


def _entity_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Iterable):
        return [str(item) for item in value]
    return []


def _resolve_targets(hass: HomeAssistant, call: ServiceCall) -> list[tuple[MeuVwCoordinator, str]]:
    coordinators = _coordinators(hass)
    if not coordinators:
        raise HomeAssistantError("No Meu VW config entries are loaded")

    vin = call.data.get(ATTR_VIN)
    entity_ids = _entity_ids(call.data.get(ATTR_ENTITY_ID))

    if vin:
        wanted = str(vin).strip().upper()
        targets = []
        for coordinator in coordinators:
            for existing in coordinator.data or {}:
                if existing.upper() == wanted:
                    targets.append((coordinator, existing))
        if not targets:
            raise HomeAssistantError(f"Unknown Meu VW VIN: {vin}")
        return targets

    if entity_ids:
        targets = []
        seen: set[tuple[str, str]] = set()
        for entity_id in entity_ids:
            state = hass.states.get(entity_id)
            entity_vin = state.attributes.get(ATTR_VIN) if state else None
            if not entity_vin:
                raise HomeAssistantError(
                    f"Entity {entity_id} is not a Meu VW vehicle entity with a VIN"
                )
            for coordinator in coordinators:
                for existing in coordinator.data or {}:
                    if existing.upper() == str(entity_vin).upper():
                        key = (coordinator.entry.entry_id, existing)
                        if key not in seen:
                            seen.add(key)
                            targets.append((coordinator, existing))
            if not any(str(t[1]).upper() == str(entity_vin).upper() for t in targets):
                raise HomeAssistantError(f"Unknown Meu VW VIN for entity {entity_id}")
        return targets

    all_targets: list[tuple[MeuVwCoordinator, str]] = []
    for coordinator in coordinators:
        for existing in coordinator.data or {}:
            all_targets.append((coordinator, existing))
    if len(all_targets) == 1:
        return all_targets
    if not all_targets:
        raise HomeAssistantError("No Meu VW vehicles are available yet")
    raise HomeAssistantError(
        "Multiple Meu VW vehicles are loaded; pass vin or entity_id to choose one"
    )


async def async_register_services(hass: HomeAssistant) -> None:
    """Register integration services once (idempotent)."""
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    def _make_command_handler(command: VehicleCommand):
        async def handler(call: ServiceCall) -> None:
            targets = _resolve_targets(hass, call)
            spin = call.data.get(ATTR_SPIN)
            for coordinator, vin in targets:
                await coordinator.async_send_command(vin, command, spin=spin)

        return handler

    for service, command in COMMAND_SERVICES.items():
        hass.services.async_register(
            DOMAIN,
            service,
            _make_command_handler(command),
            schema=_COMMAND_SCHEMA,
        )

    async def refresh_handler(call: ServiceCall) -> None:
        if not call.data:
            coordinators = _coordinators(hass)
            if not coordinators:
                raise HomeAssistantError("No Meu VW config entries are loaded")
        else:
            targets = _resolve_targets(hass, call)
            coordinators = []
            for coordinator, _vin in targets:
                if coordinator not in coordinators:
                    coordinators.append(coordinator)
        for coordinator in coordinators:
            await coordinator.async_request_full_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_REFRESH,
        refresh_handler,
        schema=_COMMAND_SCHEMA,
    )
