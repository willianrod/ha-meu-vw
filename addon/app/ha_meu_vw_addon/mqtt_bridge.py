"""MQTT Discovery payload generation and broker bridge for Meu VW.

The pure functions (:func:`build_discovery_messages`, :func:`topics_for`) are
separate from the transport so discovery payloads can be asserted in tests and
printed by ``--once`` without a broker. :class:`MqttBridge` wires those payloads
to a paho-mqtt client (or an injected transport in tests).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import paho.mqtt.client as mqtt
from vwlib.capabilities import Powertrain, VehicleCapabilities
from vwlib.client import VehicleCommand, VehicleInfo
from vwlib.models import VehicleState

from . import __version__
from .config import MqttConfig

LOGGER = logging.getLogger(__name__)

PAYLOAD_ONLINE = "online"
PAYLOAD_OFFLINE = "offline"
ORIGIN_NAME = "ha-meu-vw-addon"
LOCK_PAYLOAD_LOCK = "LOCK"
LOCK_PAYLOAD_UNLOCK = "UNLOCK"
LOCK_STATE_LOCKED = "LOCKED"
LOCK_STATE_UNLOCKED = "UNLOCKED"

CommandHandler = Callable[[str, VehicleCommand], None]
MessageCallback = Callable[[str, bytes], None]

# Button entities exposed when ``enable_commands`` is true. The lock entity
# covers LOCK/UNLOCK; these cover the remaining remote commands.
_COMMAND_BUTTONS: tuple[tuple[str, str, VehicleCommand, tuple[str, ...] | None, str], ...] = (
    ("honk", "Honk", VehicleCommand.HONK, ("honk",), "mdi:bullhorn"),
    ("flash", "Flash lights", VehicleCommand.FLASH, ("flash",), "mdi:car-light-high"),
    (
        "honk_flash",
        "Honk and flash",
        VehicleCommand.HONK_FLASH,
        ("honk", "flash"),
        "mdi:bullhorn",
    ),
    (
        "engine_start",
        "Engine start",
        VehicleCommand.ENGINE_START,
        ("engine_start",),
        "mdi:engine",
    ),
    (
        "engine_stop",
        "Engine stop",
        VehicleCommand.ENGINE_STOP,
        ("engine_stop",),
        "mdi:engine-off",
    ),
)


def slugify_vin(vin: str) -> str:
    """Return a lowercase identifier-safe slug for a VIN."""
    slug = re.sub(r"[^a-z0-9]+", "_", vin.strip().lower()).strip("_")
    if not slug:
        raise ValueError("VIN must contain at least one alphanumeric character")
    return slug


@dataclass(frozen=True)
class Topics:
    """All MQTT topics used for one vehicle."""

    base_topic: str
    discovery_prefix: str
    vin_slug: str
    node_id: str
    state: str
    location: str
    availability: str
    lock_command: str
    command: str

    def discovery(self, component: str, object_id: str) -> str:
        """Return the HA discovery topic for a component/object pair."""
        return f"{self.discovery_prefix}/{component}/{self.node_id}/{object_id}/config"


def topics_for(
    vin: str,
    *,
    base_topic: str = "meu_vw",
    discovery_prefix: str = "homeassistant",
) -> Topics:
    """Build the topic set for *vin*."""
    vin_slug = slugify_vin(vin)
    base = base_topic.strip("/")
    prefix = discovery_prefix.strip("/")
    if not base:
        raise ValueError("base_topic must not be empty")
    if not prefix:
        raise ValueError("discovery_prefix must not be empty")
    root = f"{base}/{vin_slug}"
    return Topics(
        base_topic=base,
        discovery_prefix=prefix,
        vin_slug=vin_slug,
        node_id=f"meu_vw_{vin_slug}",
        state=f"{root}/state",
        location=f"{root}/location",
        availability=f"{root}/availability",
        lock_command=f"{root}/lock/set",
        command=f"{root}/command/set",
    )


@dataclass(frozen=True)
class DiscoveryMessage:
    """One retained HA MQTT Discovery config message."""

    topic: str
    payload: dict[str, Any]
    retain: bool = True


def _device_info(
    vin: str,
    topics: Topics,
    display_name: str | None,
    vehicle: VehicleInfo | None,
) -> dict[str, Any]:
    nickname = ""
    model = ""
    if vehicle is not None:
        nickname = (vehicle.nickname or "").strip()
        model = (vehicle.model or "").strip() or (vehicle.version_name or "").strip()
    return {
        "identifiers": [topics.node_id],
        "name": display_name or nickname or f"Meu VW {vin}",
        "manufacturer": "Volkswagen",
        "model": model or "Volkswagen",
    }


def _origin(sw_version: str) -> dict[str, Any]:
    return {"name": ORIGIN_NAME, "sw_version": sw_version}


def _entity_payload(
    *,
    unique_id: str,
    name: str,
    topics: Topics,
    device: dict[str, Any],
    origin: dict[str, Any],
    state_topic: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "unique_id": unique_id,
        "name": name,
        "availability_topic": topics.availability,
        "payload_available": PAYLOAD_ONLINE,
        "payload_not_available": PAYLOAD_OFFLINE,
    }
    if state_topic is not None:
        payload["state_topic"] = state_topic
    if extra:
        payload.update(extra)
    payload["device"] = device
    payload["origin"] = origin
    return payload


def _show_fuel(capabilities: VehicleCapabilities | None, state: VehicleState | None) -> bool:
    """Whether fuel/consumption entities make sense for this vehicle."""
    if capabilities is not None:
        if capabilities.fuel is False:
            return False
        if capabilities.powertrain is Powertrain.BEV:
            return False
        if (
            capabilities.fuel is True
            or capabilities.is_combustion
            or capabilities.powertrain is Powertrain.PHEV
        ):
            return True
    if state is not None and (
        state.fuel_level_percent is not None or state.fuel_consumption_kmpl is not None
    ):
        return True
    return capabilities is None or capabilities.powertrain is Powertrain.UNKNOWN


def _show_electric(capabilities: VehicleCapabilities | None, state: VehicleState | None) -> bool:
    """Whether battery/charging entities make sense for this vehicle."""
    if capabilities is not None:
        if (
            capabilities.electric is True
            or capabilities.charging is True
            or capabilities.is_electrified
        ):
            return True
        if (
            capabilities.electric is False
            and capabilities.charging is False
            and capabilities.powertrain in (Powertrain.ICE, Powertrain.FLEX)
        ):
            return False
    if state is not None:
        return any(
            value is not None
            for value in (
                state.battery_level_percent,
                state.range_km,
                state.electric_range_km,
                state.charging,
                state.plugged_in,
                state.charge_power_kw,
                state.charge_time_remaining_minutes,
            )
        )
    return False


def _show_engine(capabilities: VehicleCapabilities | None, state: VehicleState | None) -> bool:
    """Whether an engine-running binary sensor makes sense for this vehicle."""
    del state
    if capabilities is None:
        return True
    if capabilities.powertrain is Powertrain.BEV:
        return False
    return not (
        capabilities.engine_start is False
        and capabilities.engine_stop is False
        and capabilities.powertrain is Powertrain.PHEV
    )


def _command_supported(
    capabilities: VehicleCapabilities | None, features: tuple[str, ...] | None
) -> bool:
    if capabilities is None or features is None:
        return True
    return all(getattr(capabilities, feature, None) is not False for feature in features)


def build_discovery_messages(
    vin: str,
    *,
    enable_commands: bool = False,
    mqtt_config: MqttConfig | None = None,
    display_name: str | None = None,
    sw_version: str = __version__,
    vehicle: VehicleInfo | None = None,
    capabilities: VehicleCapabilities | None = None,
    state: VehicleState | None = None,
) -> list[DiscoveryMessage]:
    """Build every retained HA MQTT Discovery config for one vehicle.

    Entities share the same device block, state topic and availability topic.
    The GPS ``device_tracker`` reads its coordinates from the dedicated
    ``location`` JSON topic. Fuel and electric/charging entities are selected
    from the vehicle's capabilities (or the last normalized state when
    capabilities are unknown). Command entities (lock + buttons) are only
    included when ``enable_commands`` is true and the command is not explicitly
    unsupported.
    """
    settings = mqtt_config or MqttConfig()
    topics = topics_for(
        vin,
        base_topic=settings.base_topic,
        discovery_prefix=settings.discovery_prefix,
    )
    device = _device_info(vin, topics, display_name, vehicle)
    device["sw_version"] = sw_version
    origin = _origin(sw_version)

    uid_base = f"meu_vw_{topics.vin_slug}"

    def add(
        messages: list[DiscoveryMessage],
        component: str,
        object_id: str,
        name: str,
        extra: dict[str, Any],
        *,
        include_state_topic: bool = True,
    ) -> None:
        payload = _entity_payload(
            unique_id=f"{uid_base}_{object_id}",
            name=name,
            topics=topics,
            device=dict(device),
            origin=dict(origin),
            state_topic=topics.state if include_state_topic else None,
            extra=extra,
        )
        messages.append(
            DiscoveryMessage(
                topic=topics.discovery(component, object_id),
                payload=payload,
                retain=True,
            )
        )

    messages: list[DiscoveryMessage] = []

    # --- common sensors ----------------------------------------------------
    add(
        messages,
        "sensor",
        "odometer",
        "Odometer",
        {
            "device_class": "distance",
            "state_class": "total_increasing",
            "unit_of_measurement": "km",
            "value_template": "{{ value_json.odometer_km }}",
            # full normalized JSON (doors, windows, warnings, location, ...)
            "json_attributes_topic": topics.state,
        },
    )
    if _show_fuel(capabilities, state):
        add(
            messages,
            "sensor",
            "fuel_level",
            "Fuel level",
            {
                "icon": "mdi:gas-station",
                "state_class": "measurement",
                "unit_of_measurement": "%",
                "value_template": "{{ value_json.fuel_level_percent }}",
            },
        )
        add(
            messages,
            "sensor",
            "fuel_consumption",
            "Fuel consumption",
            {
                "icon": "mdi:fuel",
                "state_class": "measurement",
                # Unit km/L is inferred from API research, not confirmed live.
                "unit_of_measurement": "km/L",
                "value_template": "{{ value_json.fuel_consumption_kmpl }}",
            },
        )
    if _show_electric(capabilities, state):
        add(
            messages,
            "sensor",
            "battery_level",
            "Battery level",
            {
                "device_class": "battery",
                "state_class": "measurement",
                "unit_of_measurement": "%",
                "value_template": "{{ value_json.battery_level_percent }}",
            },
        )
        add(
            messages,
            "sensor",
            "range",
            "Range",
            {
                "device_class": "distance",
                "state_class": "measurement",
                "unit_of_measurement": "km",
                "value_template": "{{ value_json.range_km }}",
            },
        )
        add(
            messages,
            "sensor",
            "electric_range",
            "Electric range",
            {
                "device_class": "distance",
                "state_class": "measurement",
                "unit_of_measurement": "km",
                "value_template": "{{ value_json.electric_range_km }}",
            },
        )
        add(
            messages,
            "sensor",
            "charge_power",
            "Charge power",
            {
                "device_class": "power",
                "state_class": "measurement",
                "unit_of_measurement": "kW",
                "value_template": "{{ value_json.charge_power_kw }}",
            },
        )
        add(
            messages,
            "sensor",
            "charge_time_remaining",
            "Charge time remaining",
            {
                "device_class": "duration",
                "state_class": "measurement",
                "unit_of_measurement": "min",
                "value_template": "{{ value_json.charge_time_remaining_minutes }}",
            },
        )
    add(
        messages,
        "sensor",
        "battery_voltage",
        "Battery voltage",
        {
            "device_class": "voltage",
            "state_class": "measurement",
            "unit_of_measurement": "V",
            "value_template": "{{ value_json.battery_voltage }}",
        },
    )

    # --- binary sensors ----------------------------------------------------
    add(
        messages,
        "binary_sensor",
        "doors_locked",
        "Doors locked",
        {
            "device_class": "lock",
            "value_template": "{{ 'ON' if value_json.doors_locked else 'OFF' }}",
        },
    )
    add(
        messages,
        "binary_sensor",
        "doors_open",
        "Doors open",
        {
            "device_class": "opening",
            "value_template": (
                "{{ 'ON' if value_json.doors_open.values() | select | list | length > 0 "
                "else 'OFF' }}"
            ),
        },
    )
    add(
        messages,
        "binary_sensor",
        "windows_open",
        "Windows open",
        {
            "device_class": "opening",
            "value_template": (
                "{{ 'ON' if value_json.windows_open.values() | select | list | length > 0 "
                "else 'OFF' }}"
            ),
        },
    )
    add(
        messages,
        "binary_sensor",
        "online",
        "Online",
        {
            "device_class": "connectivity",
            "value_template": "{{ 'ON' if value_json.online else 'OFF' }}",
        },
    )
    if _show_electric(capabilities, state):
        add(
            messages,
            "binary_sensor",
            "charging",
            "Charging",
            {
                "device_class": "battery_charging",
                "value_template": "{{ 'ON' if value_json.charging else 'OFF' }}",
            },
        )
        add(
            messages,
            "binary_sensor",
            "plugged_in",
            "Plugged in",
            {
                "device_class": "plug",
                "value_template": "{{ 'ON' if value_json.plugged_in else 'OFF' }}",
            },
        )
    if _show_engine(capabilities, state):
        add(
            messages,
            "binary_sensor",
            "engine_running",
            "Engine running",
            {
                "device_class": "running",
                "value_template": "{{ 'ON' if value_json.engine_running else 'OFF' }}",
            },
        )

    # --- device tracker (GPS) ---------------------------------------------
    add(
        messages,
        "device_tracker",
        "location",
        "Location",
        {
            "icon": "mdi:car",
            "source_type": "gps",
            # No state_topic: HA derives the tracker location from this JSON
            # message ({"latitude": ..., "longitude": ...}) per MQTT docs.
            "json_attributes_topic": topics.location,
        },
        include_state_topic=False,
    )

    # --- command entities --------------------------------------------------
    if enable_commands:
        if capabilities is None or capabilities.lock_unlock is not False:
            add(
                messages,
                "lock",
                "central_lock",
                "Central locking",
                {
                    "state_topic": topics.state,
                    "value_template": ("{{ 'LOCKED' if value_json.doors_locked else 'UNLOCKED' }}"),
                    "command_topic": topics.lock_command,
                    "payload_lock": LOCK_PAYLOAD_LOCK,
                    "payload_unlock": LOCK_PAYLOAD_UNLOCK,
                    "state_locked": LOCK_STATE_LOCKED,
                    "state_unlocked": LOCK_STATE_UNLOCKED,
                    "optimistic": False,
                },
            )
        for object_id, name, command, features, icon in _COMMAND_BUTTONS:
            if not _command_supported(capabilities, features):
                continue
            add(
                messages,
                "button",
                object_id,
                name,
                {
                    "command_topic": topics.command,
                    "payload_press": command.value.upper(),
                    "icon": icon,
                },
                include_state_topic=False,
            )

    return messages


class MqttTransport(Protocol):
    """Minimal transport contract so tests can replace paho-mqtt."""

    def connect(self, on_connect: Callable[[], None]) -> None:
        """Open the broker connection; ``on_connect`` fires once connected."""

    def publish(
        self,
        topic: str,
        payload: str,
        retain: bool = False,
        qos: int = 0,
        wait: bool = False,
    ) -> None:
        """Publish one message."""

    def subscribe(self, topic: str, callback: MessageCallback, qos: int = 0) -> None:
        """Subscribe to *topic* and invoke *callback* for incoming messages."""

    def loop_start(self) -> None:
        """Start the transport's network loop."""

    def loop_stop(self) -> None:
        """Stop the transport's network loop."""

    def disconnect(self) -> None:
        """Close the broker connection."""


