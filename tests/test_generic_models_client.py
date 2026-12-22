"""Generic model/payload tests for the live Meu VW client."""

from __future__ import annotations

import copy
from datetime import timedelta
from pathlib import Path
from typing import Any

from conftest import FakeHttpTransport
from vwlib.auth import MemorySessionStore, Session
from vwlib.capabilities import Powertrain
from vwlib.client import VwVehicleClient
from vwlib.config import ClientConfig

API_BASE = "https://myvw-core-api.itd.vw.com.br/api/"
CONFIG_URL = API_BASE + "v2/core/configuration/country"
GARAGE_URL = API_BASE + "v2/core/vehicles/garage"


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


def _route_vehicle(
    transport: FakeHttpTransport,
    *,
    vin: str,
    vehicle_id: str,
    garage_item: dict[str, Any],
    config_extra: dict[str, Any] | None = None,
    telemetry: dict[str, Any] | None = None,
    status_data: dict[str, Any] | None = None,
) -> None:
    config: dict[str, Any] = {
        "vehicle": garage_item,
        "modules": {"carnet": True},
        "user": {"email": "driver@example.test"},
        "carnet": {"vehicle": {"vin": vin, "vehicleId": vehicle_id}},
    }
    if telemetry is not None:
        config["telemetry"] = {"status": 1, "data": telemetry}
    if config_extra:
        config.update(config_extra)
    transport.add("GET", CONFIG_URL, json_data=config)
    transport.add("GET", GARAGE_URL, json_data=[garage_item])
    status_url = API_BASE + f"v2/carnet/vehiclesStatus/vehicle/{vehicle_id}"
    transport.add(
        "GET",
        status_url,
        json_data={
            "data": status_data
            or {
                "lockStatus": "LOCKED",
                "exteriorStatus": {
                    "doorStatus": {"frontLeft": "CLOSED", "trunk": "CLOSED"},
                    "windowStatus": {"frontLeft": "CLOSED"},
                },
                "timestamp": "2026-12-22T11:00:00Z",
            }
        },
    )
    online_url = API_BASE + f"v2/carnet/vehiclesStatus/onlinestatus/vehicle/{vehicle_id}"
    location_url = API_BASE + f"v2/carnet/vehiclesStatus/latestLocation/vehicle/{vehicle_id}"
    transport.add("GET", online_url, status=404, json_data={"message": "nope"})
    transport.add("GET", location_url, status=404, json_data={"message": "nope"})


