"""Tests for SOB service enrichment and trip statistics (synthetic fixtures)."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import FakeHttpTransport
from vwlib.auth import AuthClient, MemorySessionStore, Session
from vwlib.client import (
    DEALER_API_BASE_URL,
    SOB_API_BASE_URL,
    ZAPAY_URL,
    VwVehicleClient,
)
from vwlib.config import ClientConfig

CORE_BASE = "https://myvw-core-api.itd.vw.com.br/api/"
VIN = "9BWSYNTHETIC00001"
VEHICLE_ID = "trip-vehicle-synthetic"
CONFIG_URL = CORE_BASE + "v2/core/configuration/country"
STATUS_URL = CORE_BASE + f"v2/carnet/vehiclesStatus/vehicle/{VEHICLE_ID}"
ONLINE_URL = CORE_BASE + f"v2/carnet/vehiclesStatus/onlinestatus/vehicle/{VEHICLE_ID}"
LOCATION_URL = CORE_BASE + f"v2/carnet/vehiclesStatus/latestLocation/vehicle/{VEHICLE_ID}"
MAINTENANCE_URL = SOB_API_BASE_URL + "v1/service-package/maintenance/detailed/157590/3/3"
OFFERS_URL = SOB_API_BASE_URL + "v1/service-package/offers/157590/0067"
DEALER_URL = DEALER_API_BASE_URL + "v1/dealers/byCode/0067"

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


class MutableClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **kwargs: Any) -> None:
        self.moment = self.moment + timedelta(**kwargs)


def make_config(
    *,
    include_trips: bool = True,
    schedule: bool = True,
    feature_capability: str = "AVAILABLE",
    feature_subscription: str = "AVAILABLE",
    sob_model_code: Any = 157590,
    dealer_region: Any = 3,
    next_title: str = "Terceira revisão",
) -> dict[str, Any]:
    sob: dict[str, Any] = {
        "nextService": {
            "km": 27604,
            "date": "2027-12-03",
            "revisionType": "REVISION_NORMAL",
            "title": next_title,
        },
        "vehicleBefore2020": False,
        "hasAutomaticRevisions": True,
        "modelCodeId": sob_model_code,
        "hasWarrantySeal": True,
        "hasCertificateService": True,
        "warrantyDetail": {
            "type": "STANDARD",
            "limitMonth": 36,
            "limitWarrantyDate": "28-02-2028",
            "hasWarranty": True,
            "warrantyStatus": "HAS_WARRANTY",
            "extendedWarrantyMonth": 0,
        },
        "revalidateDetail": {"status": "NOT_APPLICABLE"},
        "revisionPlannedDetail": {
            "revisions": "Nivus",
            "revisionCount": 3,
            "startDate": None,
            "endDate": None,
        },
        "automaticVehicleHistorical": [
            {
                "title": "Segunda revisão",
                "date": "2026-12-03",
                "odometer": 17604,
                "revalidated": False,
                "expired": False,
                "details": None,
            },
            {
                "title": "Primeira revisão",
                "date": "2025-12-26",
                "odometer": 9335,
                "revalidated": False,
                "expired": False,
                "details": None,
            },
        ],
        "manualVehicleHistorical": [],
        "countryCode": "BR",
        "engineType": "STANDARD",
        "firstServiceOdometer": 10000,
    }
    if schedule:
        sob["schedule"] = {
            "AutorizaDados": "N",
            "CpfCnpj": "000.000.000-00",
            "Nome": "Motorista Sintético",
            "Email": "driver@example.test",
            "Agendamento": {
                "DataAgendamentoInicio": "2027-01-10T09:00:00",
                "DataAgendamentoFim": "2027-01-10T10:30:00",
                "IdDealer": "0067",
                "IdStatus": 2,
                "TipoAgendamento": "REVISAO",
                "Servicos": [{"TipoServico": 1}, {"TipoServico": 3}],
                "Veiculo": {"Placa": "ABC1D23", "Chassi": VIN},
            },
            "Dealer": {"DN": "0067", "Nome": "Concessionária Exemplo"},
        }
    config: dict[str, Any] = {
        "vehicle": {
            "vin": VIN,
            "vehicleModel": "Nivus",
            "vehicleVersionName": "Highline",
            "vehicleVersionYear": 2025,
            "vehicleVersionCode": "CH24BY",
            "lastVehicleServiceMileage": 17604,
            "vwServiceEndDate": "2027-03-09T19:40:32+00:00",
        },
        "modules": {"sob": True, "dealer": True, "carnet": True},
        "sobConfig": sob,
        "dealer": {
            "partnerID": "0067",
            "name": "Concessionária Exemplo",
            "dealerPhone": "(00) 0000-0000",
            "isIntegrated": True,
            "localization": {
                "state": "PR",
                "city": "Cidade Exemplo",
                "country": "BR",
                "region": dealer_region,
            },
            "services": {
                "hasFastAttendance": True,
                "hasServiceDrive": True,
                "hasPremiumAttendance": False,
            },
            "hasDealer": True,
        },
        "recall": {
            "serviceList": [
                {
                    "serviceCampaignId": "RC-2026-001",
                    "campaignDescription": "Campanha de exemplo",
                    "campaignDetails": "Verificação sintética",
                    "showCustomer": True,
                    "extraField": "tolerated",
                }
            ]
        },
        "telemetry": {
            "status": 1,
            "statusDesc": "Connect car connected",
            "data": {
                "odometer": "18100",
                "fuellevel": "62",
                "ethanolLevel": "55",
                "long_fuel_consumption": "13.2",
                "bateryvoltage": "12.6",
                "max_timestamp_long_fuel_consumption": "2026-12-21 08:50",
            },
        },
        "carnet": {
            "status": 1,
            "statusDesc": "Connect car connected",
            "userId": "11111111-2222-3333-4444-555555555555",
            "vehicle": {
                "vin": VIN,
                "vehicleId": VEHICLE_ID,
                "modelName": "Novo Nivus Highline",
                "modelCode": "CH24BY",
            },
        },
    }
    if include_trips:
        config["carnet"]["featureData"] = {
            "featureGroup": "Trips",
            "features": [
                {
                    "featureCode": "TripStats",
                    "capability": feature_capability,
                    "subscription": feature_subscription,
                },
                {
                    "featureCode": "UBIDataShare",
                    "capability": "NOT_AVAILABLE",
                    "subscription": "NOT_APPLICABLE",
                },
            ],
        }
    return config


def make_client(
    tmp_path: Path,
    clock: Callable[[], datetime],
    transport: FakeHttpTransport,
    *,
    enable_trips: bool = True,
    auth: AuthClient | None = None,
) -> VwVehicleClient:
    store = MemorySessionStore(
        Session(
            access_token="stored-access",
            refresh_token="stored-refresh",
            expires_at=clock() + timedelta(days=30),
            id_token="stored-id",
        )
    )
    return VwVehicleClient(
        ClientConfig(data_dir=tmp_path, enable_trips=enable_trips),
        session_store=store,
        http_session=transport.session(),
        clock=clock,
        sleep=lambda _s: None,
        auth=auth,
    )


def add_core_routes(
    transport: FakeHttpTransport,
    config: dict[str, Any],
    *,
    status_repeat: int = 1,
) -> None:
    transport.add("GET", CONFIG_URL, json_data=config, repeat=max(1, status_repeat))
    status = {
        "data": {
            "lockStatus": "LOCKED",
            "timestamp": "2026-12-21T11:59:30Z",
            "currentMileage": 18100,
            "powerStatus": {"fuelPercentRemaining": 62, "cruiseRange": 470},
        }
    }
    transport.add("GET", STATUS_URL, json_data=status, repeat=status_repeat)
    transport.add(
        "GET",
        ONLINE_URL,
        status=404,
        json_data={"message": "not found"},
        repeat=status_repeat,
    )
    transport.add(
        "GET",
        LOCATION_URL,
        status=404,
        json_data={"message": "not found"},
        repeat=status_repeat,
    )


def add_service_routes(
    transport: FakeHttpTransport,
    *,
    repeat: int = 1,
    plan_json: Any = None,
    offers_json: Any = None,
    dealer_json: Any = None,
) -> None:
    transport.add(
        "GET",
        MAINTENANCE_URL,
        json_data=plan_json
        if plan_json is not None
        else load_fixture("sob_maintenance_detailed.json"),
        repeat=repeat,
    )
    transport.add(
        "GET",
        OFFERS_URL,
        json_data=offers_json
        if offers_json is not None
        else load_fixture("sob_service_offers.json"),
        repeat=repeat,
    )
    transport.add(
        "GET",
        DEALER_URL,
        json_data=dealer_json if dealer_json is not None else load_fixture("dealer_by_code.json"),
        repeat=repeat,
    )


def add_trip_route(
    transport: FakeHttpTransport,
    *,
    path: str = "summary",
    status: int = 200,
    json_data: Any = None,
    repeat: int = 1,
) -> None:
    suffix = f"remotetripstats/vehicle/{VEHICLE_ID}" + ("/summary" if path == "summary" else "")
    transport.add(
        "GET",
        lambda url: suffix in url and (path == "summary") == ("/summary" in url),
        status=status,
        json_data=json_data
        if json_data is not None
        else load_fixture("tripstats_summary.json" if path == "summary" else "tripstats_full.json"),
        repeat=repeat,
    )


def test_service_enrichment_plan_offers_dealer_recalls_and_privacy(
    tmp_path: Path, fixed_clock, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    add_trip_route(transport)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)

    service = state.service
    plan = service["plan"]
    assert service["plan_available"] is True
    assert service["plan_status"] == "available"
    assert plan["description"] == "Terceira Revisão - 30.000 Km ou 3 ano(s)"
    assert plan["revision"] == 3
    assert plan["old_plan"] is False
    assert plan["series_review"] is True
    assert plan["duration"] == "01:00:00"
    assert plan["price"] == 904.08
    assert plan["discount"] == 0.0
    assert plan["discount_price"] == 0.0
    complementary = plan["complementary_items"][0]
    assert complementary["description"] == "FILTRO DE POEIRA E PÓLEN"
    assert complementary["region_price"] == 115.72
    assert complementary["service_time"] == "00:06:00"
    assert complementary["image"].startswith("https://vwcdn.volkswagen.com.br/")
    replaced = plan["replaced_items"]
    assert {item["unit"] for item in replaced} == {"unidade", "litros"}
    assert replaced[1]["quantity"] == 4.0
    assert plan["checked_items"] == [
        {
            "id": 3124492,
            "item": "Bateria",
            "tip": "A bateria e o alternador devem ser inspecionados.",
        }
    ]

    offers = service["offers"]
    assert len(offers) == 2
    assert offers[0]["provider_id"] == "SYNTHETIC-OFFER-001"
    assert offers[0]["name"] == "Alinhamento e balanceamento"
    assert offers[0]["value"] == 0.0
    assert offers[1]["promotional_value"] == 39.9
    assert offers[1]["special_offer"] is True
    assert offers[1]["free_offer"] is False

    dealer = service["dealer"]
    assert dealer["partner_id"] == "0067"
    assert dealer["name"] == "Concessionária Exemplo"
    assert dealer["full_name"] == "Concessionária Exemplo Ltda."
    assert dealer["is_integrated"] is True
    assert dealer["has_dealer"] is True
    assert dealer["establishment_type"] == "Matriz"
    assert dealer["phone"] == "(00) 0000-0000"
    assert dealer["email"] == "servico@example.test"
    assert dealer["localization"]["city"] == "Cidade Exemplo"
    assert dealer["localization"]["state"] == "PR"
    assert dealer["services"]["has_fast_attendance"] is True
    assert dealer["services"]["has_premium_attendance"] is False
    assert dealer["services"]["has_self_service_attendance"] is False
    assert dealer["opening_hours"]["opening_monday_to_friday"] == "08:00"
    assert dealer["opening_hours"]["opens_saturdays"] is True
    assert dealer["opening_hours"]["opens_sundays"] is False
    assert "latitude" not in dealer["localization"]
    assert "longitude" not in dealer["localization"]

    seals = service["seals"]
    assert seals["has_warranty_seal"] is True
    assert seals["has_certificate_service"] is True
    assert seals["seal_ok"] is True
    assert seals["certificate_ok"] is True
    assert seals["revalidate_status"] == "NOT_APPLICABLE"
    assert seals["revision_plan"]["revision_count"] == 3
    assert seals["has_automatic_revisions"] is True
    assert seals["vehicle_before_2020"] is False
    assert service["seal_ok"] is True

    scheduled = service["scheduled"]
    assert scheduled["scheduled"] is True
    assert scheduled["date_start"] == "2027-01-10T09:00:00"
    assert scheduled["date_end"] == "2027-01-10T10:30:00"
    assert scheduled["dealer_code"] == "0067"
    assert scheduled["dealer_name"] == "Concessionária Exemplo"
    assert scheduled["status_id"] == 2
    assert scheduled["service_types"] == [1, 3]
    assert service["recall_scheduled"] is True

    assert service["recall_count"] == 1
    assert service["has_recall"] is True
    assert state.recalls == (
        {
            "campaign_id": "RC-2026-001",
            "description": "Campanha de exemplo",
            "details": "Verificação sintética",
            "show_customer": True,
            "extra_field": "tolerated",
        },
    )

    serialized = json.dumps(state.to_dict())
    for forbidden in (
        "000.000.000-00",
        "Motorista Sintético",
        "driver@example.test",
        "ABC1D23",
    ):
        assert forbidden not in serialized
    assert state.vehicle_details["telemetry_fresh"] is True
    assert state.vehicle_details["telemetry_status_code"] == 1
    assert state.vehicle_details["telemetry_last_update"] == "2026-12-21T11:50:00Z"
    assert state.ethanol_level_percent == 55.0

    sob_requests = transport.calls("GET", SOB_API_BASE_URL)
    assert len(sob_requests) == 2
    for request in sob_requests:
        assert request.headers["Authorization"] == "Bearer stored-access"
        assert request.headers["idToken"] == "stored-id"
        assert request.headers["countryCode"] == "BR"
        assert request.headers["x-country-code"] == "BR"
        assert request.headers["Content-Type"] == "application/json"
        assert "vin" not in request.headers
        assert "x-user-id" not in request.headers
    dealer_requests = transport.calls("GET", DEALER_API_BASE_URL)
    assert len(dealer_requests) == 1
    assert "vin" not in dealer_requests[0].headers


def test_service_and_dealer_cache_ttl_and_input_change(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 21, 12, 0, tzinfo=UTC))
    config = make_config(include_trips=False)
    transport = FakeHttpTransport()
    add_core_routes(transport, config, status_repeat=3)
    add_service_routes(transport, repeat=2)
    client = make_client(tmp_path, clock, transport)
    client.login()

    first = client.get_telemetry(VIN)
    assert first.service["plan"]["revision"] == 3
    assert len(transport.calls("GET", MAINTENANCE_URL)) == 1
    assert len(transport.calls("GET", OFFERS_URL)) == 1
    assert len(transport.calls("GET", DEALER_URL)) == 1

    clock.advance(hours=2)
    client.get_telemetry(VIN)
    assert len(transport.calls("GET", MAINTENANCE_URL)) == 1
    assert len(transport.calls("GET", OFFERS_URL)) == 1
    assert len(transport.calls("GET", DEALER_URL)) == 1

    clock.advance(hours=23)
    client.get_telemetry(VIN)
    assert len(transport.calls("GET", MAINTENANCE_URL)) == 2
    assert len(transport.calls("GET", OFFERS_URL)) == 2
    assert len(transport.calls("GET", DEALER_URL)) == 2

    # Changing the config inputs changes the maintenance cache key.
    assert client._config_payload is not None
    mutable = copy.deepcopy(dict(client._config_payload))
    mutable["sobConfig"]["modelCodeId"] = 157591
    client._config_payload = mutable
    new_url = SOB_API_BASE_URL + "v1/service-package/maintenance/detailed/157591/3/3"
    transport.add("GET", new_url, json_data=load_fixture("sob_maintenance_detailed.json"))
    new_offers_url = SOB_API_BASE_URL + "v1/service-package/offers/157591/0067"
    transport.add("GET", new_offers_url, json_data=load_fixture("sob_service_offers.json"))
    add_core_routes(transport, config, status_repeat=1)
    state = client.get_telemetry(VIN)
    assert state.service["plan"]["revision"] == 3
    assert len(transport.calls("GET", new_url)) == 1


def test_service_enrichment_failure_is_tolerated(tmp_path: Path, fixed_clock, caplog) -> None:
    caplog.set_level(logging.WARNING)
    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    transport.add("GET", MAINTENANCE_URL, status=500, json_data={"message": "boom"})
    transport.add("GET", OFFERS_URL, status=500, json_data={"message": "boom"})
    transport.add("GET", DEALER_URL, status=500, json_data={"message": "boom"})
    transport.add(
        "GET",
        lambda url: "remotetripstats" in url,
        status=500,
        json_data={"message": "boom"},
        repeat=2,
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)

    assert state.trips == {"available": False}
    assert state.service["plan_available"] is False
    assert state.service["plan_status"] == "unknown"
    assert "plan" not in state.service
    assert "offers" not in state.service
    # Config dealer still gives partial info even when dealer API fails.
    assert state.service["dealer"]["partner_id"] == "0067"
    assert state.service["dealer"]["name"] == "Concessionária Exemplo"
    assert state.odometer_km == 18100.0
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "maintenance plan" in logs
    assert "trip stats" in logs


def test_absolute_base_request_401_refreshes_and_preserves_headers(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 21, 12, 0, tzinfo=UTC))

    class RefreshAuth(AuthClient):
        def __init__(self) -> None:
            self.refresh_calls = 0

        def login(self, username: str, password: str) -> Session:
            del username, password
            return Session(
                access_token="access-initial",
                refresh_token="refresh-initial",
                expires_at=clock() + timedelta(hours=1),
                id_token="id-initial",
            )

        def refresh(self, session: Session) -> Session:
            del session
            self.refresh_calls += 1
            return Session(
                access_token="access-refreshed",
                refresh_token="refresh-next",
                expires_at=clock() + timedelta(hours=1),
                id_token="id-refreshed",
            )

    auth = RefreshAuth()
    transport = FakeHttpTransport()
    url = SOB_API_BASE_URL + "v1/test/absolute"
    transport.add("GET", url, status=401, json_data={"message": "expired"})
    transport.add("GET", url, json_data={"ok": True})
    client = make_client(tmp_path, clock, transport, auth=auth)
    client._session = Session(
        access_token="access-initial",
        refresh_token="refresh-initial",
        expires_at=clock() + timedelta(hours=1),
        id_token="id-initial",
    )
    result = client._request("GET", "v1/test/absolute", base_url=SOB_API_BASE_URL)
    assert result == {"ok": True}
    assert auth.refresh_calls == 1
    calls = transport.calls("GET", url)
    assert calls[0].headers["Authorization"] == "Bearer access-initial"
    assert calls[1].headers["Authorization"] == "Bearer access-refreshed"
    assert calls[1].headers["idToken"] == "id-refreshed"
    assert calls[1].headers["countryCode"] == "BR"
    assert calls[1].headers["x-country-code"] == "BR"
    assert "vin" not in calls[1].headers


def test_trip_stats_query_format_headers_mapping_and_privacy(tmp_path: Path, fixed_clock) -> None:
    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    add_trip_route(transport)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    trips = state.trips

    assert trips["available"] is True
    assert trips["month"] == "2026-12"
    assert trips["start"] == "2026-12-01T03:00:00Z"
    assert trips["end"] == "2026-12-21T12:00:00Z"
    assert trips["summary"] == {
        "distance_km": 31.0,
        "trip_count": 3,
        "avg_fuel_economy_kmpl": 8.4,
        "avg_speed_kmh": 19.06,
    }
    assert trips["last_trip"]["distance_km"] == 2.0
    assert trips["last_trip"]["stops"] == 1
    assert trips["last_trip"]["start"] == "2026-12-01T21:09:36Z"
    assert trips["comparison"]["avg_fuel_economy_variation_percent"] == 12.69
    assert trips["comparison"]["avg_speed_variation_percent"] == 17.24
    assert trips["comparison"]["total_distance_variation_percent"] == 69.67
    assert trips["comparison"]["saving"] is True
    assert trips["comparison"]["previous_period_start"] == "2026-11-01T00:00:00Z"
    assert trips["comparison"]["previous_period_end"] == "2026-11-22T16:43:29.360000Z"
    assert len(trips["recent_trips"]) == 3
    assert set(trips["recent_trips"][0]) == {
        "start",
        "end",
        "distance_km",
        "fuel_economy_kmpl",
        "avg_speed_kmh",
        "stops",
    }

    serialized = json.dumps(state.to_dict())
    assert "locations" not in serialized
    assert "trip-1" not in serialized
    assert "trip-2" not in serialized
    assert "1.2345" not in serialized
    assert "2.3456" not in serialized

    trip_requests = transport.calls("GET", "remotetripstats")
    assert len(trip_requests) == 1
    request = trip_requests[0]
    parsed = urlparse(request.url or "")
    query = parse_qs(parsed.query)
    expected_start = int(datetime(2026, 12, 1, 3, 0, tzinfo=UTC).timestamp() * 1000)
    expected_end = int(fixed_clock().timestamp() * 1000)
    assert parsed.path.endswith(f"/remotetripstats/vehicle/{VEHICLE_ID}/summary")
    assert query == {
        "startDate": [str(expected_start)],
        "endDate": [str(expected_end)],
        "type": ["monthly"],
    }
    assert request.headers["vin"] == VIN
    assert request.headers["x-user-id"] == "11111111-2222-3333-4444-555555555555"
    assert request.headers["x-user-locale"] == "pt-BR"
    assert request.headers["Authorization"] == "Bearer stored-access"
    assert request.headers["idToken"] == "stored-id"


@pytest.mark.parametrize(
    ("summary_status", "summary_body"),
    [
        (400, {"message": "bad request"}),
        (404, {"message": "not found"}),
        (500, {"message": "server error"}),
        (200, {"data": {}}),
    ],
)
def test_trip_stats_falls_back_to_full_endpoint(
    tmp_path: Path, fixed_clock, summary_status: int, summary_body: dict[str, Any]
) -> None:
    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    add_trip_route(transport, path="summary", status=summary_status, json_data=summary_body)
    add_trip_route(transport, path="full")
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)

    assert state.trips["available"] is True
    assert state.trips["summary"]["trip_count"] == 1
    assert state.trips["summary"]["distance_km"] == 5.0
    assert state.trips["comparison"] is None
    assert state.trips["last_trip"]["fuel_economy_kmpl"] == 10.1
    assert state.trips["last_trip"]["stops"] == 2
    assert transport.calls("GET", f"/remotetripstats/vehicle/{VEHICLE_ID}/summary")
    full_calls = [
        call
        for call in transport.calls("GET", "remotetripstats")
        if "/summary" not in (call.url or "")
    ]
    assert len(full_calls) == 1
    assert "locations" not in json.dumps(state.to_dict())


def test_trip_stats_cache_ttl(tmp_path: Path) -> None:
    clock = MutableClock(datetime(2026, 12, 21, 12, 0, tzinfo=UTC))
    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config, status_repeat=3)
    add_service_routes(transport, repeat=3)
    add_trip_route(transport, repeat=2)
    client = make_client(tmp_path, clock, transport)
    client.login()

    client.get_telemetry(VIN)
    first_calls = transport.calls("GET", "remotetripstats")
    assert len(first_calls) == 1

    clock.advance(minutes=30)
    client.get_telemetry(VIN)
    assert len(transport.calls("GET", "remotetripstats")) == 1

    clock.advance(minutes=45)
    client.get_telemetry(VIN)
    assert len(transport.calls("GET", "remotetripstats")) == 2


def test_trip_stats_feature_gated_and_enable_trips_option(tmp_path: Path, fixed_clock) -> None:
    config = make_config(feature_subscription="NOT_AVAILABLE")
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.trips == {"available": False}
    assert transport.calls("GET", "remotetripstats") == []

    config = make_config()
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    client = make_client(tmp_path, fixed_clock, transport, enable_trips=False)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.trips == {"available": False}
    assert transport.calls("GET", "remotetripstats") == []


def test_trip_stats_month_argument_and_previous_month_bounds(tmp_path: Path, fixed_clock) -> None:
    config = make_config()
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config)
    transport.add(
        "GET",
        lambda url: f"/remotetripstats/vehicle/{VEHICLE_ID}/summary" in url,
        json_data=load_fixture("tripstats_summary.json"),
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    trips = client.get_trip_stats(VIN, month="2026-11")
    assert trips["available"] is True
    assert trips["month"] == "2026-11"
    assert trips["start"] == "2026-11-01T03:00:00Z"
    assert trips["end"] == "2026-12-01T02:59:59.999000Z"
    request = transport.calls("GET", "remotetripstats")[0]
    query = parse_qs(urlparse(request.url or "").query)
    expected_start = int(datetime(2026, 11, 1, 3, 0, tzinfo=UTC).timestamp() * 1000)
    expected_end = int(datetime(2026, 12, 1, 2, 59, 59, 999000, tzinfo=UTC).timestamp() * 1000)
    assert query["startDate"] == [str(expected_start)]
    assert query["endDate"] == [str(expected_end)]
    assert query["type"] == ["monthly"]
    with pytest.raises(ValueError, match="invalid month"):
        client.get_trip_stats(VIN, month="2026-13")


def test_telemetry_freshness_and_stale_mapping(tmp_path: Path, fixed_clock) -> None:
    config = make_config(include_trips=False)
    config["telemetry"]["data"]["max_timestamp_long_fuel_consumption"] = "2026-12-01 08:50"
    transport = FakeHttpTransport()
    add_core_routes(transport, config)
    add_service_routes(transport)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.vehicle_details["telemetry_fresh"] is False
    assert state.vehicle_details["telemetry_last_update"] == "2026-12-01T11:50:00Z"

    unavailable = make_config(include_trips=False)
    unavailable["telemetry"] = {
        "status": -1,
        "statusDesc": "Connect car unavailable",
        "data": None,
    }
    transport2 = FakeHttpTransport()
    add_core_routes(transport2, unavailable)
    add_service_routes(transport2)
    client2 = make_client(tmp_path, fixed_clock, transport2)
    client2.login()
    state2 = client2.get_telemetry(VIN)
    assert state2.vehicle_details["telemetry_status"] == "Connect car unavailable"
    assert state2.vehicle_details["telemetry_status_code"] == -1
    assert state2.vehicle_details["telemetry_fresh"] is False
    assert state2.ethanol_level_percent is None


def test_vehicle_details_detects_zapay_module():
    list_details = VwVehicleClient._map_vehicle_details(
        {"modules": [{"moduleName": "carnet"}, {"moduleName": "zapay"}]}
    )
    assert list_details["zapay_available"] is True
    assert list_details["zapay_url"] == ZAPAY_URL
    dict_details = VwVehicleClient._map_vehicle_details({"modules": {"zapay": True}})
    assert dict_details["zapay_available"] is True
    assert dict_details["zapay_url"] == ZAPAY_URL
    absent = VwVehicleClient._map_vehicle_details({"modules": [{"moduleName": "carnet"}]})
    assert "zapay_available" not in absent
    disabled = VwVehicleClient._map_vehicle_details({"modules": {"carnet": True, "zapay": False}})
    assert "zapay_available" not in disabled
