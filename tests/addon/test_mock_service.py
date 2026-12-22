"""End-to-end mock mode tests: mock client, service, MQTT stub, CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from ha_meu_vw_addon.config import AddonConfig, MqttConfig, build_config
from ha_meu_vw_addon.main import main
from ha_meu_vw_addon.mqtt_bridge import PAYLOAD_OFFLINE, PAYLOAD_ONLINE
from ha_meu_vw_addon.service import MeuVwService, build_status_board, compute_backoff
from vwlib.auth import AuthError
from vwlib.client import CommandResult, VehicleClient, VehicleCommand, VehicleInfo
from vwlib.mock import MOCK_NICKNAME, MOCK_VIN, MockVehicleClient
from vwlib.models import VehicleState

from .conftest import ADDON_ROOT, FakeMqttTransport

VIN = MOCK_VIN
SLUG = "vwmock00000000001"


class FailingClient(VehicleClient):
    """Client whose login always fails, for retry/backoff tests."""

    def __init__(self, *, vehicles: list[VehicleInfo] | None = None) -> None:
        self.vehicles = vehicles or []
        self.login_attempts = 0

    def login(self) -> None:
        self.login_attempts += 1
        raise AuthError("backend unavailable")

    def list_vehicles(self) -> list[VehicleInfo]:
        return list(self.vehicles)

    def get_telemetry(self, vin: str) -> VehicleState:
        raise AuthError("backend unavailable")

    def send_command(self, vin: str, command: VehicleCommand, **kwargs) -> CommandResult:
        del vin, command, kwargs
        return CommandResult(False, "unavailable")


class TelemetryFailingClient(VehicleClient):
    """Client that logs in but fails telemetry polls."""

    def login(self) -> None:
        return None

    def list_vehicles(self) -> list[VehicleInfo]:
        return [VehicleInfo(vin=VIN)]

    def get_telemetry(self, vin: str) -> VehicleState:
        raise RuntimeError("vehicle asleep")

    def send_command(self, vin: str, command: VehicleCommand, **kwargs) -> CommandResult:
        del vin, command, kwargs
        return CommandResult(False, "unavailable")


def _mock_config(tmp_path: Path, **extra) -> AddonConfig:
    options = {"mock": True, "username": "", "password": ""}
    options.update(extra)
    return build_config(options, runtime={"data_dir": str(tmp_path)}).validate()


def test_mock_client_lifecycle(fixed_clock, sample_payload) -> None:
    client = MockVehicleClient(clock=fixed_clock)
    with pytest.raises(AuthError, match="not logged in"):
        client.list_vehicles()
    with pytest.raises(AuthError, match="not logged in"):
        client.get_telemetry(VIN)

    client.login()
    assert client.auth.login_calls == 1
    vehicles = client.list_vehicles()
    assert [vehicle.vin for vehicle in vehicles] == [VIN]
    assert vehicles[0].nickname == MOCK_NICKNAME
    assert vehicles[0].model
    assert vehicles[0].capabilities == client.get_capabilities(VIN)

    state = client.get_telemetry(VIN)
    assert state.vin == VIN
    assert state.fuel_level_percent == sample_payload["fuel_level_percent"]
    assert state.odometer_km == sample_payload["odometer_km"]
    assert state.fuel_consumption_kmpl == sample_payload["fuel_consumption_kmpl"]
    assert state.battery_voltage == sample_payload["battery_voltage"]
    assert state.warnings == ("Service due soon",)
    assert state.captured_at == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="unknown vehicle VIN"):
        client.get_telemetry("OTHER")
    with pytest.raises(ValueError, match="unknown vehicle VIN"):
        client.send_command("OTHER", VehicleCommand.LOCK)

    result = client.send_command(VIN, VehicleCommand.UNLOCK)
    assert result == CommandResult(True, "unlock simulated")
    assert client.get_telemetry(VIN).doors_locked is False
    assert client.command_history == [(VIN, VehicleCommand.UNLOCK)]

    result = client.send_command(VIN, VehicleCommand.LOCK)
    assert result.success is True
    assert client.get_telemetry(VIN).doors_locked is True
    assert client.command_history[-1] == (VIN, VehicleCommand.LOCK)


def test_mock_client_extra_commands(fixed_clock) -> None:
    client = MockVehicleClient(clock=fixed_clock, spin="2468")
    client.login()
    for command in (
        VehicleCommand.HONK,
        VehicleCommand.FLASH,
        VehicleCommand.HONK_FLASH,
    ):
        result = client.send_command(VIN, command)
        assert result.success is True
        assert client.command_history[-1] == (VIN, command)

    rejected = client.send_command(VIN, VehicleCommand.ENGINE_START, spin="0000")
    assert rejected.success is False
    result = client.send_command(VIN, VehicleCommand.ENGINE_START, spin="2468")
    assert result.success is True
    assert client.get_telemetry(VIN).engine_running is True
    result = client.send_command(VIN, VehicleCommand.ENGINE_STOP)
    assert result.success is True
    assert client.get_telemetry(VIN).engine_running is False


def test_mock_client_custom_vin_and_clock(fixed_clock) -> None:
    client = MockVehicleClient(vin="CUSTOMVIN", clock=fixed_clock)
    client.login()
    assert client.list_vehicles()[0].vin == "CUSTOMVIN"
    assert client.get_telemetry("CUSTOMVIN").vin == "CUSTOMVIN"


def test_mock_e2e_service_mqtt_discovery_commands_shutdown(tmp_path: Path, fixed_clock) -> None:
    config = _mock_config(
        tmp_path,
        enable_commands=True,
        spin="2468",
        mqtt_host="broker.local",
        poll_interval=30,
    )
    mqtt_settings = config.mqtt
    board = build_status_board(config, mqtt_settings)
    transports: list[FakeMqttTransport] = []

    def factory(settings: MqttConfig, vin: str, enable_commands: bool) -> FakeMqttTransport:
        assert settings == mqtt_settings
        assert vin == VIN
        assert enable_commands is True
        transport = FakeMqttTransport()
        transports.append(transport)
        return transport

    mock_client = MockVehicleClient(clock=fixed_clock, spin="2468")
    service = MeuVwService(
        config,
        mock_client,
        board,
        mqtt_settings=mqtt_settings,
        transport_factory=factory,
    )
    assert service.initialize() is True
    assert service.vin == VIN
    assert len(transports) == 1
    transport = transports[0]
    assert service.bridge is not None
    topics = service.bridge.topics

    # board reflects login, vehicle, MQTT connection
    snapshot = board.snapshot()
    assert snapshot["mode"] == "mock"
    assert snapshot["vin"] == VIN
    assert snapshot["login_ok"] is True
    assert snapshot["mqtt_enabled"] is True
    assert snapshot["mqtt_connected"] is True
    assert snapshot["commands_enabled"] is True

    # discovery was published retained with lock/button commands and tracker
    discovery_topics = [m.topic for m in service.bridge.discovery_messages()]
    assert len(discovery_topics) == 16
    assert transport.topics[: len(discovery_topics)] == discovery_topics
    assert f"homeassistant/lock/meu_vw_{SLUG}/central_lock/config" in discovery_topics
    assert f"homeassistant/button/meu_vw_{SLUG}/honk/config" in discovery_topics
    assert f"homeassistant/button/meu_vw_{SLUG}/engine_start/config" in discovery_topics
    assert f"homeassistant/device_tracker/meu_vw_{SLUG}/location/config" in discovery_topics
    assert transport.payloads_for(topics.availability) == [PAYLOAD_ONLINE]
    assert transport.subscriptions == {
        topics.lock_command: 1,
        topics.command: 1,
    }

    # first poll publishes normalized state and the GPS location payload
    assert service.poll_once() is True
    snapshot = board.snapshot()
    assert snapshot["poll_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["last_poll_at"] is not None
    assert snapshot["vehicle"]["vin"] == VIN
    assert snapshot["vehicle"]["fuel_level_percent"] == 62.0
    assert snapshot["vehicle"]["odometer_km"] == 12345.6
    state_messages = transport.messages_for(topics.state)
    assert len(state_messages) == 1
    assert state_messages[0].retain is True
    assert json.loads(state_messages[0].payload) == snapshot["vehicle"]
    location_messages = transport.messages_for(topics.location)
    assert len(location_messages) == 1
    assert location_messages[0].retain is True
    assert json.loads(location_messages[0].payload) == {
        "latitude": -23.5505,
        "longitude": -46.6333,
    }

    # command arrival updates the mock state and republishes state
    transport.simulate_message(topics.lock_command, b"UNLOCK")
    assert mock_client.command_history[-1] == (VIN, VehicleCommand.UNLOCK)
    assert board.snapshot()["vehicle"]["doors_locked"] is False
    assert board.snapshot()["poll_count"] == 2
    latest_state = json.loads(transport.payloads_for(topics.state)[-1])
    assert latest_state["doors_locked"] is False

    transport.simulate_message(topics.lock_command, b"LOCK")
    assert mock_client.command_history[-1] == (VIN, VehicleCommand.LOCK)
    latest_state = json.loads(transport.payloads_for(topics.state)[-1])
    assert latest_state["doors_locked"] is True

    # generic command topic dispatches honk/flash and engine start/stop (SPIN)
    transport.simulate_message(topics.command, b"HONK_FLASH")
    assert mock_client.command_history[-1] == (VIN, VehicleCommand.HONK_FLASH)
    transport.simulate_message(topics.command, b"ENGINE_START")
    assert board.snapshot()["vehicle"]["engine_running"] is True
    transport.simulate_message(topics.command, b"ENGINE_STOP")
    assert board.snapshot()["vehicle"]["engine_running"] is False
    assert mock_client.command_history[-1] == (VIN, VehicleCommand.ENGINE_STOP)

    # invalid payload is ignored
    before = len(transport.published)
    transport.simulate_message(topics.lock_command, b"NOPE")
    assert len(transport.published) == before

    # shutdown publishes offline availability and disconnects
    service.shutdown()
    assert board.snapshot()["mqtt_connected"] is False
    assert transport.payloads_for(topics.availability)[-1] == PAYLOAD_OFFLINE
    assert transport.loop_stopped is True
    assert transport.disconnected is True
    assert service.bridge is None
    service.shutdown()  # idempotent


def test_service_without_mqtt_polls_and_shuts_down(tmp_path: Path, fixed_clock) -> None:
    config = _mock_config(tmp_path)
    board = build_status_board(config, None)
    client = MockVehicleClient(clock=fixed_clock)
    service = MeuVwService(config, client, board, mqtt_settings=None)
    assert service.initialize() is True
    assert service.bridge is None
    assert service.poll_once() is True
    snapshot = board.snapshot()
    assert snapshot["mqtt_enabled"] is False
    assert snapshot["poll_count"] == 1
    assert snapshot["vehicle"]["fuel_level_percent"] == 62.0
    service.shutdown()


def test_service_login_failure_and_backoff(tmp_path: Path) -> None:
    config = _mock_config(tmp_path, poll_interval=60)
    board = build_status_board(config, None)
    failing = FailingClient()
    service = MeuVwService(config, failing, board, mqtt_settings=None)
    assert service.initialize() is False
    assert service.vin is None
    assert failing.login_attempts == 1
    snapshot = board.snapshot()
    assert snapshot["login_ok"] is False
    assert "login failed" in snapshot["last_error"]
    assert "backend unavailable" in snapshot["last_error"]

    assert service.poll_once() is False
    assert failing.login_attempts == 2
    ok, message = service.test_login()
    assert ok is False
    assert "backend unavailable" in message

    assert compute_backoff(0, 300) == 300
    assert compute_backoff(1, 300) == 300
    assert compute_backoff(2, 300) == 600
    assert compute_backoff(3, 300) == 1200
    assert compute_backoff(5, 300) == 3600  # capped at one hour
    assert compute_backoff(100, 300) == 3600
    assert compute_backoff(1, 30) == 30
    assert compute_backoff(2, 30) == 60


def test_service_telemetry_failure_keeps_last_state(tmp_path: Path, fixed_clock) -> None:
    config = _mock_config(tmp_path)
    board = build_status_board(config, None)
    board.record_poll(
        VehicleState.from_dict(
            {
                "vin": VIN,
                "captured_at": "2026-12-21T12:00:00Z",
                "fuel_level_percent": 50.0,
            }
        )
    )
    service = MeuVwService(config, TelemetryFailingClient(), board, mqtt_settings=None)
    assert service.poll_once() is False
    snapshot = board.snapshot()
    assert "telemetry poll failed" in snapshot["last_error"]
    assert "vehicle asleep" in snapshot["last_error"]
    assert snapshot["vehicle"]["fuel_level_percent"] == 50.0
    assert snapshot["poll_count"] == 1


def test_service_configured_vin_not_found(tmp_path: Path) -> None:
    config = _mock_config(tmp_path, vin="NOTTHERE")
    board = build_status_board(config, None)
    client = MockVehicleClient()
    service = MeuVwService(config, client, board, mqtt_settings=None)
    assert service.initialize() is False
    assert service.vin is None
    error = board.snapshot()["last_error"]
    assert "NOTTHERE" in error
    assert "available" in error
    assert VIN in error


def test_service_selects_configured_vin(tmp_path: Path) -> None:
    config = _mock_config(tmp_path, vin=VIN.lower())
    board = build_status_board(config, None)
    service = MeuVwService(config, MockVehicleClient(), board, mqtt_settings=None)
    assert service.initialize() is True
    assert service.vin == VIN


def test_service_test_login_success(tmp_path: Path) -> None:
    config = _mock_config(tmp_path)
    board = build_status_board(config, None)
    client = MockVehicleClient()
    service = MeuVwService(config, client, board, mqtt_settings=None)
    assert service.test_login() == (True, "authenticated")
    assert client.auth.login_calls == 1


def test_service_run_exits_when_stop_event_already_set(tmp_path: Path, fixed_clock) -> None:
    config = _mock_config(tmp_path)
    board = build_status_board(config, None)
    service = MeuVwService(config, MockVehicleClient(clock=fixed_clock), board, mqtt_settings=None)
    stop_event = threading.Event()
    stop_event.set()
    service.run(stop_event)
    # initial poll still happens before checking stop_event
    assert board.snapshot()["poll_count"] == 1
    service.shutdown()


def test_cli_mock_once(capsys) -> None:
    assert main(["--mock", "--once"]) == 0
    captured = capsys.readouterr()
    assert "Mode: mock" in captured.out
    assert "Normalized state:" in captured.out
    assert '"fuel_level_percent": 62.0' in captured.out
    assert '"odometer_km": 12345.6' in captured.out
    assert '"warnings": [' in captured.out
    assert f"MQTT state topic: meu_vw/{SLUG}/state" in captured.out
    assert f"MQTT location topic: meu_vw/{SLUG}/location" in captured.out
    assert 'MQTT location payload: {"latitude":-23.5505,"longitude":-46.6333}' in captured.out
    assert f"MQTT availability topic: meu_vw/{SLUG}/availability" in captured.out
    assert f"homeassistant/sensor/meu_vw_{SLUG}/odometer/config" in captured.out
    assert f"homeassistant/device_tracker/meu_vw_{SLUG}/location/config" in captured.out
    assert f"homeassistant/lock/meu_vw_{SLUG}/central_lock/config" not in captured.out
    assert f"homeassistant/button/meu_vw_{SLUG}/honk/config" not in captured.out
    assert "soc_percent" not in captured.out
    assert "vw_nivus" not in captured.out
    assert "Dry run: no MQTT connection was opened." in captured.out
    assert "Traceback" not in captured.err


def test_cli_mock_once_with_commands_and_options_file(tmp_path: Path, capsys) -> None:
    options = tmp_path / "options.json"
    options.write_text(
        json.dumps({"mock": True, "enable_commands": True, "vin": "VWCLI"}),
        encoding="utf-8",
    )
    assert main(["--options", str(options), "--once"]) == 0
    captured = capsys.readouterr()
    assert "VIN: VWCLI" in captured.out
    assert "homeassistant/lock/meu_vw_vwcli/central_lock/config" in captured.out
    assert "homeassistant/button/meu_vw_vwcli/honk/config" in captured.out
    assert "homeassistant/button/meu_vw_vwcli/engine_start/config" in captured.out
    assert "homeassistant/device_tracker/meu_vw_vwcli/location/config" in captured.out


def test_cli_live_once_without_credentials_fails_cleanly(capsys) -> None:
    assert main(["--once"]) == 2
    captured = capsys.readouterr()
    assert "configuration error" in captured.err
    assert "username and password are required" in captured.err
    assert captured.out == ""


def test_cli_live_once_reports_auth_error_without_network(monkeypatch, capsys) -> None:
    from vwlib.client import VwVehicleClient

    def failing_login(self) -> None:
        raise AuthError("simulated authentication failure")

    monkeypatch.setenv("HA_MEU_VW_USERNAME", "user")
    monkeypatch.setenv("HA_MEU_VW_PASSWORD", "pw")
    monkeypatch.setenv("HA_MEU_VW_VIN", "VW1")
    monkeypatch.setattr(VwVehicleClient, "login", failing_login)
    assert main(["--once"]) == 1
    captured = capsys.readouterr()
    assert "simulated authentication failure" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_module_invocation_once() -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HA_MEU_VW_") and key != "SUPERVISOR_TOKEN"
    }
    env["PYTHONPATH"] = str(ADDON_ROOT / "app")
    result = subprocess.run(
        [sys.executable, "-m", "ha_meu_vw_addon", "--mock", "--once"],
        cwd=ADDON_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Normalized state:" in result.stdout
    assert "Dry run: no MQTT connection was opened." in result.stdout
