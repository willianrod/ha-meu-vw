"""Home Assistant Supervisor MQTT service discovery.

When the add-on runs under the Supervisor and the user leaves ``mqtt_host``
blank, the broker credentials are fetched from the Supervisor's MQTT service
endpoint using ``SUPERVISOR_TOKEN``:

    GET http://supervisor/services/mqtt
    Authorization: Bearer $SUPERVISOR_TOKEN
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from .config import AddonConfig, MqttConfig

LOGGER = logging.getLogger(__name__)

SUPERVISOR_API_BASE = "http://supervisor"

HttpGetJson = Callable[[str, str, float], Any]


class SupervisorError(RuntimeError):
    """Raised when the Supervisor MQTT service endpoint is unavailable/invalid."""


@dataclass(frozen=True)
class MqttServiceInfo:
    """MQTT service credentials returned by the Supervisor."""

    host: str
    port: int
    username: str = ""
    password: str = ""
    ssl: bool = False


def _urllib_get_json(url: str, token: str, timeout: float) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise SupervisorError(f"Supervisor MQTT service returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise SupervisorError(f"cannot reach Supervisor API: {exc.reason}") from exc
    except OSError as exc:
        raise SupervisorError(f"Supervisor API request failed: {exc}") from exc
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise SupervisorError("Supervisor returned invalid JSON") from exc


def fetch_mqtt_service(
    token: str | None,
    *,
    base_url: str = SUPERVISOR_API_BASE,
    http_get: HttpGetJson | None = None,
    timeout: float = 5.0,
) -> MqttServiceInfo | None:
    """Query the Supervisor MQTT service, or return ``None`` without a token."""
    if not token:
        return None
    url = f"{base_url.rstrip('/')}/services/mqtt"
    getter = http_get or _urllib_get_json
    try:
        payload = getter(url, token, timeout)
    except SupervisorError:
        raise
    except Exception as exc:  # injected getter may raise arbitrary errors
        raise SupervisorError(f"Supervisor MQTT service lookup failed: {exc}") from exc

    if not isinstance(payload, Mapping):
        raise SupervisorError("Supervisor MQTT service response is not an object")
    if payload.get("result") != "ok":
        detail = payload.get("message", "unknown error")
        raise SupervisorError(f"Supervisor MQTT service lookup failed: {detail}")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise SupervisorError("Supervisor MQTT service response has no data object")

    host = data.get("host")
    if not isinstance(host, str) or not host.strip():
        raise SupervisorError("Supervisor MQTT service data missing host")
    port = data.get("port", 1883)
    if isinstance(port, bool) or not isinstance(port, int):
        raise SupervisorError("Supervisor MQTT service data has invalid port")
    if not 1 <= port <= 65535:
        raise SupervisorError("Supervisor MQTT service port out of range")
    username = data.get("username") or ""
    password = data.get("password") or ""
    if not isinstance(username, str) or not isinstance(password, str):
        raise SupervisorError("Supervisor MQTT service credentials are invalid")
    ssl = data.get("ssl", False)
    if not isinstance(ssl, bool):
        raise SupervisorError("Supervisor MQTT service ssl flag is invalid")

    return MqttServiceInfo(
        host=host.strip(),
        port=port,
        username=username,
        password=password,
        ssl=ssl,
    )


def resolve_mqtt_config(
    config: AddonConfig,
    *,
    token: str | None = None,
    base_url: str = SUPERVISOR_API_BASE,
    http_get: HttpGetJson | None = None,
    env: Mapping[str, str] | None = None,
) -> MqttConfig | None:
    """Return explicit MQTT settings, else Supervisor-discovered settings, else None."""
    if config.mqtt.enabled:
        return config.mqtt

    environ = os.environ if env is None else env
    supervisor_token = token if token is not None else environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        return None

    info = fetch_mqtt_service(supervisor_token, base_url=base_url, http_get=http_get)
    if info is None:
        return None

    discovered = replace(
        config.mqtt,
        host=info.host,
        port=info.port,
        username=info.username,
        password=info.password,
        ssl=info.ssl,
    )
    LOGGER.info(
        "Using MQTT broker from Supervisor service discovery: %s:%s",
        discovered.host,
        discovered.port,
    )
    return discovered
