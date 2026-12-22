"""Multi-vehicle account tests for the live Meu VW client."""

from __future__ import annotations

import json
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
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "vehicle_models"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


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


def test_multi_vehicle_discovery_resolution_and_per_vehicle_data(
    tmp_path: Path, fixed_clock
) -> None:
    nivus = load_fixture("nivus_flex_2025.json")
    id4 = load_fixture("id4_bev_2025.json")
    nivus_vin = nivus["garage_item"]["vin"]
    id4_vin = id4["garage_item"]["vin"]
    nivus_id = nivus["country_config"]["carnet"]["vehicle"]["vehicleId"]
    id4_id = "carnet-id4-resolved-by-vin"

    config = nivus["country_config"]
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config)
    transport.add(
        "GET",
        GARAGE_URL,
        json_data=[nivus["garage_item"], id4["garage_item"]],
    )
    # Carnet garage has no entry for the second car; it must resolve through
    # the confirmed GET v2/carnet/vehicles/vin/{VIN} endpoint.
    transport.add(
        "GET",
        API_BASE + "v2/carnet/user/driver%40example.test",
        json_data={"data": {"email": "driver@example.test"}},
    )
    transport.add("GET", API_BASE + "v2/carnet/garage", json_data={"data": {}})
    transport.add(
        "GET",
        API_BASE + f"v2/carnet/vehicles/vin/{id4_vin}",
        json_data={
            "data": {"vehicles": [{"vin": id4_vin, "vehicleId": id4_id, "vehicleModel": "ID.4"}]}
        },
    )
    for vehicle_id, fixture in ((nivus_id, nivus), (id4_id, id4)):
        base = API_BASE + "v2/carnet/"
        transport.add(
            "GET",
            base + f"vehiclesStatus/vehicle/{vehicle_id}",
            json_data=fixture["carnet_status"],
        )
        transport.add(
            "GET",
            base + f"vehiclesStatus/onlinestatus/vehicle/{vehicle_id}",
            json_data=fixture["carnet_online"],
        )
        transport.add(
            "GET",
            base + f"vehiclesStatus/latestLocation/vehicle/{vehicle_id}",
            json_data=fixture["carnet_latest_location"],
        )

    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    vehicles = client.list_vehicles()
    assert [v.vin for v in vehicles] == [nivus_vin, id4_vin]
    assert [v.model for v in vehicles] == ["Nivus", "ID.4"]
    assert vehicles[0].capabilities.powertrain is Powertrain.FLEX
    assert vehicles[0].capabilities.engine_start is True
    # Active-car privileges (Nivus) must not leak into the ID.4.
    assert vehicles[1].capabilities.powertrain is Powertrain.BEV
    assert vehicles[1].capabilities.fuel is False
    assert vehicles[1].capabilities.electric is True
    assert vehicles[1].capabilities.engine_start is not True
    assert vehicles[1].capabilities.honk is not True

    nivus_state = client.get_telemetry(nivus_vin)
    id4_state = client.get_telemetry(id4_vin)
    assert nivus_state.odometer_km == 18450.0
    assert nivus_state.fuel_level_percent == 62.0
    assert id4_state.odometer_km == 6420.0
    # Active Nivus telemetry must not leak into the ID.4.
    assert id4_state.fuel_level_percent is None
    assert id4_state.battery_voltage is None
    assert id4_state.doors_locked is True

    # Per-vehicle capabilities stay independent after polling.
    assert client.get_capabilities(nivus_vin).powertrain is Powertrain.FLEX
    id4_caps = client.get_capabilities(id4_vin)
    assert id4_caps.powertrain is Powertrain.BEV
    assert id4_caps.fuel is False
    assert id4_caps.engine_start is not True

    # The by-VIN lookup was actually used for the second car.
    assert any("/v2/carnet/vehicles/vin/" in (request.url or "") for request in transport.requests)
