"""Diagnostics support for Meu VW."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_SESSION,
    CONF_SESSION_TOKEN,
    CONF_SPIN,
    CONF_USERNAME,
    DOMAIN,
)

REDACT_KEYS = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_SESSION_TOKEN,
    CONF_CLIENT_SECRET,
    CONF_SPIN,
    CONF_SESSION,
    "access_token",
    "refresh_token",
    "id_token",
    "token",
    "password",
    "spin",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return redacted config entry and coordinator diagnostics."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    return {
        "entry": {
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), REDACT_KEYS),
            "options": async_redact_data(dict(entry.options), REDACT_KEYS),
        },
        "coordinator": coordinator.diagnostics_data(),
    }
