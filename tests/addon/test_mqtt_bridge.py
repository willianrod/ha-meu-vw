"""Tests for discovery payloads, the MQTT bridge, and the paho adapter."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from ha_meu_vw_addon.config import MqttConfig
from ha_meu_vw_addon.mqtt_bridge import (
    PAYLOAD_OFFLINE,
    PAYLOAD_ONLINE,
    MqttBridge,
    PahoMqttTransport,
    build_discovery_messages,
    slugify_vin,
    topics_for,
)
from vwlib.capabilities import Powertrain, VehicleCapabilities
from vwlib.client import VehicleCommand, VehicleInfo
from vwlib.mock import MockVehicleClient
from vwlib.models import VehicleState

from .conftest import FakeMqttTransport

VIN = "VWMOCK00000000001"
SLUG = "vwmock00000000001"


def test_slugify_vin() -> None:
    assert slugify_vin("VWMOCK00000000001") == SLUG
    assert slugify_vin(" 3VW-123/abc ") == "3vw_123_abc"
    assert slugify_vin("VW 1") == "vw_1"
    with pytest.raises(ValueError, match="alphanumeric"):
        slugify_vin("---")
    with pytest.raises(ValueError, match="alphanumeric"):
        slugify_vin("!!!")


def test_topics_for_defaults_and_custom_prefixes() -> None:
    topics = topics_for(VIN)
    assert topics.node_id == f"meu_vw_{SLUG}"
    assert topics.state == f"meu_vw/{SLUG}/state"
    assert topics.location == f"meu_vw/{SLUG}/location"
    assert topics.availability == f"meu_vw/{SLUG}/availability"
    assert topics.lock_command == f"meu_vw/{SLUG}/lock/set"
    assert topics.command == f"meu_vw/{SLUG}/command/set"
    assert (
        topics.discovery("sensor", "odometer")
        == f"homeassistant/sensor/meu_vw_{SLUG}/odometer/config"
    )

    custom = topics_for(VIN, base_topic="/fleet/vw/", discovery_prefix="/ha/")
    assert custom.state == f"fleet/vw/{SLUG}/state"
    assert custom.discovery("lock", "central_lock") == (
        f"ha/lock/meu_vw_{SLUG}/central_lock/config"
    )

    with pytest.raises(ValueError, match="base_topic"):
        topics_for(VIN, base_topic="/")
    with pytest.raises(ValueError, match="discovery_prefix"):
        topics_for(VIN, discovery_prefix="///")


def test_discovery_matches_expected_fixture(fixtures_dir: Path) -> None:
    fixture = json.loads((fixtures_dir / "expected_discovery.json").read_text(encoding="utf-8"))
    assert fixture["vin"] == VIN
    assert fixture["enable_commands"] is True

    messages = build_discovery_messages(fixture["vin"], enable_commands=fixture["enable_commands"])
    assert len(messages) == len(fixture["messages"])
    for message, expected in zip(messages, fixture["messages"], strict=True):
        assert message.topic == expected["topic"]
        assert message.retain == expected["retain"] is True
        assert message.payload == expected["payload"]


def test_discovery_without_commands_and_common_fields() -> None:
    messages = build_discovery_messages(VIN, enable_commands=False)
    assert len(messages) == 10
    assert all("/lock/" not in message.topic for message in messages)
    assert all("/button/" not in message.topic for message in messages)

    topics = topics_for(VIN)
    unique_ids = []
    for message in messages:
        payload = message.payload
        assert message.topic.startswith("homeassistant/")
        assert message.topic.endswith("/config")
        assert message.retain is True
        if message.topic.startswith("homeassistant/device_tracker/"):
            assert "state_topic" not in payload
            assert payload["json_attributes_topic"] == topics.location
        else:
            assert payload["state_topic"] == topics.state
        assert payload["availability_topic"] == topics.availability
        assert payload["payload_available"] == PAYLOAD_ONLINE
        assert payload["payload_not_available"] == PAYLOAD_OFFLINE
        assert payload["device"]["identifiers"] == [topics.node_id]
        assert payload["device"]["manufacturer"] == "Volkswagen"
        assert payload["device"]["model"] == "Volkswagen"
        assert payload["origin"] == {"name": "ha-meu-vw-addon", "sw_version": "0.3.0"}
        unique_ids.append(payload["unique_id"])
    assert len(unique_ids) == len(set(unique_ids))
    assert all(uid.startswith(f"meu_vw_{SLUG}_") for uid in unique_ids)

    components = [message.topic.split("/")[1] for message in messages]
    assert components.count("sensor") == 4
    assert components.count("binary_sensor") == 5
    assert components.count("device_tracker") == 1


def test_discovery_uses_vehicle_info_for_device() -> None:
    caps = VehicleCapabilities(
        powertrain=Powertrain.FLEX,
        lock_unlock=True,
        honk=True,
        flash=True,
        engine_start=True,
        engine_stop=True,
        fuel=True,
        electric=False,
        charging=False,
    )
    vehicle = VehicleInfo(
        vin=VIN,
        nickname="My Car",
        model="Polo",
        version_name="Highline",
        model_year=2025,
        license_plate="ABC1D23",
        capabilities=caps,
    )
    messages = build_discovery_messages(
        VIN, enable_commands=True, vehicle=vehicle, capabilities=caps
    )
    payload = messages[0].payload
    assert payload["device"]["name"] == "My Car"
    assert payload["device"]["model"] == "Polo"
    assert "Nivus" not in json.dumps([m.payload for m in messages])

    # Explicitly unsupported fuel hides fuel sensors for a BEV.
    bev_caps = VehicleCapabilities(
        powertrain=Powertrain.BEV,
        lock_unlock=True,
        honk=False,
        flash=False,
        engine_start=False,
        engine_stop=False,
        fuel=False,
        electric=True,
        charging=True,
    )
    bev_messages = build_discovery_messages(
        VIN, enable_commands=True, vehicle=vehicle, capabilities=bev_caps
    )
    by_id = {m.topic.split("/")[-2]: m.payload for m in bev_messages}
    assert "fuel_level" not in by_id
    assert "fuel_consumption" not in by_id
    assert "engine_running" not in by_id
    assert "battery_level" in by_id
    assert "range" in by_id
    assert "electric_range" in by_id
    assert "charge_power" in by_id
    assert "charge_time_remaining" in by_id
    assert "charging" in by_id
    assert "plugged_in" in by_id
    # Lock remains (supported); honk/flash/engine buttons are filtered out.
    assert "central_lock" in by_id
    assert not any(
        object_id in by_id
        for object_id in ("honk", "flash", "honk_flash", "engine_start", "engine_stop")
    )


def test_discovery_ev_fields_derived_from_state_without_capabilities(
    sample_payload: dict,
) -> None:
    payload = dict(sample_payload)
    payload.update(
        {
            "battery_level_percent": 80.0,
            "range_km": 320.0,
            "electric_range_km": 310.0,
            "charging": True,
            "plugged_in": True,
            "charge_power_kw": 7.2,
            "charge_time_remaining_minutes": 45.0,
            "engine_running": False,
        }
    )
    state = VehicleState.from_dict(payload)
    messages = build_discovery_messages(VIN, state=state)
    by_id = {m.topic.split("/")[-2]: m.payload for m in messages}
    assert by_id["battery_level"]["value_template"] == "{{ value_json.battery_level_percent }}"
    assert by_id["range"]["unit_of_measurement"] == "km"
    assert by_id["charging"]["device_class"] == "battery_charging"
    assert by_id["plugged_in"]["device_class"] == "plug"
    assert by_id["charge_power"]["unit_of_measurement"] == "kW"
    assert by_id["charge_time_remaining"]["unit_of_measurement"] == "min"
    assert by_id["engine_running"]["device_class"] == "running"
    # Fuel entities remain available from the same state.
    assert "fuel_level" in by_id


def test_discovery_lock_entity_when_commands_enabled() -> None:
    messages = build_discovery_messages(VIN, enable_commands=True)
    assert len(messages) == 16
    locks = [m for m in messages if m.topic.startswith("homeassistant/lock/")]
    assert len(locks) == 1
    topic = locks[0].topic
    payload = locks[0].payload
    topics = topics_for(VIN)
    assert topic == f"homeassistant/lock/meu_vw_{SLUG}/central_lock/config"
    assert payload["command_topic"] == topics.lock_command
    assert payload["payload_lock"] == "LOCK"
    assert payload["payload_unlock"] == "UNLOCK"
    assert payload["state_locked"] == "LOCKED"
    assert payload["state_unlocked"] == "UNLOCKED"
    assert payload["value_template"] == "{{ 'LOCKED' if value_json.doors_locked else 'UNLOCKED' }}"
    assert payload["optimistic"] is False

    buttons = [m for m in messages if m.topic.startswith("homeassistant/button/")]
    assert {m.topic.split("/")[-2] for m in buttons} == {
        "honk",
        "flash",
        "honk_flash",
        "engine_start",
        "engine_stop",
    }
    commanded = set()
    for button in buttons:
        assert button.payload["command_topic"] == topics.command
        assert "state_topic" not in button.payload
        assert button.retain is True
        assert button.payload["device"]["identifiers"] == [topics.node_id]
        commanded.add(button.payload["payload_press"])
    expected_payloads = {
        cmd.value.upper()
        for cmd in VehicleCommand
        if cmd not in (VehicleCommand.LOCK, VehicleCommand.UNLOCK)
    }
    assert commanded == expected_payloads


def test_discovery_ice_sensor_templates_and_attributes() -> None:
    messages = build_discovery_messages(VIN)
    by_id = {message.topic.split("/")[-2]: message.payload for message in messages}
    topics = topics_for(VIN)

    odometer = by_id["odometer"]
    assert odometer["value_template"] == "{{ value_json.odometer_km }}"
    assert odometer["device_class"] == "distance"
    assert odometer["state_class"] == "total_increasing"
    assert odometer["unit_of_measurement"] == "km"
    # full normalized JSON (doors, windows, warnings, location, ...) as attributes
    assert odometer["json_attributes_topic"] == topics.state

    fuel_level = by_id["fuel_level"]
    assert fuel_level["value_template"] == "{{ value_json.fuel_level_percent }}"
    assert fuel_level["unit_of_measurement"] == "%"
    assert fuel_level["icon"] == "mdi:gas-station"
    assert "device_class" not in fuel_level

    fuel_consumption = by_id["fuel_consumption"]
    assert fuel_consumption["value_template"] == "{{ value_json.fuel_consumption_kmpl }}"
    assert fuel_consumption["unit_of_measurement"] == "km/L"
    assert fuel_consumption["icon"] == "mdi:fuel"

    battery_voltage = by_id["battery_voltage"]
    assert battery_voltage["value_template"] == "{{ value_json.battery_voltage }}"
    assert battery_voltage["device_class"] == "voltage"
    assert battery_voltage["unit_of_measurement"] == "V"

    assert by_id["doors_locked"]["device_class"] == "lock"
    assert by_id["doors_open"]["device_class"] == "opening"
    assert by_id["windows_open"]["device_class"] == "opening"
    assert by_id["online"]["device_class"] == "connectivity"
    assert by_id["online"]["value_template"] == "{{ 'ON' if value_json.online else 'OFF' }}"
    assert by_id["engine_running"]["device_class"] == "running"

    tracker = by_id["location"]
    assert tracker["source_type"] == "gps"
    assert tracker["json_attributes_topic"] == topics.location
    assert "state_topic" not in tracker

    # No EV/charging entities for the default ICE/flex fixture.
    all_ids = set(by_id)
    assert not any("charging" in object_id or "battery_level" in object_id for object_id in all_ids)
    assert "tire_pressure" not in all_ids and "outside_temperature" not in all_ids


def test_discovery_custom_prefix_and_version() -> None:
    settings = MqttConfig(base_topic="fleet/vw", discovery_prefix="ha")
    messages = build_discovery_messages(
        VIN, mqtt_config=settings, display_name="My Car", sw_version="9.9.9"
    )
    odometer = next(m for m in messages if m.topic.endswith("/odometer/config"))
    assert odometer.topic == f"ha/sensor/meu_vw_{SLUG}/odometer/config"
    assert odometer.payload["device"]["name"] == "My Car"
    assert odometer.payload["device"]["sw_version"] == "9.9.9"
    assert odometer.payload["origin"]["sw_version"] == "9.9.9"
    assert odometer.payload["state_topic"] == f"fleet/vw/{SLUG}/state"


def _mock_state(fixed_clock) -> VehicleState:
    client = MockVehicleClient(clock=fixed_clock)
    client.login()
    return client.get_telemetry(VIN)


def test_bridge_lifecycle_publishes_discovery_state_availability(fixed_clock) -> None:
    settings = MqttConfig(host="broker.local")
    fake = FakeMqttTransport()
    connection_events: list[bool] = []
    commands: list[tuple[str, VehicleCommand]] = []
    bridge = MqttBridge(
        settings,
        VIN,
        enable_commands=True,
        transport=fake,
        command_handler=lambda vin, cmd: commands.append((vin, cmd)),
        connection_callback=connection_events.append,
    )
    assert bridge.connected is False
    assert bridge.topics == topics_for(VIN)

    bridge.start()
    assert bridge.connected is True
    assert connection_events == [True]
    assert fake.loop_started is True
    assert fake.subscriptions == {
        bridge.topics.lock_command: 1,
        bridge.topics.command: 1,
    }

    expected_discovery = [m.topic for m in bridge.discovery_messages()]
    assert len(expected_discovery) == 16
    assert fake.topics[: len(expected_discovery)] == expected_discovery
    for topic in expected_discovery:
        published = fake.messages_for(topic)
        assert len(published) == 1
        assert published[0].retain is True
        assert published[0].qos == 1
        parsed = json.loads(published[0].payload)
        assert parsed["unique_id"]

    availability = fake.messages_for(bridge.topics.availability)
    assert len(availability) == 1
    assert availability[0].payload == PAYLOAD_ONLINE
    assert availability[0].retain is True

    state = _mock_state(fixed_clock)
    bridge.publish_state(state)
    published_states = fake.messages_for(bridge.topics.state)
    assert len(published_states) == 1
    assert published_states[0].retain is True
    assert published_states[0].payload == state.to_json()
    assert json.loads(published_states[0].payload) == state.to_dict()

    location_messages = fake.messages_for(bridge.topics.location)
    assert len(location_messages) == 1
    assert location_messages[0].retain is True
    assert json.loads(location_messages[0].payload) == {
        "latitude": -23.5505,
        "longitude": -46.6333,
    }

    assert bridge.connected is True
    bridge.stop()
    assert bridge.connected is False
    assert connection_events == [True, False]
    assert fake.loop_stopped is True
    assert fake.disconnected is True
    offline = fake.messages_for(bridge.topics.availability)[-1]
    assert offline.payload == PAYLOAD_OFFLINE
    assert offline.retain is True
    assert offline.wait is True

    published_count = len(fake.published)
    bridge.stop()  # idempotent
    assert len(fake.published) == published_count


def test_bridge_publish_state_rejects_wrong_vin(fixed_clock) -> None:
    state = replace(_mock_state(fixed_clock), vin="OTHER")
    bridge = MqttBridge(MqttConfig(host="broker.local"), VIN, transport=FakeMqttTransport())
    with pytest.raises(ValueError, match="does not match bridge VIN"):
        bridge.publish_state(state)


def test_bridge_skips_location_topic_without_coordinates(fixed_clock, sample_payload) -> None:
    payload = dict(sample_payload)
    payload.pop("latitude")
    payload.pop("longitude")
    payload.pop("location_at")
    state = VehicleState.from_dict(payload)
    fake = FakeMqttTransport()
    bridge = MqttBridge(MqttConfig(host="broker.local"), VIN, transport=fake)
    bridge.start()
    bridge.publish_state(state)
    assert len(fake.messages_for(bridge.topics.state)) == 1
    assert fake.messages_for(bridge.topics.location) == []


def test_bridge_commands_dispatch_and_ignore_invalid(fixed_clock) -> None:
    del fixed_clock
    fake = FakeMqttTransport()
    received: list[tuple[str, VehicleCommand]] = []

    def handler(vin: str, command: VehicleCommand) -> None:
        received.append((vin, command))
        if command is VehicleCommand.UNLOCK:
            raise RuntimeError("simulated failure")

    bridge = MqttBridge(
        MqttConfig(host="broker.local"),
        VIN,
        enable_commands=True,
        transport=fake,
        command_handler=handler,
    )
    bridge.start()
    topic = bridge.topics.lock_command
    command_topic = bridge.topics.command

    fake.simulate_message(topic, b"LOCK")
    assert received == [(VIN, VehicleCommand.LOCK)]

    fake.simulate_message(topic, "unlock")  # handler exception must be swallowed
    assert received[-1] == (VIN, VehicleCommand.UNLOCK)

    fake.simulate_message(command_topic, b"HONK")
    assert received[-1] == (VIN, VehicleCommand.HONK)
    fake.simulate_message(command_topic, b"FLASH")
    assert received[-1] == (VIN, VehicleCommand.FLASH)
    fake.simulate_message(command_topic, b"HONK_FLASH")
    assert received[-1] == (VIN, VehicleCommand.HONK_FLASH)
    fake.simulate_message(command_topic, b"ENGINE_START")
    assert received[-1] == (VIN, VehicleCommand.ENGINE_START)
    fake.simulate_message(command_topic, b"ENGINE_STOP")
    assert received[-1] == (VIN, VehicleCommand.ENGINE_STOP)

    count = len(received)
    fake.simulate_message(topic, b"BEEP")
    fake.simulate_message(topic, b"\xff\xfe")
    assert len(received) == count

    bridge.set_command_handler(None)
    fake.simulate_message(topic, b"LOCK")  # no handler: warning only
    assert len(received) == count

    bridge.set_command_handler(lambda vin, cmd: received.append((vin, cmd)))
    fake.simulate_message(topic, b"LOCK")
    assert len(received) == count + 1


def test_bridge_commands_disabled_does_not_subscribe() -> None:
    fake = FakeMqttTransport()
    handler_calls: list = []
    bridge = MqttBridge(
        MqttConfig(host="broker.local"),
        VIN,
        enable_commands=False,
        transport=fake,
        command_handler=lambda vin, cmd: handler_calls.append((vin, cmd)),
    )
    bridge.start()
    assert fake.subscriptions == {}
    assert all("/lock/" not in topic for topic in fake.topics)
    assert all("/button/" not in topic for topic in fake.topics)


def test_bridge_reconnect_clears_online_and_republishes_discovery(fixed_clock) -> None:
    fake = FakeMqttTransport(auto_connect=False)
    bridge = MqttBridge(MqttConfig(host="broker.local"), VIN, transport=fake)
    bridge.start()
    assert bridge.connected is False
    assert fake.published == []

    state = _mock_state(fixed_clock)
    bridge.publish_state(state)
    assert len(fake.messages_for(bridge.topics.state)) == 1

    assert fake.connect_callback is not None
    fake.connect_callback()
    assert bridge.connected is True
    assert fake.messages_for(bridge.topics.availability)[-1].payload == PAYLOAD_ONLINE
    assert len(fake.messages_for(bridge.topics.state)) == 2
    assert fake.messages_for(bridge.topics.state)[-1].payload == state.to_json()


def test_bridge_default_transport_is_paho_without_connecting() -> None:
    bridge = MqttBridge(MqttConfig(host="broker.local"), VIN)
    assert isinstance(bridge._transport, PahoMqttTransport)
    assert bridge.connected is False


def test_paho_adapter_callbacks_and_subscriptions() -> None:
    settings = MqttConfig(
        host="broker.local",
        port=1883,
        username="user",
        password="pass",
        client_id="paho-test",
    )
    transport = PahoMqttTransport(settings, will_topic=f"meu_vw/{SLUG}/availability")
    received: list[tuple[str, bytes]] = []
    transport.subscribe(
        "meu_vw/test/cmd", lambda topic, payload: received.append((topic, payload)), qos=1
    )

    subscribed_topics: list[tuple[str, int]] = []
    on_connect_calls: list[bool] = []

    class FakePahoClient:
        def subscribe(self, topic: str, qos: int = 0):
            subscribed_topics.append((topic, qos))

    transport._on_connect = lambda: on_connect_calls.append(True)
    good_reason = SimpleNamespace(is_failure=False)
    transport._handle_connect(FakePahoClient(), None, None, good_reason, None)
    assert transport._connected is True
    assert subscribed_topics == [("meu_vw/test/cmd", 1)]
    assert on_connect_calls == [True]

    message = SimpleNamespace(topic="meu_vw/test/cmd", payload=b"LOCK")
    transport._handle_message(None, None, message)
    assert received == [("meu_vw/test/cmd", b"LOCK")]

    # unhandled topic is ignored, not an exception
    transport._handle_message(None, None, SimpleNamespace(topic="other/topic", payload=b"x"))
    assert received == [("meu_vw/test/cmd", b"LOCK")]

    # disconnect + failed connect do not mark connected or fire callback again
    transport._handle_disconnect(None, None, None, SimpleNamespace(), None)
    assert transport._connected is False
    bad_reason = SimpleNamespace(is_failure=True)
    transport._handle_connect(FakePahoClient(), None, None, bad_reason, None)
    assert transport._connected is False
    assert on_connect_calls == [True]