def test_bev_payload_maps_battery_charging_and_capabilities(tmp_path: Path, fixed_clock) -> None:
    vin = "9BWEV00000000001"
    garage = {
        "id": "g1",
        "active": True,
        "vin": vin,
        "vehicleModel": "ID.4",
        "vehicleVersionName": "Pro",
        "vehicleVersionYear": 2025,
        "licensePlate": "EV1A234",
    }
    transport = FakeHttpTransport()
    _route_vehicle(
        transport,
        vin=vin,
        vehicle_id="ev-vehicle-1",
        garage_item=garage,
        telemetry={
            "odometer": "1200",
            "batteryLevel": "78",
            "range": "380",
            "electricRange": "350",
            "charging": "true",
            "pluggedIn": "true",
            "chargePower": "11",
            "chargeTimeRemaining": "45",
            "bateryvoltage": "12.6",
        },
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    info = client.list_vehicles()[0]
    assert info.model == "ID.4"
    assert info.version_name == "Pro"
    assert info.model_year == 2025
    assert info.license_plate == "EV1A234"
    assert info.capabilities.powertrain is Powertrain.BEV
    assert info.capabilities.fuel is False
    assert info.capabilities.electric is True

    state = client.get_telemetry(vin)
    assert state.odometer_km == 1200.0
    assert state.battery_voltage == 12.6
    assert state.battery_level_percent == 78.0
    assert state.range_km == 380.0
    assert state.electric_range_km == 350.0
    assert state.charging is True
    assert state.plugged_in is True
    assert state.charge_power_kw == 11.0
    assert state.charge_time_remaining_minutes == 45.0
    assert state.fuel_level_percent is None

    caps = client.get_capabilities(vin)
    assert caps.powertrain is Powertrain.BEV
    assert caps.fuel is False
    assert caps.electric is True
    assert caps.charging is True


def test_phev_payload_maps_fuel_and_electric_fields(tmp_path: Path, fixed_clock) -> None:
    vin = "9BWPHEV000000001"
    garage = {
        "id": "g2",
        "active": True,
        "vin": vin,
        "vehicleModel": "Tiguan",
        "vehicleVersionName": "eHybrid",
        "vehicleVersionYear": 2025,
        "licensePlate": "PHV1B234",
    }
    transport = FakeHttpTransport()
    _route_vehicle(
        transport,
        vin=vin,
        vehicle_id="phev-vehicle-2",
        garage_item=garage,
        telemetry={
            "odometer": "5000",
            "fuellevel": "65",
            "long_fuel_consumption": "15.2",
            "battery_level": "55",
            "chargingStatus": "NOT_CHARGING",
            "plug_status": "unplugged",
            "bateryvoltage": "12.4",
        },
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client.list_vehicles()
    state = client.get_telemetry(vin)
    assert state.fuel_level_percent == 65.0
    assert state.fuel_consumption_kmpl == 15.2
    assert state.battery_level_percent == 55.0
    assert state.charging is False
    assert state.plugged_in is False
    caps = client.get_capabilities(vin)
    assert caps.powertrain is Powertrain.PHEV
    assert caps.fuel is True
    assert caps.electric is True
    assert caps.charging is True


def test_sparse_unknown_vehicle_parses_without_crashing(tmp_path: Path, fixed_clock) -> None:
    vin = "9BWUNKNOWN000001"
    garage = {
        "id": "g3",
        "active": True,
        "vin": vin,
        "vehicleModel": "Mystery Model",
        "vehicleVersionName": "",
        "vehicleVersionYear": None,
        "licensePlate": "",
    }
    transport = FakeHttpTransport()
    _route_vehicle(
        transport,
        vin=vin,
        vehicle_id="unknown-vehicle-3",
        garage_item=garage,
        telemetry={},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    info = client.list_vehicles()[0]
    assert info.model == "Mystery Model"
    assert info.model_year is None
    state = client.get_telemetry(vin)
    assert state.doors_locked is True
    assert state.fuel_level_percent is None
    assert state.battery_level_percent is None
    caps = client.get_capabilities(vin)
    assert caps.powertrain is Powertrain.UNKNOWN
    assert caps.supports("lock_unlock") is True
    assert caps.supports("engine_start", default=False) is False


def test_status_engine_and_doors_tolerant_values(tmp_path: Path, fixed_clock) -> None:
    vin = "9BWTSI00000000001"
    garage = {
        "id": "g4",
        "active": True,
        "vin": vin,
        "vehicleModel": "T-Cross",
        "vehicleVersionName": "TSI",
        "vehicleVersionYear": 2026,
    }
    transport = FakeHttpTransport()
    status = copy.deepcopy(
        {
            "lockStatus": "LOCKED",
            "exteriorStatus": {
                "doorStatus": {
                    "frontLeft": "OPEN",
                    "frontRight": "CLOSED",
                    "rearLeft": "CLOSED",
                    "rearRight": "CLOSED",
                    "tailgate": "CLOSED",
                },
                "windowStatus": {"frontLeft": "CLOSED", "sunRoof": "OPEN"},
            },
            "engineStatus": "STOPPED",
            "timestamp": "2026-12-22T11:00:00Z",
        }
    )
    _route_vehicle(
        transport,
        vin=vin,
        vehicle_id="tsi-vehicle-4",
        garage_item=garage,
        telemetry={"fuellevel": "42", "odometer": "900"},
        status_data=status,
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client.list_vehicles()
    state = client.get_telemetry(vin)
    assert state.doors_locked is True
    assert state.doors_open["frontLeft"] is True
    assert "tailgate" in state.doors_open
    assert state.windows_open["sunRoof"] is True
    assert state.engine_running is False
    assert state.fuel_level_percent == 42.0
    assert client.get_capabilities(vin).powertrain is Powertrain.ICE
