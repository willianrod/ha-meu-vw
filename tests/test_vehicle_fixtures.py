"""Fixture-driven tests across distinct Meu VW vehicle models/payload shapes."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeHttpTransport
from vwlib.auth import MemorySessionStore, Session
from vwlib.capabilities import Powertrain
from vwlib.client import ApiError, VwVehicleClient
from vwlib.config import ClientConfig

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "vehicle_models"
API_BASE = "https://myvw-core-api.itd.vw.com.br/api/"
CONFIG_URL = API_BASE + "v2/core/configuration/country"
GARAGE_URL = API_BASE + "v2/core/vehicles/garage"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def build_transport(fixture: dict[str, Any]) -> FakeHttpTransport:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=fixture["country_config"])
    transport.add("GET", GARAGE_URL, json_data=[fixture["garage_item"]])
    carnet = fixture["country_config"].get("carnet") or {}
    vehicle_id = ((carnet.get("vehicle") or {}).get("vehicleId")) if carnet else None
    base = API_BASE + "v2/carnet/"
    if not vehicle_id:
        transport.add(
            "GET",
            lambda url: "/v2/carnet/user/" in url,
            status=404,
            json_data={"message": "not found"},
        )
        transport.add(
            "GET",
            base + "garage",
            status=404,
            json_data={"message": "not found"},
        )
        transport.add(
            "GET",
            lambda url: "/v2/carnet/vehicles/vin/" in url,
            status=404,
            json_data={"message": "not found"},
        )
    if vehicle_id:
        transport.add(
            "GET",
            base + f"vehiclesStatus/vehicle/{vehicle_id}",
            json_data=fixture["carnet_status"],
        )
        if fixture.get("carnet_online") is not None:
            transport.add(
                "GET",
                base + f"vehiclesStatus/onlinestatus/vehicle/{vehicle_id}",
                json_data=fixture["carnet_online"],
            )
        else:
            transport.add(
                "GET",
                base + f"vehiclesStatus/onlinestatus/vehicle/{vehicle_id}",
                status=404,
                json_data={"message": "not found"},
            )
        if fixture.get("carnet_latest_location") is not None:
            transport.add(
                "GET",
                base + f"vehiclesStatus/latestLocation/vehicle/{vehicle_id}",
                json_data=fixture["carnet_latest_location"],
            )
        else:
            transport.add(
                "GET",
                base + f"vehiclesStatus/latestLocation/vehicle/{vehicle_id}",
                status=404,
                json_data={"message": "not found"},
            )
    return transport


def make_client(tmp_path: Path, fixed_clock, transport: FakeHttpTransport) -> VwVehicleClient:
    now = fixed_clock()
    store = MemorySessionStore(
        Session(
            access_token="stored-access",
            refresh_token="stored-refresh",
            expires_at=now + timedelta(hours=1),
            id_token="stored-id",
        )
    )
    return VwVehicleClient(
        ClientConfig(data_dir=tmp_path),
        session_store=store,
        http_session=transport.session(),
        clock=fixed_clock,
        sleep=lambda _s: None,
    )


@pytest.mark.parametrize(
    ("name", "model", "powertrain", "engine_start", "telemetry", "honk"),
    [
        ("nivus_flex_2025.json", "Nivus", Powertrain.FLEX, True, True, True),
        ("tcross_tsi_suv_2024.json", "T-Cross", Powertrain.FLEX, False, True, True),
        ("golf_gti_2023.json", "Golf", Powertrain.FLEX, True, True, True),
        ("saveiro_pickup_2024.json", "Saveiro", Powertrain.FLEX, False, False, True),
        ("id4_bev_2025.json", "ID.4", Powertrain.BEV, False, False, True),
        ("tiguan_ehybrid_phev_2025.json", "Tiguan", Powertrain.PHEV, True, True, True),
    ],
)
def test_vehicle_fixture_capabilities_and_telemetry(
    tmp_path: Path,
    fixed_clock,
    name: str,
    model: str,
    powertrain: Powertrain,
    engine_start: bool,
    telemetry: bool,
    honk: bool,
) -> None:
    fixture = load_fixture(name)
    transport = build_transport(fixture)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    vehicles = client.list_vehicles()
    assert len(vehicles) == 1
    info = vehicles[0]
    assert info.model == model
    assert info.capabilities.powertrain is powertrain
    assert info.capabilities.engine_start is engine_start
    assert info.capabilities.telemetry is telemetry
    assert info.capabilities.honk is honk
    assert info.capabilities.lock_unlock is True

    state = client.get_telemetry(info.vin)
    assert state.vin == info.vin
    assert state.doors_locked is not None
    assert state.odometer_km is not None
    status_data = fixture["carnet_status"]["data"]
    assert state.odometer_km == float(status_data["currentMileage"])
    if powertrain is Powertrain.BEV:
        assert state.fuel_level_percent is None
        assert info.capabilities.fuel is False
        assert info.capabilities.electric is True
    else:
        assert state.fuel_level_percent == float(status_data["powerStatus"]["fuelPercentRemaining"])
        assert state.range_km == float(status_data["powerStatus"]["cruiseRange"])
        assert info.capabilities.fuel is True
        if powertrain is Powertrain.PHEV:
            assert info.capabilities.electric is True
        else:
            assert info.capabilities.electric is False

    if name in ("id4_bev_2025.json", "tiguan_ehybrid_phev_2025.json"):
        # The fixtures deliberately keep the speculative EV block separate;
        # neither APK contains traction-battery/charging fields.
        assert state.battery_level_percent is None
        assert state.charging is None
    caps = client.get_capabilities(info.vin)
    assert caps.powertrain is powertrain
    assert caps.telemetry is telemetry


def test_golf_unsupported_sunroof_and_trunk_open(tmp_path: Path, fixed_clock) -> None:
    fixture = load_fixture("golf_gti_2023.json")
    client = make_client(tmp_path, fixed_clock, build_transport(fixture))
    client.login()
    vin = fixture["garage_item"]["vin"]
    client.list_vehicles()
    state = client.get_telemetry(vin)
    assert state.doors_locked is False
    assert state.doors_open["trunk"] is True
    assert "sunRoof" not in state.windows_open


def test_saveiro_telemetry_inactive_still_uses_status_fields(tmp_path: Path, fixed_clock) -> None:
    fixture = load_fixture("saveiro_pickup_2024.json")
    client = make_client(tmp_path, fixed_clock, build_transport(fixture))
    client.login()
    vin = fixture["garage_item"]["vin"]
    client.list_vehicles()
    state = client.get_telemetry(vin)
    assert state.odometer_km == 42210.0
    assert state.fuel_level_percent == 38.0
    assert state.fuel_consumption_kmpl == 10.1
    assert state.range_km == 266.0
    assert state.battery_voltage is None


def test_legacy_sparse_model_list_and_capability_fallback(tmp_path: Path, fixed_clock) -> None:
    fixture = load_fixture("legacy_sparse_model.json")
    client = make_client(tmp_path, fixed_clock, build_transport(fixture))
    client.login()
    info = client.list_vehicles()[0]
    assert info.model == "Gol"
    assert info.model_year == 2019
    caps = client.get_capabilities(info.vin)
    assert caps.lock_unlock is False
    assert caps.honk is False
    assert caps.flash is False
    assert caps.engine_start is False
    assert caps.telemetry is False
    # No Carnet id in the sparse payload: a clear error, not a crash.
    with pytest.raises(ApiError):
        client.get_telemetry(info.vin)