class PahoMqttTransport:
    """paho-mqtt 2.x implementation of :class:`MqttTransport`."""

    def __init__(
        self,
        settings: MqttConfig,
        *,
        will_topic: str,
        will_payload: str = PAYLOAD_OFFLINE,
        keepalive: int = 60,
    ) -> None:
        self._settings = settings
        self._keepalive = keepalive
        self._on_connect: Callable[[], None] | None = None
        self._callbacks: dict[str, MessageCallback] = {}
        self._subscriptions: dict[str, int] = {}
        self._connected = False

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=settings.client_id,
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        if settings.username:
            self._client.username_pw_set(settings.username, settings.password or None)
        if settings.ssl:
            self._client.tls_set()
        self._client.will_set(will_topic, payload=will_payload, qos=1, retain=True)
        self._client.on_connect = self._handle_connect
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message

    def connect(self, on_connect: Callable[[], None]) -> None:
        self._on_connect = on_connect
        self._client.connect(self._settings.host, self._settings.port, keepalive=self._keepalive)

    def publish(
        self,
        topic: str,
        payload: str,
        retain: bool = False,
        qos: int = 0,
        wait: bool = False,
    ) -> None:
        info = self._client.publish(topic, payload=payload, qos=qos, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            LOGGER.warning("MQTT publish to %s failed (rc=%s)", topic, info.rc)
            return
        if wait:
            try:
                info.wait_for_publish(timeout=2.0)
            except (RuntimeError, ValueError) as exc:
                LOGGER.warning("MQTT publish to %s did not complete: %s", topic, exc)

    def subscribe(self, topic: str, callback: MessageCallback, qos: int = 0) -> None:
        self._callbacks[topic] = callback
        self._subscriptions[topic] = qos
        if self._connected:
            self._client.subscribe(topic, qos=qos)

    def loop_start(self) -> None:
        self._client.loop_start()

    def loop_stop(self) -> None:
        self._client.loop_stop()

    def disconnect(self) -> None:
        self._client.disconnect()

    def _handle_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        del userdata, flags, properties
        if reason_code.is_failure:
            LOGGER.error("MQTT connection refused: %s", reason_code)
            return
        self._connected = True
        for topic, qos in self._subscriptions.items():
            client.subscribe(topic, qos=qos)
        LOGGER.info("MQTT connected to %s:%s", self._settings.host, self._settings.port)
        callback = self._on_connect
        if callback is not None:
            try:
                callback()
            except Exception:  # pragma: no cover - defensive logging
                LOGGER.exception("MQTT on_connect callback failed")

    def _handle_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        del client, userdata, disconnect_flags, properties
        was_connected = self._connected
        self._connected = False
        if was_connected:
            LOGGER.warning("MQTT disconnected: %s", reason_code)

    def _handle_message(
        self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage
    ) -> None:
        del client, userdata
        callback = self._callbacks.get(message.topic)
        if callback is None:
            LOGGER.debug("Ignoring MQTT message on unhandled topic %s", message.topic)
            return
        try:
            callback(message.topic, bytes(message.payload))
        except Exception:  # pragma: no cover - defensive logging
            LOGGER.exception("MQTT message handler failed for %s", message.topic)


class MqttBridge:
    """Publishes discovery, state and availability for one vehicle."""

    def __init__(
        self,
        settings: MqttConfig,
        vin: str,
        *,
        enable_commands: bool = False,
        transport: MqttTransport | None = None,
        command_handler: CommandHandler | None = None,
        connection_callback: Callable[[bool], None] | None = None,
        display_name: str | None = None,
        sw_version: str = __version__,
        vehicle: VehicleInfo | None = None,
        capabilities: VehicleCapabilities | None = None,
    ) -> None:
        self.settings = settings
        self.vin = vin
        self.enable_commands = enable_commands
        self.display_name = display_name
        self.sw_version = sw_version
        self.vehicle = vehicle
        self.capabilities = capabilities
        self.topics = topics_for(
            vin,
            base_topic=settings.base_topic,
            discovery_prefix=settings.discovery_prefix,
        )
        self._command_handler = command_handler
        self._connection_callback = connection_callback
        self._transport: MqttTransport = transport or PahoMqttTransport(
            settings,
            will_topic=self.topics.availability,
            will_payload=PAYLOAD_OFFLINE,
        )
        self._lock = threading.Lock()
        self._started = False
        self._connected = False
        self._last_state: VehicleState | None = None

    @property
    def connected(self) -> bool:
        """True after the transport's connect callback has fired."""
        return self._connected

    def discovery_messages(self) -> list[DiscoveryMessage]:
        """Return the discovery configs this bridge would publish."""
        return build_discovery_messages(
            self.vin,
            enable_commands=self.enable_commands,
            mqtt_config=self.settings,
            display_name=self.display_name,
            sw_version=self.sw_version,
            vehicle=self.vehicle,
            capabilities=self.capabilities,
            state=self._last_state,
        )

    def set_command_handler(self, handler: CommandHandler | None) -> None:
        """Install (or clear) the callback invoked for command payloads."""
        with self._lock:
            self._command_handler = handler

    def start(self) -> None:
        """Connect and register subscriptions; discovery is sent on connect."""
        if self._started:
            return
        if self.enable_commands:
            self._transport.subscribe(self.topics.lock_command, self._on_command_message, qos=1)
            self._transport.subscribe(self.topics.command, self._on_command_message, qos=1)
        self._transport.connect(self._handle_connected)
        self._transport.loop_start()
        self._started = True

    def stop(self) -> None:
        """Publish the offline availability and close the connection."""
        if not self._started:
            return
        try:
            self._publish_availability(PAYLOAD_OFFLINE, wait=True)
        finally:
            try:
                self._transport.disconnect()
            finally:
                self._transport.loop_stop()
            self._started = False
            self._notify_connection(False)

    def publish_discovery(self, *, wait: bool = False) -> None:
        """Publish every discovery config (retained).

        ``wait`` must stay false when called from the broker's connect callback:
        waiting for QoS 1 acknowledgements inside paho's network thread would
        stall the loop that has to deliver them.
        """
        for message in self.discovery_messages():
            payload = json.dumps(
                message.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            self._transport.publish(
                message.topic,
                payload,
                retain=message.retain,
                qos=1,
                wait=wait,
            )
            LOGGER.debug("Published discovery config %s", message.topic)

    def publish_state(self, state: VehicleState) -> None:
        """Publish normalized state JSON to the vehicle's state topic."""
        if state.vin != self.vin:
            raise ValueError(f"state VIN {state.vin!r} does not match bridge VIN {self.vin!r}")
        with self._lock:
            self._last_state = state
        self._transport.publish(self.topics.state, state.to_json(), retain=True)
        location = state.to_location_dict()
        if location is not None:
            payload = json.dumps(location, sort_keys=True, separators=(",", ":"))
            self._transport.publish(self.topics.location, payload, retain=True)

    def publish_availability(self, online: bool) -> None:
        """Publish online/offline availability (retained)."""
        self._publish_availability(PAYLOAD_ONLINE if online else PAYLOAD_OFFLINE)

    def _publish_availability(self, payload: str, *, wait: bool = False) -> None:
        self._transport.publish(self.topics.availability, payload, retain=True, qos=1, wait=wait)

    def _notify_connection(self, connected: bool) -> None:
        self._connected = connected
        callback = self._connection_callback
        if callback is not None:
            try:
                callback(connected)
            except Exception:  # pragma: no cover - defensive logging
                LOGGER.exception("MQTT connection callback failed")

    def _handle_connected(self) -> None:
        self._notify_connection(True)
        LOGGER.info("MQTT connected — publishing discovery and availability")
        try:
            self.publish_discovery(wait=False)
            self._publish_availability(PAYLOAD_ONLINE, wait=False)
            with self._lock:
                last_state = self._last_state
            if last_state is not None:
                self.publish_state(last_state)
        except Exception:
            LOGGER.exception("Failed to publish discovery/state after MQTT connect")

    def _on_command_message(self, topic: str, payload: bytes) -> None:
        del topic
        text = payload.decode("utf-8", errors="replace")
        try:
            command = VehicleCommand.from_mqtt_payload(text)
        except ValueError as exc:
            LOGGER.warning("Ignoring invalid command payload %r: %s", text, exc)
            return
        with self._lock:
            handler = self._command_handler
        if handler is None:
            LOGGER.warning(
                "Received %s command for %s but no command handler is configured",
                command.value,
                self.vin,
            )
            return
        try:
            handler(self.vin, command)
        except Exception:
            LOGGER.exception("Command handler failed for %s %s", self.vin, command.value)
