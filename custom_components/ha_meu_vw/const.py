"""Constants for the Meu VW (ha_meu_vw) integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "ha_meu_vw"
NAME = "Meu VW"
MANUFACTURER = "Volkswagen"
MODEL_FALLBACK = "Meu VW vehicle"

CONF_MOCK = "mock"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_SESSION_TOKEN = "session_token"
CONF_REGION = "region"
CONF_VIN = "vin"
CONF_VINS = "vins"
CONF_POLL_INTERVAL = "poll_interval"
CONF_ENABLE_LOCATION_TRACKING = "enable_location_tracking"
CONF_LOCATION_POLL_INTERVAL = "location_poll_interval"
CONF_LOCATION_GRACE_PERIOD = "location_grace_period"
CONF_ENABLE_COMMANDS = "enable_commands"
CONF_ENABLE_TRIPS = "enable_trips"
CONF_CLIENT_SECRET = "client_secret"
CONF_SPIN = "spin"
CONF_SESSION = "session"

DEFAULT_REGION = "BR"
DEFAULT_POLL_INTERVAL = 300
MIN_POLL_INTERVAL = 60
MAX_POLL_INTERVAL = 3600
DEFAULT_SCAN_INTERVAL = timedelta(seconds=DEFAULT_POLL_INTERVAL)

DEFAULT_ENABLE_LOCATION_TRACKING = True
DEFAULT_LOCATION_POLL_INTERVAL = 30
MIN_LOCATION_POLL_INTERVAL = 15
MAX_LOCATION_POLL_INTERVAL = 300
DEFAULT_LOCATION_GRACE_PERIOD = 120
MIN_LOCATION_GRACE_PERIOD = 0
MAX_LOCATION_GRACE_PERIOD = 900

PLATFORMS: list[str] = [
    "sensor",
    "binary_sensor",
    "lock",
    "device_tracker",
    "button",
    "image",
]

ATTR_VIN = "vin"

# Service names (also used as button/command names).
SERVICE_LOCK = "lock"
SERVICE_UNLOCK = "unlock"
SERVICE_HONK = "honk"
SERVICE_FLASH = "flash"
SERVICE_ENGINE_START = "engine_start"
SERVICE_ENGINE_STOP = "engine_stop"
SERVICE_REFRESH = "refresh"
