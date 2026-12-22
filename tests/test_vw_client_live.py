"""Fixture-based tests for the live Meu VW vehicle/API client."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeHttpTransport
from vwlib.auth import AuthClient, AuthError, Session, SessionStore, VwAuthClient
from vwlib.client import (
    ApiError,
    CommandResult,
    VehicleCommand,
    VwVehicleClient,
    parse_api_timestamp,
)
from vwlib.config import ClientConfig
from vwlib.models import VehicleState


def build_config(options: dict[str, Any], runtime: dict[str, Any] | None = None) -> ClientConfig:
    """Adapt the old addon-config helper to the shared ClientConfig."""
    data = dict(options)
    if "region" not in data:
        data["region"] = "BR"
    allowed = {
        "username",
        "password",
        "vin",
        "region",
        "mock",
        "session_token",
        "client_secret",
        "spin",
    }
    kwargs = {key: data[key] for key in allowed if key in data}
    if runtime and "data_dir" in runtime:
        kwargs["data_dir"] = runtime["data_dir"]
    return ClientConfig(**kwargs)


API_BASE = "https://myvw-core-api.itd.vw.com.br/api/"
VIN = "9BWZZZ377VT004251"
VEHICLE_ID = "carnet-vehicle-42"
CONFIG_URL = API_BASE + "v2/core/configuration/country"
GARAGE_URL = API_BASE + "v2/core/vehicles/garage"
STATUS_URL = API_BASE + f"v2/carnet/vehiclesStatus/vehicle/{VEHICLE_ID}"
ONLINE_URL = API_BASE + f"v2/carnet/vehiclesStatus/onlinestatus/vehicle/{VEHICLE_ID}"
LOCATION_URL = API_BASE + f"v2/carnet/vehiclesStatus/latestLocation/vehicle/{VEHICLE_ID}"
LOCK_URL = API_BASE + f"v2/carnet/remote/lockunlock/vehicle/{VEHICLE_ID}"


def fixture_path(name: str) -> Path:
    return Path(__file__).parent / "fixtures" / name


def load_json(name: str) -> Any:
    return json.loads(fixture_path(name).read_text(encoding="utf-8"))


def decode_body(request) -> Any:
    raw = request.body
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


def make_config(tmp_path: Path, **options: Any):
    base = {"username": "driver@example.test", "password": "synthetic-password"}
    base.update(options)
    return build_config(base, runtime={"data_dir": str(tmp_path)})


class RecordingAuth(AuthClient):
    """Deterministic AuthClient capturing login/refresh calls."""

    def __init__(self, clock, *, session: Session | None = None) -> None:
        self.clock = clock
        self.login_calls = 0
        self.refresh_calls: list[Session] = []
        self.next_login = session or Session(
            access_token="login-access",
            refresh_token="login-refresh",
            expires_at=clock() + timedelta(hours=1),
            id_token="login-id",
        )
        self.next_refresh = Session(
            access_token="refreshed-access",
            refresh_token="refreshed-refresh",
            expires_at=clock() + timedelta(hours=1),
            id_token="refreshed-id",
        )
        self.refresh_error: Exception | None = None

    def login(self, username: str, password: str) -> Session:
        del username, password
        self.login_calls += 1
        return self.next_login

    def refresh(self, session: Session) -> Session:
        self.refresh_calls.append(session)
        if self.refresh_error is not None:
            raise self.refresh_error
        return self.next_refresh


def make_client(
    tmp_path: Path,
    fixed_clock,
    transport: FakeHttpTransport,
    *,
    auth: AuthClient | None = None,
    **options: Any,
) -> VwVehicleClient:
    config = make_config(tmp_path, **options)
    return VwVehicleClient(
        config,
        auth=auth or RecordingAuth(fixed_clock),
        session_store=SessionStore(tmp_path / "session.json"),
        http_session=transport.session(),
        clock=fixed_clock,
        sleep=lambda seconds: sleep_calls.append(seconds),
    )


sleep_calls: list[float] = []


@pytest.fixture(autouse=True)
def _reset_sleep_calls() -> None:
    sleep_calls.clear()


def seed_session(tmp_path: Path, fixed_clock, **overrides: Any) -> Session:
    defaults = {
        "access_token": "stored-access",
        "refresh_token": "stored-refresh",
        "expires_at": fixed_clock() + timedelta(hours=1),
        "token_type": "Bearer",
        "id_token": "stored-id",
    }
    defaults.update(overrides)
    session = Session(**defaults)
    SessionStore(tmp_path / "session.json").save(session)
    return session


def test_client_defaults_wire_vw_auth_and_session_store(tmp_path: Path) -> None:
    config = make_config(tmp_path, client_secret="override-secret")
    client = VwVehicleClient(config)
    try:
        assert isinstance(client.auth, VwAuthClient)
        assert client.auth.client_secret == "override-secret"
        assert client.auth.region == "BR"
        assert client.session_store.path == tmp_path / "session.json"
    finally:
        client.close()


def test_login_password_logs_in_once_persists_and_reuses_store(tmp_path: Path, fixed_clock) -> None:
    auth = RecordingAuth(fixed_clock)
    transport = FakeHttpTransport()
    client = make_client(tmp_path, fixed_clock, transport, auth=auth)
    client.login()
    assert auth.login_calls == 1
    stored = client.session_store.load()
    assert stored == auth.next_login
    assert stored is not None
    assert stored.id_token == "login-id"

    # Idempotent on the same instance and reused by a new instance from disk.
    client.login()
    assert auth.login_calls == 1
    client2 = make_client(tmp_path, fixed_clock, FakeHttpTransport(), auth=auth)
    client2.login()
    assert auth.login_calls == 1
    assert client2.session == stored
    assert transport.requests == []


def test_login_uses_session_token_seed_when_no_stored_session(tmp_path: Path, fixed_clock) -> None:
    auth = RecordingAuth(fixed_clock)
    auth.next_refresh = Session(
        access_token="seed-access",
        refresh_token="seed-refresh-rotated",
        expires_at=fixed_clock() + timedelta(hours=1),
        id_token="seed-id",
    )
    config = build_config(
        {"session_token": "seed-refresh"},
        runtime={"data_dir": str(tmp_path)},
    )
    client = VwVehicleClient(
        config,
        auth=auth,
        session_store=SessionStore(tmp_path / "session.json"),
        http_session=FakeHttpTransport().session(),
        clock=fixed_clock,
    )
    client.login()
    assert auth.login_calls == 0
    assert len(auth.refresh_calls) == 1
    assert auth.refresh_calls[0].refresh_token == "seed-refresh"
    assert client.session == auth.next_refresh
    stored = client.session_store.load()
    assert stored is not None
    assert stored.refresh_token == "seed-refresh-rotated"


def test_login_refreshes_expired_stored_session_and_persists_rotation(
    tmp_path: Path, fixed_clock
) -> None:
    old = seed_session(
        tmp_path,
        fixed_clock,
        access_token="expired-access",
        refresh_token="old-refresh",
        expires_at=fixed_clock() - timedelta(seconds=5),
    )
    auth = RecordingAuth(fixed_clock)
    auth.next_refresh = Session(
        access_token="new-access",
        refresh_token="rotated-refresh",
        expires_at=fixed_clock() + timedelta(hours=1),
        id_token="new-id",
    )
    client = make_client(tmp_path, fixed_clock, FakeHttpTransport(), auth=auth)
    client.login()
    assert len(auth.refresh_calls) == 1
    assert auth.refresh_calls[0] == old
    assert client.session is not None
    assert client.session.access_token == "new-access"
    stored = client.session_store.load()
    assert stored is not None
    assert stored.refresh_token == "rotated-refresh"


def test_login_seed_failure_raises_auth_error(tmp_path: Path, fixed_clock) -> None:
    auth = RecordingAuth(fixed_clock)
    auth.refresh_error = AuthError("refresh token rejected")
    config = build_config(
        {"session_token": "bad-seed"},
        runtime={"data_dir": str(tmp_path)},
    )
    client = VwVehicleClient(
        config,
        auth=auth,
        session_store=SessionStore(tmp_path / "session.json"),
        http_session=FakeHttpTransport().session(),
        clock=fixed_clock,
    )
    with pytest.raises(AuthError, match="refresh token rejected"):
        client.login()
    assert not (tmp_path / "session.json").exists()


def test_login_falls_back_to_password_when_stored_refresh_is_rejected(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock, expires_at=fixed_clock() - timedelta(seconds=5))
    auth = RecordingAuth(fixed_clock)
    auth.refresh_error = AuthError("invalid_grant: refresh token expired")
    client = make_client(tmp_path, fixed_clock, FakeHttpTransport(), auth=auth)
    client.login()
    assert len(auth.refresh_calls) == 1
    assert auth.login_calls == 1
    assert client.session == auth.next_login
    stored = client.session_store.load()
    assert stored is not None
    assert stored.refresh_token == "login-refresh"


def test_401_falls_back_to_password_when_refresh_is_rejected(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    auth = RecordingAuth(fixed_clock)
    auth.refresh_error = AuthError("invalid_grant: refresh token expired")
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, status=401, json_data={"message": "Expired token"})
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add("GET", GARAGE_URL, json_data=load_json("api_vehicles_garage.json"))
    client = make_client(tmp_path, fixed_clock, transport, auth=auth)
    client.login()
    vehicles = client.list_vehicles()
    assert [vin.vin for vin in vehicles] == [VIN]
    assert len(auth.refresh_calls) == 1
    assert auth.login_calls == 1
    retried = transport.calls("GET", CONFIG_URL)[1]
    assert retried.headers["Authorization"] == "Bearer login-access"
    assert retried.headers["idToken"] == "login-id"


def test_login_without_stored_or_seed_or_credentials_fails(tmp_path: Path, fixed_clock) -> None:
    config = build_config({}, runtime={"data_dir": str(tmp_path)})
    client = VwVehicleClient(
        config,
        auth=RecordingAuth(fixed_clock),
        session_store=SessionStore(tmp_path / "session.json"),
        http_session=FakeHttpTransport().session(),
        clock=fixed_clock,
    )
    with pytest.raises(AuthError, match="username/password"):
        client.login()


def test_request_requires_login(tmp_path: Path, fixed_clock) -> None:
    client = make_client(tmp_path, fixed_clock, FakeHttpTransport())
    with pytest.raises(AuthError, match="not logged in"):
        client.get_telemetry(VIN)


def test_list_vehicles_parses_garage_and_sends_contract_headers(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        CONFIG_URL,
        json_data=load_json("api_country_config.json"),
    )
    transport.add(
        "GET",
        GARAGE_URL,
        json_data=load_json("api_vehicles_garage.json"),
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    vehicles = client.list_vehicles()
    assert len(vehicles) == 1
    assert vehicles[0].vin == VIN
    assert vehicles[0].model == "Nivus"
    assert vehicles[0].version_name == "Highline"
    assert vehicles[0].model_year == 2025
    assert [r.method for r in transport.requests] == ["GET", "GET"]
    assert [r.url for r in transport.requests] == [CONFIG_URL, GARAGE_URL]
    for request in transport.requests:
        assert request.headers["Authorization"] == "Bearer stored-access"
        assert request.headers["idToken"] == "stored-id"
        assert request.headers["countryCode"] == "BR"
        assert request.headers["x-country-code"] == "BR"
        assert request.headers["Content-Type"] == "application/json"
        assert "x-user-locale" not in request.headers


def test_list_vehicles_falls_back_to_config_active_vehicle(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add("GET", GARAGE_URL, json_data=[])
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    fallback_vehicles = client.list_vehicles()
    assert len(fallback_vehicles) == 1
    assert fallback_vehicles[0].vin == VIN
    assert fallback_vehicles[0].model == "Nivus"


def test_get_telemetry_maps_status_telemetry_online_and_latest_location(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    config_data = load_json("api_country_config.json")
    status_data = load_json("api_vehicle_status.json")
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add("GET", STATUS_URL, json_data=status_data)
    transport.add("GET", ONLINE_URL, json_data={"status": "device.connected"})
    transport.add(
        "GET",
        LOCATION_URL,
        json_data={
            "data": {
                "latitude": "-23.5550",
                "longitude": "-46.6550",
                "eventTimeStamp": "2026-12-21T12:00:00Z",
            }
        },
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)

    assert isinstance(state, VehicleState)
    assert state.vin == VIN
    assert state.captured_at == fixed_clock()
    assert state.doors_locked is False
    assert state.doors_open == {
        "frontLeft": False,
        "frontRight": False,
        "rearLeft": False,
        "rearRight": False,
        "trunk": True,
        "hood": False,
    }
    assert state.windows_open == {
        "frontLeft": False,
        "frontRight": False,
        "rearLeft": False,
        "rearRight": False,
        "sunRoof": False,
    }
    assert state.odometer_km == 12345.0
    assert state.fuel_level_percent == 62.0
    assert state.fuel_consumption_kmpl == 13.2
    assert state.battery_voltage == 12.6
    assert state.warnings == (
        "Revisão programada em breve",
        "Pressão dos pneus baixa",
    )
    assert state.online is True
    assert state.status_at == datetime(2026, 12, 21, 11, 59, 30, tzinfo=UTC)
    assert state.latitude == -23.555
    assert state.longitude == -46.655
    assert state.location_at == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

    assert [r.method for r in transport.requests] == ["GET", "GET", "GET", "GET"]
    assert [r.url for r in transport.requests] == [
        CONFIG_URL,
        STATUS_URL,
        ONLINE_URL,
        LOCATION_URL,
    ]
    for request in transport.requests[1:]:
        assert request.headers["Authorization"] == "Bearer stored-access"
        assert request.headers["idToken"] == "stored-id"
        assert request.headers["countryCode"] == "BR"
        assert request.headers["x-country-code"] == "BR"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["vin"] == VIN
        assert request.headers["x-user-locale"] == "pt-BR"


def test_get_telemetry_tolerates_optional_endpoint_failures(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add("GET", STATUS_URL, json_data=load_json("api_vehicle_status.json"))
    transport.add(
        "GET",
        ONLINE_URL,
        status=403,
        json_data={"message": "online status forbidden"},
    )
    transport.add("GET", LOCATION_URL, status=404, json_data={"message": "not found"})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.online is None
    assert state.latitude == -23.561
    assert state.longitude == -46.641
    assert state.location_at == datetime(2026, 12, 21, 11, 59, 30, tzinfo=UTC)
    assert state.odometer_km == 12345.0


def test_get_telemetry_online_false_for_non_connected_status(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    config_data = load_json("api_country_config.json")
    status_data = load_json("api_vehicle_status.json")
    status_data["data"].pop("lastParkedLocation", None)
    status_data["data"].pop("location", None)
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add("GET", STATUS_URL, json_data=status_data)
    transport.add("GET", ONLINE_URL, json_data={"status": "device.disconnected"})
    transport.add("GET", LOCATION_URL, json_data={"data": {}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.online is False
    # Location falls back to Meu VW Connect telemetry; naive timestamp is -03:00.
    assert state.latitude == -23.5505
    assert state.longitude == -46.6333
    assert state.location_at == datetime(2026, 12, 21, 11, 58, tzinfo=UTC)


def test_get_telemetry_ignores_inactive_telemetry_and_invalid_timestamps(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    config_data = copy.deepcopy(load_json("api_country_config.json"))
    config_data["telemetry"]["status"] = 0
    config_data["telemetry"]["data"]["max_timestamp_location"] = "not-a-date"
    status_data = copy.deepcopy(load_json("api_vehicle_status.json"))
    status_data["data"].pop("lastParkedLocation", None)
    status_data["data"].pop("location", None)
    status_data["data"]["timestamp"] = "not-a-date"
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add("GET", STATUS_URL, json_data=status_data)
    transport.add("GET", ONLINE_URL, json_data={})
    transport.add("GET", LOCATION_URL, json_data={"data": {"latitude": "bad"}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.odometer_km is None
    assert state.fuel_level_percent is None
    assert state.fuel_consumption_kmpl is None
    assert state.battery_voltage is None
    assert state.warnings == ()
    assert state.latitude is None
    assert state.longitude is None
    assert state.location_at is None
    assert state.status_at is None
    assert state.online is None


def test_get_telemetry_telemetry_absence_handled(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    config_data = copy.deepcopy(load_json("api_country_config.json"))
    config_data.pop("telemetry")
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add("GET", STATUS_URL, json_data=load_json("api_vehicle_status.json"))
    transport.add("GET", ONLINE_URL, json_data={"status": "device.connected"})
    transport.add(
        "GET",
        LOCATION_URL,
        json_data={"data": {"latitude": -23.1, "longitude": -46.2}},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.odometer_km is None
    assert state.latitude == -23.1
    assert state.status_at == datetime(2026, 12, 21, 11, 59, 30, tzinfo=UTC)


def test_get_telemetry_resolves_vehicle_id_via_carnet_user_and_garage(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    config_data = copy.deepcopy(load_json("api_country_config.json"))
    config_data.pop("carnet")
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_data)
    user_url = API_BASE + "v2/carnet/user/driver%40example.test"
    transport.add("GET", user_url, json_data=load_json("api_carnet_user.json"))
    transport.add(
        "GET",
        API_BASE + "v2/carnet/garage",
        json_data=load_json("api_carnet_garage.json"),
    )
    status_url = API_BASE + "v2/carnet/vehiclesStatus/vehicle/carnet-from-user"
    transport.add("GET", status_url, json_data=load_json("api_vehicle_status.json"))
    transport.add(
        "GET",
        API_BASE + "v2/carnet/vehiclesStatus/onlinestatus/vehicle/carnet-from-user",
        json_data={"status": "device.connected"},
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/vehiclesStatus/latestLocation/vehicle/carnet-from-user",
        json_data={"data": {}},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.vin == VIN
    assert transport.requests[1].url == user_url
    assert transport.requests[2].url == API_BASE + "v2/carnet/garage"
    assert transport.requests[3].url == status_url


def test_get_telemetry_resolves_vehicle_id_from_carnet_garage_id_fallback(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    config_data = copy.deepcopy(load_json("api_country_config.json"))
    config_data.pop("carnet")
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add(
        "GET",
        API_BASE + "v2/carnet/user/driver%40example.test",
        json_data={"data": {"vehicles": []}},
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/garage",
        json_data=load_json("api_carnet_garage.json"),
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/vehiclesStatus/vehicle/carnet-from-garage",
        json_data=load_json("api_vehicle_status.json"),
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/vehiclesStatus/onlinestatus/vehicle/carnet-from-garage",
        json_data={"status": "device.connected"},
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/vehiclesStatus/latestLocation/vehicle/carnet-from-garage",
        json_data={"data": {}},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    state = client.get_telemetry(VIN)
    assert state.vin == VIN


def test_get_telemetry_unresolvable_vehicle_id_raises_clear_error(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    config_data = copy.deepcopy(load_json("api_country_config.json"))
    config_data.pop("carnet")
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_data)
    transport.add(
        "GET",
        API_BASE + "v2/carnet/user/driver%40example.test",
        json_data={"data": {"vehicles": []}},
    )
    transport.add("GET", API_BASE + "v2/carnet/garage", json_data={"vehicles": []})
    transport.add(
        "GET",
        lambda url: "/v2/carnet/vehicles/vin/" in url,
        json_data={"data": {"vehicles": []}},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match="could not resolve Carro Conectado vehicleId") as exc_info:
        client.get_telemetry(VIN)
    assert "Meu VW" in str(exc_info.value)


def test_401_refreshes_once_persists_and_retries_with_new_headers(
    tmp_path: Path, fixed_clock
) -> None:
    seed_session(tmp_path, fixed_clock)
    auth = RecordingAuth(fixed_clock)
    auth.next_refresh = Session(
        access_token="fresh-access",
        refresh_token="fresh-refresh",
        expires_at=fixed_clock() + timedelta(hours=1),
        id_token="fresh-id",
    )
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        CONFIG_URL,
        status=401,
        json_data={"message": "Expired token"},
    )
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add(
        "GET",
        GARAGE_URL,
        json_data=load_json("api_vehicles_garage.json"),
    )
    client = make_client(tmp_path, fixed_clock, transport, auth=auth)
    client.login()
    vehicles = client.list_vehicles()
    assert len(vehicles) == 1
    assert vehicles[0].vin == VIN
    assert vehicles[0].model == "Nivus"
    assert vehicles[0].version_name == "Highline"
    assert vehicles[0].model_year == 2025
    assert len(auth.refresh_calls) == 1
    assert auth.refresh_calls[0].refresh_token == "stored-refresh"
    config_requests = transport.calls("GET", CONFIG_URL)
    assert len(config_requests) == 2
    assert config_requests[0].headers["Authorization"] == "Bearer stored-access"
    assert config_requests[0].headers["idToken"] == "stored-id"
    assert config_requests[1].headers["Authorization"] == "Bearer fresh-access"
    assert config_requests[1].headers["idToken"] == "fresh-id"
    stored = client.session_store.load()
    assert stored is not None
    assert stored.refresh_token == "fresh-refresh"


def test_401_retries_only_once_then_raises_api_error(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    auth = RecordingAuth(fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, status=401, json_data={"message": "nope"})
    transport.add("GET", CONFIG_URL, status=401, json_data={"message": "still nope"})
    client = make_client(tmp_path, fixed_clock, transport, auth=auth)
    client.login()
    with pytest.raises(ApiError, match="HTTP 401") as exc_info:
        client.list_vehicles()
    assert exc_info.value.status_code == 401
    assert len(auth.refresh_calls) == 1
    assert len(transport.requests) == 2


def test_get_retries_500_and_504_twice_with_backoff(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, status=504, json_data={"message": "timeout"})
    transport.add("GET", CONFIG_URL, status=500, json_data={"message": "error"})
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add("GET", GARAGE_URL, json_data=load_json("api_vehicles_garage.json"))
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    retried_vehicles = client.list_vehicles()
    assert len(retried_vehicles) == 1
    assert retried_vehicles[0].vin == VIN
    assert len(transport.calls("GET", CONFIG_URL)) == 3
    assert sleep_calls == [1.0, 2.0]


def test_get_retries_exhausted_raises_after_three_attempts(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, status=500, json_data={"message": "boom"}, repeat=3)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match="HTTP 500"):
        client.list_vehicles()
    assert len(transport.calls("GET", CONFIG_URL)) == 3
    assert sleep_calls == [1.0, 2.0]


def test_429_raises_retry_hint_without_retrying(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        CONFIG_URL,
        status=429,
        json_data={"message": "Too many requests"},
        headers={"Retry-After": "120"},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match=r"HTTP 429.*retry after 120s") as exc_info:
        client.list_vehicles()
    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == "120"
    assert len(transport.requests) == 1
    assert sleep_calls == []


def test_api_error_message_is_sanitized(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add(
        "GET",
        GARAGE_URL,
        status=403,
        json_data={"message": "  Vehicle \n not   associated  "},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match=r"HTTP 403.*Vehicle not associated") as exc_info:
        client.list_vehicles()
    message = str(exc_info.value)
    assert "stored-access" not in message
    assert "stored-id" not in message
    assert "stored-refresh" not in message


def test_get_telemetry_status_failure_fails_poll(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add(
        "GET",
        STATUS_URL,
        status=400,
        json_data={"message": "vehicle offline"},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match="vehicle offline"):
        client.get_telemetry(VIN)


@pytest.mark.parametrize(
    "command, expected_lock",
    [(VehicleCommand.LOCK, True), (VehicleCommand.UNLOCK, False)],
)
def test_send_command_lock_unlock_method_path_body_and_headers(
    tmp_path: Path, fixed_clock, command, expected_lock
) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add("PUT", LOCK_URL, json_data={"data": {"correlationId": "corr-42"}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    result = client.send_command(VIN, command)
    assert isinstance(result, CommandResult)
    assert result.success is True
    assert command.value in result.message
    assert "corr-42" in result.message
    assert [r.method for r in transport.requests] == ["GET", "PUT"]
    put_request = transport.requests[1]
    assert put_request.url == LOCK_URL
    assert decode_body(put_request) == {"lock": expected_lock}
    assert put_request.headers["Authorization"] == "Bearer stored-access"
    assert put_request.headers["idToken"] == "stored-id"
    assert put_request.headers["countryCode"] == "BR"
    assert put_request.headers["x-country-code"] == "BR"
    assert put_request.headers["Content-Type"] == "application/json"
    assert put_request.headers["vin"] == VIN
    assert put_request.headers["x-user-locale"] == "pt-BR"


def test_send_command_api_error_propagates(tmp_path: Path, fixed_clock) -> None:
    seed_session(tmp_path, fixed_clock)
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=load_json("api_country_config.json"))
    transport.add(
        "PUT",
        LOCK_URL,
        status=403,
        json_data={"message": "SPIN required for remote command"},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match="SPIN required") as exc_info:
        client.send_command(VIN, VehicleCommand.LOCK)
    assert exc_info.value.status_code == 403


def test_parse_api_timestamp_variants() -> None:
    assert parse_api_timestamp("2022-11-27 17:45") == datetime(2022, 11, 27, 20, 45, tzinfo=UTC)
    assert parse_api_timestamp("2022-11-27T17:45:00") == datetime(2022, 11, 27, 20, 45, tzinfo=UTC)
    assert parse_api_timestamp("2022-11-27T17:45:00-03:00") == datetime(
        2022, 11, 27, 20, 45, tzinfo=UTC
    )
    assert parse_api_timestamp("2022-11-27T20:45:00Z") == datetime(2022, 11, 27, 20, 45, tzinfo=UTC)
    assert parse_api_timestamp(datetime(2022, 11, 27, 17, 45, tzinfo=UTC)) == datetime(
        2022, 11, 27, 17, 45, tzinfo=UTC
    )
    for invalid in (None, "", "   ", "not-a-date", 123, object()):
        assert parse_api_timestamp(invalid) is None


def test_client_close_closes_http_and_auth(tmp_path: Path, fixed_clock) -> None:
    class ClosableAuth(RecordingAuth):
        closed = False

        def close(self) -> None:
            self.closed = True

    transport = FakeHttpTransport()
    session = transport.session()
    config = make_config(tmp_path)
    auth = ClosableAuth(fixed_clock)
    client = VwVehicleClient(
        config,
        auth=auth,
        session_store=SessionStore(tmp_path / "session.json"),
        http_session=session,
        clock=fixed_clock,
    )
    client.close()
    assert auth.closed is True
