"""Tests for the mock backend and client factory."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from vwlib.auth import AuthError
from vwlib.capabilities import Powertrain
from vwlib.client import CommandResult, VehicleCommand, create_client
from vwlib.config import ClientConfig
from vwlib.mock import MOCK_NICKNAME, MOCK_VIN, MockVehicleClient


def test_mock_lifecycle_and_all_commands(fixed_clock, sample_payload) -> None:
    client = MockVehicleClient(clock=fixed_clock)
    with pytest.raises(AuthError):
        client.list_vehicles()
    client.login()
    vehicles = client.list_vehicles()
    assert len(vehicles) == 1
    assert vehicles[0].vin == MOCK_VIN
    assert vehicles[0].nickname == MOCK_NICKNAME
    assert vehicles[0].capabilities.honk is True

    state = client.get_telemetry(MOCK_VIN)
    assert state.fuel_level_percent == sample_payload["fuel_level_percent"]
    assert state.captured_at == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    assert client.send_command(MOCK_VIN, VehicleCommand.UNLOCK).success is True
    assert client.get_telemetry(MOCK_VIN).doors_locked is False
    client.send_command(MOCK_VIN, VehicleCommand.LOCK)
    assert client.get_telemetry(MOCK_VIN).doors_locked is True

    for command in (
        VehicleCommand.HONK,
        VehicleCommand.FLASH,
        VehicleCommand.HONK_FLASH,
        VehicleCommand.ENGINE_STOP,
    ):
        result = client.send_command(MOCK_VIN, command)
        assert isinstance(result, CommandResult)
        assert result.success is True

    rejected = client.send_command(MOCK_VIN, VehicleCommand.ENGINE_START, spin="wrong")
    assert rejected.success is True  # no configured spin in mock by default

    strict = MockVehicleClient(clock=fixed_clock, spin="1234")
    strict.login()
    assert strict.send_command(MOCK_VIN, VehicleCommand.ENGINE_START, spin="0000").success is False
    assert strict.send_command(MOCK_VIN, VehicleCommand.ENGINE_START, spin="1234").success is True
    assert strict.get_telemetry(MOCK_VIN).engine_running is True


def test_mock_ev_fixture_capabilities(fixed_clock) -> None:
    fixture = {
        "vin": "9BWEV00000000001",
        "captured_at": "2026-12-22T12:00:00Z",
        "odometer_km": 100.0,
        "battery_voltage": 12.6,
        "battery_level_percent": 80.0,
        "range_km": 400.0,
        "charging": True,
        "plugged_in": True,
        "doors_locked": True,
    }
    client = MockVehicleClient(clock=fixed_clock, fixture=fixture)
    client.login()
    caps = client.get_capabilities("9BWEV00000000001")
    assert caps.powertrain is Powertrain.BEV
    assert caps.fuel is False
    assert caps.electric is True
    assert caps.charging is True


def test_mock_construction_defers_fixture_read_until_first_call(monkeypatch) -> None:
    import vwlib.mock as mock_module

    calls: list[int] = []
    original = mock_module.load_sample_payload

    def tracking_load() -> dict:
        calls.append(1)
        return original()

    monkeypatch.setattr(mock_module, "load_sample_payload", tracking_load)
    client = MockVehicleClient()
    assert calls == []
    client.login()
    assert calls == []
    vehicles = client.list_vehicles()
    assert len(calls) == 1
    assert vehicles[0].vin == MOCK_VIN


def test_client_factory_selects_mock_or_live(tmp_path) -> None:
    mock_client = create_client(ClientConfig(mock=True, vin="VINMOCK"))
    mock_client.login()
    assert isinstance(mock_client, MockVehicleClient)
    assert mock_client.get_telemetry("VINMOCK").vin == "VINMOCK"

    live_client = create_client(ClientConfig(username="u", password="p", data_dir=tmp_path))
    live_client.close()
