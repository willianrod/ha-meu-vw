"""Configuration loading and validation for the Meu VW add-on.

In a Home Assistant add-on the Supervisor writes the user's options to
``/data/options.json``. Standalone Docker runs configure the same options via
environment variables (``HA_MEU_VW_*``). Environment variables override values
from the options file, which makes local development and tests easy without
touching the add-on options file.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_REGION = "BR"
REGIONS: tuple[str, ...] = ("BR", "EU", "US", "CN")
DEFAULT_POLL_INTERVAL = 300
MIN_POLL_INTERVAL = 30
MAX_POLL_INTERVAL = 3600
DEFAULT_MQTT_PORT = 1883
DEFAULT_MQTT_CLIENT_ID = "ha-meu-vw-addon"
DEFAULT_DISCOVERY_PREFIX = "homeassistant"
DEFAULT_BASE_TOPIC = "meu_vw"
DEFAULT_DATA_DIR = Path("/data")
DEFAULT_OPTIONS_PATH = Path("/data/options.json")
DEFAULT_WEB_HOST = "0.0.0.0"
DEFAULT_WEB_PORT = 8099
LOG_LEVELS: tuple[str, ...] = (
    "trace",
    "debug",
    "info",
    "notice",
    "warning",
    "error",
    "fatal",
)
_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """Raised when configuration is missing, malformed or out of range."""


@dataclass(frozen=True)
class MqttConfig:
    """MQTT connection settings (explicit or resolved from Supervisor)."""

    host: str = ""
    port: int = DEFAULT_MQTT_PORT
    username: str = ""
    password: str = field(default="", repr=False)
    client_id: str = DEFAULT_MQTT_CLIENT_ID
    ssl: bool = False
    discovery_prefix: str = DEFAULT_DISCOVERY_PREFIX
    base_topic: str = DEFAULT_BASE_TOPIC

    @property
    def enabled(self) -> bool:
        """True when a broker host is configured."""
        return bool(self.host.strip())


@dataclass(frozen=True)
class AddonConfig:
    """Complete validated configuration for one add-on instance."""

    username: str = ""
    password: str = field(default="", repr=False)
    vin: str = ""
    region: str = DEFAULT_REGION
    poll_interval: int = DEFAULT_POLL_INTERVAL
    mock: bool = False
    enable_commands: bool = False
    spin: str = field(default="", repr=False)
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    log_level: str = "info"
    session_token: str = field(default="", repr=False)
    client_secret: str = field(default="", repr=False)

    # Runtime-only values (not part of the Supervisor options schema).
    data_dir: Path = DEFAULT_DATA_DIR
    web_host: str = DEFAULT_WEB_HOST
    web_port: int = DEFAULT_WEB_PORT

    def validate(self) -> AddonConfig:
        """Validate semantics that depend on combinations of options.

        Structural/type/range validation already happens while building the
        config. This adds the cross-field rules and returns ``self`` so it can
        be used inline.
        """
        if not self.mock and not self.session_token and (not self.username or not self.password):
            raise ConfigError(
                "username and password are required unless mock mode is enabled "
                "or a session_token (refresh token) is provided"
            )
        return self

    def redacted_dict(self) -> dict[str, Any]:
        """Configuration summary safe to log or show in the ingress UI."""
        return {
            "username": self.username,
            "password": "***" if self.password else "",
            "vin": self.vin,
            "region": self.region,
            "poll_interval": self.poll_interval,
            "mock": self.mock,
            "enable_commands": self.enable_commands,
            "spin": "***" if self.spin else "",
            "mqtt": {
                "enabled": self.mqtt.enabled,
                "host": self.mqtt.host,
                "port": self.mqtt.port,
                "ssl": self.mqtt.ssl,
                "client_id": self.mqtt.client_id,
                "discovery_prefix": self.mqtt.discovery_prefix,
                "base_topic": self.mqtt.base_topic,
                "username": self.mqtt.username,
                "password": "***" if self.mqtt.password else "",
            },
            "log_level": self.log_level,
            "session_token": "***" if self.session_token else "",
            "client_secret": "***" if self.client_secret else "",
            "data_dir": str(self.data_dir),
            "web_host": self.web_host,
            "web_port": self.web_port,
        }


def _parse_bool(value: Any, name: str, *, from_env: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and from_env:
        lowered = value.strip().lower()
        if lowered in _TRUTHY:
            return True
        if lowered in _FALSY:
            return False
        raise ConfigError(f"{name}: expected boolean string, got {value!r}")
    raise ConfigError(f"{name}: expected boolean, got {value!r}")


def _parse_int(value: Any, name: str, *, from_env: bool = False) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{name}: expected integer, got boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and from_env:
        try:
            return int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"{name}: expected integer, got {value!r}") from exc
    raise ConfigError(f"{name}: expected integer, got {value!r}")


def _parse_str(value: Any, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigError(f"{name}: expected string, got {type(value).__name__}")
    return value


def _check_port(port: int, name: str) -> int:
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name}: port must be between 1 and 65535, got {port}")
    return port


def build_config(
    options: Mapping[str, Any],
    *,
    runtime: Mapping[str, Any] | None = None,
    from_env: bool = False,
) -> AddonConfig:
    """Turn an options mapping (and optional runtime values) into a config.

    Raises :class:`ConfigError` on malformed values or out-of-range numbers.
    Credential presence is checked separately by :meth:`AddonConfig.validate`.
    """
    if not isinstance(options, Mapping):
        raise ConfigError("options must be a JSON object")

    def opt(key: str, default: Any) -> Any:
        return options.get(key, default)

    region = _parse_str(opt("region", DEFAULT_REGION), "region").strip().upper()
    if region not in REGIONS:
        raise ConfigError(f"region: must be one of {', '.join(REGIONS)}, got {region!r}")

    poll_interval = _parse_int(
        opt("poll_interval", DEFAULT_POLL_INTERVAL), "poll_interval", from_env=from_env
    )
    if not MIN_POLL_INTERVAL <= poll_interval <= MAX_POLL_INTERVAL:
        raise ConfigError(
            f"poll_interval: must be between {MIN_POLL_INTERVAL} and "
            f"{MAX_POLL_INTERVAL} seconds, got {poll_interval}"
        )

    log_level = _parse_str(opt("log_level", "info"), "log_level").strip().lower()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"log_level: must be one of {', '.join(LOG_LEVELS)}, got {log_level!r}")

    mqtt_host = _parse_str(opt("mqtt_host", ""), "mqtt_host").strip()
    mqtt_port = _check_port(
        _parse_int(opt("mqtt_port", DEFAULT_MQTT_PORT), "mqtt_port", from_env=from_env),
        "mqtt_port",
    )
    mqtt_client_id = _parse_str(
        opt("mqtt_client_id", DEFAULT_MQTT_CLIENT_ID), "mqtt_client_id"
    ).strip()
    if not mqtt_client_id:
        mqtt_client_id = DEFAULT_MQTT_CLIENT_ID

    runtime = runtime or {}
    discovery_prefix = _parse_str(
        runtime.get("discovery_prefix", DEFAULT_DISCOVERY_PREFIX),
        "discovery_prefix",
    ).strip("/")
    if not discovery_prefix:
        raise ConfigError("discovery_prefix: must not be empty")
    base_topic = _parse_str(runtime.get("base_topic", DEFAULT_BASE_TOPIC), "base_topic").strip("/")
    if not base_topic:
        raise ConfigError("base_topic: must not be empty")

    mqtt = MqttConfig(
        host=mqtt_host,
        port=mqtt_port,
        username=_parse_str(opt("mqtt_username", ""), "mqtt_username"),
        password=_parse_str(opt("mqtt_password", ""), "mqtt_password"),
        client_id=mqtt_client_id,
        ssl=_parse_bool(opt("mqtt_ssl", False), "mqtt_ssl", from_env=from_env),
        discovery_prefix=discovery_prefix,
        base_topic=base_topic,
    )

    data_dir_raw = _parse_str(runtime.get("data_dir", str(DEFAULT_DATA_DIR)), "data_dir")
    web_port = _check_port(
        _parse_int(runtime.get("web_port", DEFAULT_WEB_PORT), "web_port", from_env=from_env),
        "web_port",
    )
    web_host = _parse_str(runtime.get("web_host", DEFAULT_WEB_HOST), "web_host").strip()
    if not web_host:
        raise ConfigError("web_host: must not be empty")

    return AddonConfig(
        username=_parse_str(opt("username", ""), "username").strip(),
        password=_parse_str(opt("password", ""), "password"),
        vin=_parse_str(opt("vin", ""), "vin").strip(),
        region=region,
        poll_interval=poll_interval,
        mock=_parse_bool(opt("mock", False), "mock", from_env=from_env),
        enable_commands=_parse_bool(
            opt("enable_commands", False), "enable_commands", from_env=from_env
        ),
        spin=_parse_str(opt("spin", ""), "spin"),
        mqtt=mqtt,
        log_level=log_level,
        session_token=_parse_str(opt("session_token", ""), "session_token").strip(),
        client_secret=_parse_str(opt("client_secret", ""), "client_secret").strip(),
        data_dir=Path(data_dir_raw),
        web_host=web_host,
        web_port=web_port,
    )


_ENV_OPTION_MAP: dict[str, str] = {
    "HA_MEU_VW_USERNAME": "username",
    "HA_MEU_VW_PASSWORD": "password",
    "HA_MEU_VW_VIN": "vin",
    "HA_MEU_VW_REGION": "region",
    "HA_MEU_VW_POLL_INTERVAL": "poll_interval",
    "HA_MEU_VW_MOCK": "mock",
    "HA_MEU_VW_ENABLE_COMMANDS": "enable_commands",
    "HA_MEU_VW_SPIN": "spin",
    "HA_MEU_VW_MQTT_HOST": "mqtt_host",
    "HA_MEU_VW_MQTT_PORT": "mqtt_port",
    "HA_MEU_VW_MQTT_USERNAME": "mqtt_username",
    "HA_MEU_VW_MQTT_PASSWORD": "mqtt_password",
    "HA_MEU_VW_MQTT_CLIENT_ID": "mqtt_client_id",
    "HA_MEU_VW_MQTT_SSL": "mqtt_ssl",
    "HA_MEU_VW_LOG_LEVEL": "log_level",
    "HA_MEU_VW_SESSION_TOKEN": "session_token",
    "HA_MEU_VW_CLIENT_SECRET": "client_secret",
}


def load_config(
    options_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> AddonConfig:
    """Load config from ``options.json`` (if present) plus environment overrides.

    Resolution order, later wins: Supervisor/defaults -> options file ->
    ``HA_MEU_VW_*`` environment variables.
    """
    environ = os.environ if env is None else env

    path: Path | None
    if options_path is not None:
        path = Path(options_path)
    elif environ.get("HA_MEU_VW_OPTIONS_FILE"):
        path = Path(environ["HA_MEU_VW_OPTIONS_FILE"])
    else:
        path = DEFAULT_OPTIONS_PATH if DEFAULT_OPTIONS_PATH.is_file() else None

    raw_options: dict[str, Any] = {}
    if path is not None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"cannot read options file {path}: {exc}") from exc
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"options file {path} is not valid JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"options file {path} must contain a JSON object")
        raw_options.update(loaded)

    for env_name, option_name in _ENV_OPTION_MAP.items():
        if env_name in environ:
            raw_options[option_name] = environ[env_name]

    runtime: dict[str, Any] = {}
    for env_name, key in (
        ("HA_MEU_VW_DATA_DIR", "data_dir"),
        ("HA_MEU_VW_WEB_HOST", "web_host"),
        ("HA_MEU_VW_WEB_PORT", "web_port"),
        ("HA_MEU_VW_MQTT_DISCOVERY_PREFIX", "discovery_prefix"),
        ("HA_MEU_VW_MQTT_BASE_TOPIC", "base_topic"),
    ):
        if env_name in environ:
            runtime[key] = environ[env_name]

    return build_config(raw_options, runtime=runtime, from_env=True)


def with_overrides(config: AddonConfig, **changes: Any) -> AddonConfig:
    """Return a copy of *config* with validated field replacements.

    Runtime fields are re-validated when changed; option fields are passed
    through :func:`build_config` so CLI overrides follow the same rules as the
    options file.
    """
    option_fields = {
        "username",
        "password",
        "vin",
        "region",
        "poll_interval",
        "mock",
        "enable_commands",
        "spin",
        "log_level",
        "session_token",
        "client_secret",
    }
    runtime_fields = {
        "data_dir",
        "web_host",
        "web_port",
        "mqtt",
    }
    unknown = set(changes) - option_fields - runtime_fields
    if unknown:
        raise ConfigError(f"unknown config override(s): {', '.join(sorted(unknown))}")

    mqtt = config.mqtt
    if "mqtt" in changes:
        candidate = changes["mqtt"]
        if not isinstance(candidate, MqttConfig):
            raise ConfigError("mqtt override must be an MqttConfig")
        mqtt = candidate

    options: dict[str, Any] = {
        "username": config.username,
        "password": config.password,
        "vin": config.vin,
        "region": config.region,
        "poll_interval": config.poll_interval,
        "mock": config.mock,
        "enable_commands": config.enable_commands,
        "spin": config.spin,
        "log_level": config.log_level,
        "session_token": config.session_token,
        "client_secret": config.client_secret,
        "mqtt_host": mqtt.host,
        "mqtt_port": mqtt.port,
        "mqtt_username": mqtt.username,
        "mqtt_password": mqtt.password,
        "mqtt_client_id": mqtt.client_id,
        "mqtt_ssl": mqtt.ssl,
    }
    for key in option_fields:
        if key in changes:
            options[key] = changes[key]

    runtime: dict[str, Any] = {
        "data_dir": str(changes.get("data_dir", config.data_dir)),
        "web_host": changes.get("web_host", config.web_host),
        "web_port": changes.get("web_port", config.web_port),
        "discovery_prefix": mqtt.discovery_prefix,
        "base_topic": mqtt.base_topic,
    }
    return build_config(options, runtime=runtime)
