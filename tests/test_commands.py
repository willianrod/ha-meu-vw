"""Tests for Meu VW remote commands, SPIN, pairing and terms endpoints."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeHttpTransport
from vwlib.auth import MemorySessionStore, Session
from vwlib.client import (
    ApiError,
    CommandResult,
    VehicleCommand,
    VwVehicleClient,
    generate_ec_key_pair,
)
from vwlib.config import ClientConfig

API_BASE = "https://myvw-core-api.itd.vw.com.br/api/"
VIN = "9BWZZZ377VT004251"
VEHICLE_ID = "carnet-vehicle-42"
USER_ID = "user-77"
CONFIG_URL = API_BASE + "v2/core/configuration/country"
CHECK_URL = API_BASE + f"v2/carnet/user/{USER_ID}/check"
SPIN_URL = API_BASE + f"v2/carnet/user/{USER_ID}/spin"
SPIN_STATUS_URL = API_BASE + f"v2/carnet/user/{USER_ID}/spin/status"
SPIN_OTP_TRIGGER_URL = API_BASE + f"v2/carnet/user/{USER_ID}/spin/otp/trigger"
SPIN_OTP_URL = API_BASE + f"v2/carnet/user/{USER_ID}/spin/otp"
HONKFLASH_URL = API_BASE + f"v2/carnet/remote/honkflash/vehicle/{VEHICLE_ID}"
ENGINE_START_URL = API_BASE + f"v2/carnet/remote/engine/start/vehicle/{VEHICLE_ID}"
ENGINE_STOP_URL = API_BASE + f"v2/carnet/remote/engine/stop/vehicle/{VEHICLE_ID}"
LOCK_URL = API_BASE + f"v2/carnet/remote/lockunlock/vehicle/{VEHICLE_ID}"
PAIRING_URL = API_BASE + f"v2/carnet/pair/vehicle/{VEHICLE_ID}"
PAIRING_PROCESS_URL = API_BASE + f"v2/carnet/pair/vehicle/{VEHICLE_ID}/pairingProcess"
TERMS_URL = API_BASE + "v2/carnet/tsds/securecontent/tos"
ACCEPT_TOS_URL = API_BASE + "v2/carnet/tsds/enrollment/tos"
ACCEPT_OWNER_URL = API_BASE + "v2/carnet/account/enrollment/owner"
ACCEPT_PRIVACY_URL = API_BASE + "v2/carnet/account/enrollment/privacy"


def fixture_json(name: str) -> Any:
    return json.loads((Path(__file__).parent / "fixtures" / name).read_text())


def config_with_user_id() -> dict[str, Any]:
    config = copy.deepcopy(fixture_json("api_country_config.json"))
    config["user"]["userId"] = USER_ID
    return config


def decode_body(request) -> Any:
    raw = request.body
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def make_client(
    tmp_path: Path,
    fixed_clock,
    transport: FakeHttpTransport,
    *,
    spin: str = "",
) -> VwVehicleClient:
    now = fixed_clock()
    store = MemorySessionStore(
        Session(
            access_token="stored-access",
            refresh_token="stored-refresh",
            expires_at=now + timedelta(hours=1),
            id_token="stored-id",
        )
    )
    config = ClientConfig(
        username="driver@example.test",
        password="synthetic-password",
        spin=spin,
        data_dir=tmp_path,
    )
    return VwVehicleClient(
        config,
        session_store=store,
        http_session=transport.session(),
        clock=fixed_clock,
        sleep=lambda _seconds: None,
    )


@pytest.mark.parametrize(
    ("command", "expected_body"),
    [
        (VehicleCommand.HONK, {"horn": True, "lights": True}),
        (VehicleCommand.FLASH, {"horn": False, "lights": True}),
        (VehicleCommand.HONK_FLASH, {"horn": True, "lights": True}),
    ],
)
def test_honk_flash_endpoint_uses_horn_lights_body(
    tmp_path: Path, fixed_clock, command: VehicleCommand, expected_body: dict
) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=fixture_json("api_country_config.json"))
    transport.add("PUT", HONKFLASH_URL, json_data={"data": {"correlationId": "jingle-1"}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    result = client.send_command(VIN, command)
    assert isinstance(result, CommandResult)
    assert result.success is True
    assert result.correlation_id == "jingle-1"
    put_request = transport.requests[1]
    assert put_request.url == HONKFLASH_URL
    assert decode_body(put_request) == expected_body
    assert put_request.headers["vin"] == VIN


def test_engine_stop_posts_without_body(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=fixture_json("api_country_config.json"))
    transport.add("POST", ENGINE_STOP_URL, json_data={"data": {"correlationId": "stop-1"}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    result = client.send_command(VIN, VehicleCommand.ENGINE_STOP)
    assert result.success is True
    assert result.correlation_id == "stop-1"
    assert decode_body(transport.requests[1]) is None


def test_engine_start_requires_spin(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    with pytest.raises(ApiError, match="SPIN"):
        client.send_command(VIN, VehicleCommand.ENGINE_START)


def test_engine_start_validates_spin_builds_payload_and_sends_spin_header(
    tmp_path: Path, fixed_clock
) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    transport.add("POST", CHECK_URL, json_data={"data": {"spinStatus": "DEFINED"}})
    transport.add("POST", ENGINE_START_URL, json_data={"data": {"correlationId": "start-1"}})
    client = make_client(tmp_path, fixed_clock, transport, spin="1234")
    client.login()
    result = client.send_command(VIN, VehicleCommand.ENGINE_START)
    assert result.success is True
    assert result.correlation_id == "start-1"
    check = transport.requests[1]
    assert check.url == CHECK_URL
    assert decode_body(check) == {"spin": "1234"}
    start = transport.requests[2]
    assert start.url == ENGINE_START_URL
    assert start.headers["SPIN"] == "1234"
    assert start.headers["x-user-id"] == USER_ID
    body = decode_body(start)
    assert set(body) == {"timestamp", "pairingId", "privateKey"}
    assert isinstance(body["pairingId"], str)
    assert body["privateKey"].startswith("-----BEGIN PRIVATE KEY-----")
    assert set(body["timestamp"]) == {
        "remoteStartButtonSelect",
        "firstSPINDigitEntry",
        "lastSPINDigitEntry",
    }
    # 2026-12-21T12:00:00Z
    assert body["timestamp"]["remoteStartButtonSelect"] == 1797854400
    assert all(isinstance(value, int) for value in body["timestamp"].values())


def test_engine_start_sends_supplied_prebuilt_payload(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    transport.add("POST", CHECK_URL, json_data={"data": {}})
    transport.add("POST", ENGINE_START_URL, json_data={"data": {"correlationId": "start-2"}})
    client = make_client(tmp_path, fixed_clock, transport, spin="1234")
    client.login()
    prebuilt = {
        "timestamp": {
            "remoteStartButtonSelect": 100,
            "firstSPINDigitEntry": 101,
            "lastSPINDigitEntry": 102,
        },
        "pairingId": "pairing-xyz",
        "privateKey": "-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----",
    }
    result = client.send_command(VIN, VehicleCommand.ENGINE_START, pairing=prebuilt)
    assert result.success is True
    assert decode_body(transport.requests[2]) == prebuilt


def test_spin_endpoints_and_header(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    transport.add(
        "GET",
        SPIN_STATUS_URL,
        json_data={
            "data": {
                "spinStatus": "DEFINED",
                "remainingTries": 0,
                "spinLockedWaitingTimeInSeconds": 0,
            }
        },
    )
    transport.add("POST", CHECK_URL, json_data={"data": {"spinStatus": "DEFINED"}})
    transport.add("PUT", LOCK_URL, json_data={"data": {"correlationId": "lock-1"}})
    transport.add("GET", SPIN_STATUS_URL, json_data={"data": {"spinStatus": "DEFINED"}})
    transport.add("POST", SPIN_URL, json_data={"data": {}})
    transport.add("POST", SPIN_OTP_TRIGGER_URL, json_data={"data": {}})
    transport.add("POST", SPIN_OTP_URL, json_data={"data": {}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    status = client.get_spin_status()
    assert status["spinStatus"] == "DEFINED"
    client.validate_spin("1234")
    client.send_command(VIN, VehicleCommand.LOCK)
    assert transport.requests[-1].headers["SPIN"] == "1234"
    assert transport.requests[-1].headers["x-user-id"] == USER_ID

    client.create_spin("1234")
    assert decode_body(transport.requests[-1]) == {"spin": "1234"}
    client.send_spin_otp_trigger()
    client.send_spin_otp("654321", "1234")
    assert decode_body(transport.requests[-1]) == {"otp": "654321", "spin": "1234"}


def test_spin_update_delete_and_missing_user_id(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    transport.add("PUT", SPIN_URL, json_data={"data": {}})
    transport.add("DELETE", SPIN_URL, json_data={})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client.update_spin("1234", "5678", "5678")
    assert decode_body(transport.requests[1]) == {
        "spin": "1234",
        "newSpin": "5678",
        "reenterNewSpin": "5678",
    }
    client.delete_spin()
    assert transport.requests[2].method == "DELETE"

    # No userId anywhere -> clear ApiError, no invented path.
    transport2 = FakeHttpTransport()
    config = copy.deepcopy(fixture_json("api_country_config.json"))
    transport2.add("GET", CONFIG_URL, json_data=config)
    transport2.add(
        "GET",
        API_BASE + "v2/carnet/user/driver%40example.test",
        status=404,
        json_data={"message": "not found"},
    )
    transport2.add(
        "GET",
        API_BASE + "v2/carnet/garage",
        status=404,
        json_data={"message": "not found"},
    )
    client2 = make_client(tmp_path, fixed_clock, transport2)
    client2.login()
    with pytest.raises(ApiError, match="userId"):
        client2.get_spin_status()


def test_pairing_process_list_delete_and_stored_id(tmp_path: Path, fixed_clock) -> None:
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config_with_user_id())
    transport.add(
        "POST",
        PAIRING_PROCESS_URL,
        json_data={"data": {"pairingId": "pairing-abc"}},
    )
    transport.add(
        "GET",
        PAIRING_URL,
        json_data={
            "data": {
                "pairings": [
                    {
                        "mobileAppId": "app-uuid",
                        "pairingId": "pairing-abc",
                        "pairingStatus": 3,
                    }
                ]
            }
        },
    )
    transport.add("DELETE", PAIRING_URL + "/pairingRequests/req-1", json_data={})
    transport.add("DELETE", PAIRING_URL + "/pairingRequests/", json_data={})
    client = make_client(tmp_path, fixed_clock, transport, spin="1234")
    client.login()
    created = client.create_pairing(
        VIN,
        phone_name="My phone",
        phone_number="+55 (11) 99999-0000",
        mobile_app_id="app-uuid",
    )
    assert created["pairingId"] == "pairing-abc"
    body = decode_body(transport.requests[1])
    assert body["mobileAppId"] == "app-uuid"
    assert body["phoneName"] == "My phone"
    assert body["phoneNumber"] == "5511999990000"
    assert body["vin"] == VIN
    assert body["mobileAppPublicKey"].startswith("-----BEGIN PUBLIC KEY-----")
    pairings = client.list_pairings(VIN)
    assert pairings[0]["pairingId"] == "pairing-abc"
    client.delete_pairing(VIN, "req-1")
    client.delete_all_pairings(VIN)
    assert transport.requests[-1].method == "DELETE"

    # Stored pairingId is used by the next engine-start payload.
    transport.add("POST", CHECK_URL, json_data={"data": {}})
    transport.add("POST", ENGINE_START_URL, json_data={"data": {"correlationId": "start-3"}})
    client.send_command(VIN, VehicleCommand.ENGINE_START)
    start_body = decode_body(transport.requests[-1])
    assert start_body["pairingId"] == "pairing-abc"
    assert start_body["privateKey"].startswith("-----BEGIN PRIVATE KEY-----")


def test_terms_acceptance_and_enrollment_endpoints(tmp_path: Path, fixed_clock) -> None:
    config = config_with_user_id()
    config["carnet"]["tosStatus"] = "TOS_PENDING"
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config)
    transport.add(
        "GET",
        TERMS_URL,
        json_data={"data": {"manifest": "<manifest>", "manifestVersion": 7}},
    )
    transport.add("PUT", ACCEPT_TOS_URL, json_data={"data": {"accepted": True}})
    transport.add("POST", ACCEPT_OWNER_URL, json_data={"data": {}})
    transport.add("POST", ACCEPT_PRIVACY_URL, json_data={"data": {}})
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client._load_config()
    assert client.needs_terms_acceptance(VIN) is True
    response = client.accept_carnet_terms(VIN)
    assert response == {"accepted": True}
    accept_body = decode_body(transport.requests[2])
    assert accept_body == {
        "userId": USER_ID,
        "vehicleId": VEHICLE_ID,
        "metadata": {"manifestVersion": 7, "manifest": "<manifest>"},
    }
    client.accept_owner_terms(VIN, "Test", "Driver")
    assert decode_body(transport.requests[3]) == {
        "firstName": "Test",
        "lastName": "Driver",
        "vehicleId": VEHICLE_ID,
        "accepted": True,
    }
    client.accept_privacy_terms("Test", "Driver")
    assert decode_body(transport.requests[4]) == {
        "firstName": "Test",
        "lastName": "Driver",
        "accepted": True,
    }
    assert client.needs_terms_acceptance(VIN) is True  # config payload unchanged until poll


def test_terms_not_needed_when_accepted(tmp_path: Path, fixed_clock) -> None:
    config = config_with_user_id()
    config["carnet"]["tosStatus"] = "TOS_ACCEPTED"
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config)
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client._load_config()
    assert client.needs_terms_acceptance(VIN) is False


def test_generate_keypair_is_p256_pem() -> None:
    private_pem, public_pem = generate_ec_key_pair()
    assert private_pem.startswith("-----BEGIN PRIVATE KEY-----")
    assert public_pem.startswith("-----BEGIN PUBLIC KEY-----")


def test_command_payload_aliases_and_rejection() -> None:
    assert VehicleCommand.from_mqtt_payload("LOCK") is VehicleCommand.LOCK
    assert VehicleCommand.from_mqtt_payload("honk") is VehicleCommand.HONK
    assert VehicleCommand.from_mqtt_payload("jingle") is VehicleCommand.HONK_FLASH
    assert VehicleCommand.from_mqtt_payload("start_engine") is VehicleCommand.ENGINE_START
    assert VehicleCommand.from_mqtt_payload("stop") is VehicleCommand.ENGINE_STOP
    with pytest.raises(ValueError, match="expected one of"):
        VehicleCommand.from_mqtt_payload("FLY")


def test_spin_resolves_user_id_from_carnet_garage(tmp_path: Path, fixed_clock) -> None:
    config = copy.deepcopy(fixture_json("api_country_config.json"))
    # No userId in config.user -> fall back to v2/carnet/garage data.user.userId.
    transport = FakeHttpTransport()
    transport.add("GET", CONFIG_URL, json_data=config)
    transport.add(
        "GET",
        API_BASE + "v2/carnet/user/driver%40example.test",
        json_data={"data": {"email": "driver@example.test"}},
    )
    transport.add(
        "GET",
        API_BASE + "v2/carnet/garage",
        json_data={"data": {"user": {"userId": "garage-user-9"}}},
    )
    transport.add(
        "POST",
        API_BASE + "v2/carnet/user/garage-user-9/check",
        json_data={"data": {"spinStatus": "DEFINED"}},
    )
    client = make_client(tmp_path, fixed_clock, transport)
    client.login()
    client.validate_spin("4321")
    check = transport.requests[-1]
    assert check.url.endswith("/v2/carnet/user/garage-user-9/check")
    assert decode_body(check) == {"spin": "4321"}
    assert check.headers["x-user-id"] == "garage-user-9"
