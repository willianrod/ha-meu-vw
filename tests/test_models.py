"""Tests for the normalized ICE vehicle state model."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta

import pytest
from vwlib.client import VehicleCommand
from vwlib.models import (
    LocationReading,
    StateValidationError,
    VehicleState,
    format_timestamp,
    parse_timestamp,
)


def test_from_dict_fixture(sample_payload: dict) -> None:
    state = VehicleState.from_dict(sample_payload)
    assert state.vin == "VWMOCK00000000001"
    assert state.captured_at == datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    assert state.odometer_km == 12345.6
    assert state.fuel_level_percent == 62.0
    assert state.fuel_consumption_kmpl == 13.2
    assert state.battery_voltage == 12.6
    assert state.doors_locked is True
    assert state.doors_open == {
        "frontLeft": False,
        "frontRight": False,
        "rearLeft": False,
        "rearRight": False,
        "trunk": False,
        "hood": False,
    }
    assert state.windows_open == {
        "frontLeft": False,
        "frontRight": False,
        "rearLeft": False,
        "rearRight": False,
        "sunRoof": False,
    }
    assert state.latitude == -23.5505
    assert state.longitude == -46.6333
    assert state.location_at == datetime(2026, 12, 21, 11, 58, tzinfo=UTC)
    assert state.online is True
    assert state.warnings == ("Service due soon",)
    assert state.status_at == datetime(2026, 12, 21, 11, 59, 30, tzinfo=UTC)


def test_roundtrip_dict_and_json(sample_payload: dict) -> None:
    state = VehicleState.from_dict(sample_payload)
    as_dict = state.to_dict()
    assert as_dict["captured_at"] == "2026-12-21T12:00:00Z"
    assert as_dict["location_at"] == "2026-12-21T11:58:00Z"
    assert as_dict["status_at"] == "2026-12-21T11:59:30Z"
    assert as_dict["warnings"] == ["Service due soon"]
    assert as_dict["doors_open"]["trunk"] is False
    assert as_dict["battery_level_percent"] is None
    assert as_dict["charging"] is None
    assert as_dict["range_km"] is None
    assert VehicleState.from_dict(as_dict) == state

    text = state.to_json()
    assert json.loads(text) == as_dict
    assert VehicleState.from_dict(json.loads(text)) == state


def test_location_payload(sample_payload: dict) -> None:
    state = VehicleState.from_dict(sample_payload)
    assert state.to_location_dict() == {"latitude": -23.5505, "longitude": -46.6333}

    no_location = VehicleState.from_dict(
        {"vin": "VW1", "captured_at": "2026-12-21T12:00:00Z", "latitude": 10.0}
    )
    assert no_location.to_location_dict() is None


def test_accepts_upstream_ish_strings_and_warning_objects() -> None:
    state = VehicleState.from_dict(
        {
            "vin": "VW1",
            "captured_at": "2026-01-02T03:04:05+02:00",
            "odometer_km": " 12345.6 ",
            "fuel_level_percent": "62",
            "fuel_consumption_kmpl": "13.2",
            "battery_voltage": "12.6",
            "doors_locked": "UNLOCKED",
            "doors_open": {"frontLeft": "OPEN", "trunk": "CLOSED"},
            "windows_open": {"sunRoof": "open", "frontLeft": "closed"},
            "latitude": "-23.5505",
            "longitude": "-46.6333",
            "location_at": "2026-01-01T10:00:00Z",
            "online": "offline",
            "warnings": [
                {"alert": "A1", "msgSubCategoryDesc": "Oil low"},
                {"alert": "Check tyre"},
                "plain warning",
                {"alert": "ignored", "msgSubCategoryDesc": "   "},
                {"alert": "", "msgSubCategoryDesc": ""},
            ],
            "status_at": "2026-01-02T01:00:00Z",
        }
    )
    assert state.captured_at == datetime(2026, 1, 2, 1, 4, 5, tzinfo=UTC)
    assert state.odometer_km == 12345.6
    assert state.fuel_level_percent == 62.0
    assert state.fuel_consumption_kmpl == 13.2
    assert state.battery_voltage == 12.6
    assert state.doors_locked is False
    assert state.doors_open == {"frontLeft": True, "trunk": False}
    assert state.windows_open == {"sunRoof": True, "frontLeft": False}
    assert state.latitude == -23.5505
    assert state.longitude == -46.6333
    assert state.location_at == datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    assert state.online is False
    assert state.warnings == ("Oil low", "Check tyre", "plain warning", "ignored")
    assert state.status_at == datetime(2026, 1, 2, 1, 0, tzinfo=UTC)


def test_lock_and_online_string_variants() -> None:
    base = {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z"}
    for raw, expected in (
        ("LOCKED", True),
        ("locked", True),
        ("true", True),
        (True, True),
        ("UNLOCKED", False),
        ("unlock", False),
        ("false", False),
        (False, False),
        ("", None),
        (None, None),
    ):
        assert VehicleState.from_dict({**base, "doors_locked": raw}).doors_locked is expected
    for raw, expected in (
        ("ONLINE", True),
        ("online", True),
        ("1", True),
        (True, True),
        ("OFFLINE", False),
        ("offline", False),
        ("0", False),
        (False, False),
        ("", None),
        (None, None),
    ):
        assert VehicleState.from_dict({**base, "online": raw}).online is expected


def test_blank_strings_and_nulls_become_missing_values() -> None:
    state = VehicleState.from_dict(
        {
            "vin": "VW1",
            "captured_at": "2026-01-02T03:04:05+02:00",
            "odometer_km": "",
            "fuel_level_percent": "   ",
            "latitude": None,
            "location_at": "  ",
            "status_at": "",
            "warnings": "single warning",
        }
    )
    assert state.odometer_km is None
    assert state.fuel_level_percent is None
    assert state.fuel_consumption_kmpl is None
    assert state.battery_voltage is None
    assert state.location_at is None
    assert state.status_at is None
    assert state.warnings == ("single warning",)

    empty = VehicleState.from_dict(
        {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "warnings": None}
    )
    assert empty.warnings == ()
    assert empty.doors_open == {}
    assert empty.windows_open == {}
    assert empty.doors_locked is None
    assert empty.online is None


def test_unknown_keys_are_ignored(sample_payload: dict) -> None:
    payload = dict(sample_payload)
    payload["future_field"] = {"anything": 1}
    payload["soc_percent"] = 99.0
    state = VehicleState.from_dict(payload)
    assert "future_field" not in state.to_dict()
    assert "soc_percent" not in state.to_dict()


@pytest.mark.parametrize(
    "payload, match",
    [
        ({}, "vin"),
        ({"vin": "  ", "captured_at": "2026-01-01T00:00:00Z"}, "vin"),
        ({"vin": "VW1"}, "captured_at"),
        ({"vin": "VW1", "captured_at": "not-a-date"}, "captured_at"),
        ({"vin": "VW1", "captured_at": "2026-01-01T00:00:00"}, "timezone"),
        ({"vin": "VW1", "captured_at": 123}, "captured_at"),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "location_at": "bad"},
            "location_at",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "status_at": "bad"},
            "status_at",
        ),
        (
            {
                "vin": "VW1",
                "captured_at": "2026-01-01T00:00:00Z",
                "status_at": "2026-01-01T00:00:00",
            },
            "status_at",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "odometer_km": True},
            "odometer_km",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "odometer_km": "far"},
            "odometer_km",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "odometer_km": -1},
            "odometer_km",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "fuel_level_percent": -1},
            "fuel_level_percent",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "fuel_level_percent": 100.1},
            "fuel_level_percent",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "fuel_consumption_kmpl": -0.1},
            "fuel_consumption_kmpl",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "battery_voltage": -12},
            "battery_voltage",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "battery_voltage": "inf"},
            "finite",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "latitude": 91},
            "latitude",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "latitude": -91},
            "latitude",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "longitude": 181},
            "longitude",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "longitude": -181},
            "longitude",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "doors_locked": "ajar"},
            "doors_locked",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "online": "sleeping"},
            "online",
        ),
        (
            {
                "vin": "VW1",
                "captured_at": "2026-01-01T00:00:00Z",
                "doors_open": ["frontLeft"],
            },
            "doors_open",
        ),
        (
            {
                "vin": "VW1",
                "captured_at": "2026-01-01T00:00:00Z",
                "doors_open": {"": "OPEN"},
            },
            "doors_open",
        ),
        (
            {
                "vin": "VW1",
                "captured_at": "2026-01-01T00:00:00Z",
                "doors_open": {"frontLeft": "half"},
            },
            "doors_open.frontLeft",
        ),
        (
            {
                "vin": "VW1",
                "captured_at": "2026-01-01T00:00:00Z",
                "windows_open": {"sunRoof": 1},
            },
            "windows_open.sunRoof",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "warnings": 5},
            "warnings",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "warnings": {"alert": "x"}},
            "warnings",
        ),
        (
            {"vin": "VW1", "captured_at": "2026-01-01T00:00:00Z", "warnings": [123]},
            "warnings",
        ),
    ],
)
def test_from_dict_validation_errors(payload: dict, match: str) -> None:
    with pytest.raises(StateValidationError, match=match):
        VehicleState.from_dict(payload)


def test_non_mapping_payload_rejected() -> None:
    with pytest.raises(StateValidationError, match="must be an object"):
        VehicleState.from_dict([])  # type: ignore[arg-type]


def test_direct_constructor_validation(fixed_clock) -> None:
    with pytest.raises(StateValidationError, match="vin"):
        VehicleState(vin=" ", captured_at=fixed_clock())
    with pytest.raises(StateValidationError, match="timestamp"):
        VehicleState(vin="VW1", captured_at=datetime(2026, 1, 1, 0, 0, 0))
    with pytest.raises(StateValidationError, match="warnings"):
        VehicleState(vin="VW1", captured_at=fixed_clock(), warnings=["not", "a", "tuple"])  # type: ignore[arg-type]
    with pytest.raises(StateValidationError, match="fuel_level_percent"):
        VehicleState(vin="VW1", captured_at=fixed_clock(), fuel_level_percent=150.0)
    with pytest.raises(StateValidationError, match="doors_open"):
        VehicleState(vin="VW1", captured_at=fixed_clock(), doors_open={"frontLeft": "yes"})  # type: ignore[dict-item]
    with pytest.raises(StateValidationError, match="doors_locked"):
        VehicleState(vin="VW1", captured_at=fixed_clock(), doors_locked="LOCKED")  # type: ignore[arg-type]
    with pytest.raises(StateValidationError, match="finite"):
        VehicleState(vin="VW1", captured_at=fixed_clock(), odometer_km=math.inf)


def test_timestamp_helpers() -> None:
    moment = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    assert format_timestamp(moment) == "2026-12-21T12:00:00Z"
    with pytest.raises(StateValidationError):
        format_timestamp(datetime(2026, 12, 21, 12, 0, 0))
    assert parse_timestamp("2026-12-21T12:00:00Z") == moment
    assert parse_timestamp("2026-12-21T12:00:00z") == moment
    assert parse_timestamp(moment) == moment
    with pytest.raises(StateValidationError):
        parse_timestamp("")
    with pytest.raises(StateValidationError):
        parse_timestamp(None)


@pytest.mark.parametrize(
    "payload, expected",
    [
        ("LOCK", VehicleCommand.LOCK),
        ("lock", VehicleCommand.LOCK),
        (" UNLOCK ", VehicleCommand.UNLOCK),
        ("unlock", VehicleCommand.UNLOCK),
    ],
)
def test_vehicle_command_from_mqtt_payload(payload: str, expected: VehicleCommand) -> None:
    assert VehicleCommand.from_mqtt_payload(payload) is expected


@pytest.mark.parametrize("payload", ["", "open", "LOCKED", "BEEP"])
def test_vehicle_command_rejects_unknown_payload(payload: str) -> None:
    with pytest.raises(ValueError, match="expected one of"):
        VehicleCommand.from_mqtt_payload(payload)


def test_generic_ev_phev_fields_roundtrip() -> None:
    state = VehicleState.from_dict(
        {
            "vin": "9BWEV00000000001",
            "captured_at": "2026-12-22T12:00:00Z",
            "odometer_km": "1234.5",
            "battery_voltage": "12.6",
            "battery_level_percent": "78",
            "range_km": "380",
            "electric_range_km": "350.5",
            "charging": "CHARGING",
            "plugged_in": True,
            "charge_power_kw": "11",
            "charge_time_remaining_minutes": "45",
            "engine_running": "false",
            "fuel_level_percent": None,
            "fuel_consumption_kmpl": None,
        }
    )
    assert state.battery_level_percent == 78.0
    assert state.range_km == 380.0
    assert state.electric_range_km == 350.5
    assert state.charging is True
    assert state.plugged_in is True
    assert state.charge_power_kw == 11.0
    assert state.charge_time_remaining_minutes == 45.0
    assert state.engine_running is False
    assert state.fuel_level_percent is None

    data = state.to_dict()
    assert data["battery_level_percent"] == 78.0
    assert data["charging"] is True
    assert data["charge_time_remaining_minutes"] == 45.0
    assert VehicleState.from_dict(data) == state


def test_ev_field_validation_ranges() -> None:
    base = {"vin": "VW1", "captured_at": "2026-12-22T12:00:00Z"}
    with pytest.raises(StateValidationError, match="battery_level_percent"):
        VehicleState.from_dict({**base, "battery_level_percent": 101})
    with pytest.raises(StateValidationError, match="charge_power_kw"):
        VehicleState.from_dict({**base, "charge_power_kw": -1})
    with pytest.raises(StateValidationError, match="charging"):
        VehicleState.from_dict({**base, "charging": "maybe"})


def test_phev_keeps_both_fuel_and_electric_fields() -> None:
    state = VehicleState.from_dict(
        {
            "vin": "9BWPHEV000000001",
            "captured_at": "2026-12-22T12:00:00Z",
            "fuel_level_percent": "60",
            "battery_level_percent": "40",
            "charging": False,
            "plugged_in": False,
        }
    )
    assert state.fuel_level_percent == 60.0
    assert state.battery_level_percent == 40.0
    assert state.charging is False


def test_extended_live_fields_roundtrip_and_status_maps() -> None:
    state = VehicleState.from_dict(
        {
            "vin": "VW1",
            "captured_at": "2026-12-22T14:05:00Z",
            "door_locks": {"frontLeft": "LOCKED", "rearLeft": "UNLOCKED", "sunRoof": "UNSUPPORTED"},
            "lights": {"parking": "OFF", "headlights": "ON", "unknown": "UNSUPPORTED"},
            "heading": "NORTH",
            "location_source": "vehicleStatus",
            "clamp_state": "OFF",
            "instrument_cluster_at": "2026-12-22T10:59:22-03:00",
            "online_checked_at": "2026-12-22T02:37:30.897Z",
            "online_status_code": "0",
            "service": {"next_service_km": 24680, "history": [{"title": "Revisão"}]},
            "health": {"status": "ALL_GOOD", "priority": "D", "maintenance": []},
            "vehicle_details": {
                "model_code": "CH24BY",
                "available_privileges": ["lockAndUnlockALL"],
            },
            "recalls": [{"code": "R1", "title": "Recall"}],
        }
    )
    assert state.door_locks == {"frontLeft": True, "rearLeft": False}
    assert state.lights == {"parking": False, "headlights": True}
    assert state.heading == "NORTH"
    assert state.location_source == "vehicleStatus"
    assert state.clamp_state == "OFF"
    assert state.instrument_cluster_at == datetime(2026, 12, 22, 13, 59, 22, tzinfo=UTC)
    assert state.online_checked_at == datetime(2026, 12, 22, 2, 37, 30, 897000, tzinfo=UTC)
    assert state.online_status_code == 0
    assert state.service["next_service_km"] == 24680
    assert state.health["status"] == "ALL_GOOD"
    assert state.vehicle_details["model_code"] == "CH24BY"
    assert state.recalls == ({"code": "R1", "title": "Recall"},)

    roundtrip = state.to_dict()
    assert roundtrip["instrument_cluster_at"] == "2026-12-22T13:59:22Z"
    assert roundtrip["door_locks"] == {"frontLeft": True, "rearLeft": False}
    assert roundtrip["recalls"] == [{"code": "R1", "title": "Recall"}]
    assert VehicleState.from_dict(roundtrip) == state


def test_car_on_signal_prefers_clamp_state_and_falls_back_to_engine() -> None:
    base = {"vin": "VW1", "captured_at": "2026-12-22T14:05:00Z"}
    cases = (
        ({"clamp_state": "OFF"}, False),
        ({"clamp_state": "off"}, False),
        ({"clamp_state": "ON"}, True),
        ({"clamp_state": " on "}, True),
        ({"clamp_state": "ACC"}, None),
        ({"clamp_state": ""}, None),
        ({"clamp_state": "UNKNOWN"}, None),
        ({"engine_running": True}, True),
        ({"engine_running": "false"}, False),
        ({"clamp_state": "OFF", "engine_running": True}, False),
        ({"clamp_state": "ON", "engine_running": False}, True),
        ({"clamp_state": "ACC", "engine_running": True}, True),
        ({}, None),
    )
    for extra, expected in cases:
        state = VehicleState.from_dict({**base, **extra})
        assert state.car_on is expected, extra


def test_with_location_merges_preserves_cached_timestamps_and_rejects_stale() -> None:
    captured = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
    located = datetime(2026, 12, 22, 13, 59, tzinfo=UTC)
    state = VehicleState(
        vin="VW1",
        captured_at=captured,
        odometer_km=1234.5,
        doors_locked=True,
        latitude=-23.55,
        longitude=-46.63,
        location_at=located,
        heading="NORTH",
        location_source="vehicleStatus",
        clamp_state="ON",
    )
    newer = datetime(2026, 12, 22, 14, 0, 30, tzinfo=UTC)
    reading = LocationReading(
        latitude=-23.54,
        longitude=-46.62,
        location_at=newer,
        heading="SOUTH",
        location_source="vehicleStatus",
    )
    new_capture = datetime(2026, 12, 22, 14, 0, 31, tzinfo=UTC)
    updated = state.with_location(reading, captured_at=new_capture)
    assert updated.latitude == -23.54
    assert updated.longitude == -46.62
    assert updated.location_at == newer
    assert updated.heading == "SOUTH"
    assert updated.captured_at == new_capture
    assert updated.odometer_km == 1234.5
    assert updated.doors_locked is True
    assert updated.clamp_state == "ON"

    # A timestamp-less location update keeps the cached location_at.
    no_timestamp = state.with_location(
        LocationReading(latitude=-23.53, longitude=-46.61),
        captured_at=new_capture,
    )
    assert no_timestamp.latitude == -23.53
    assert no_timestamp.location_at == located
    assert no_timestamp.heading == "NORTH"
    assert no_timestamp.location_source == "vehicleStatus"

    # Older timestamps are stale and must not overwrite newer cached data.
    stale = state.with_location(
        LocationReading(
            latitude=-23.99,
            longitude=-46.99,
            location_at=located - timedelta(seconds=30),
            heading="WEST",
        ),
        captured_at=new_capture,
    )
    assert stale is state

    # An identical reading causes no state churn.
    same = state.with_location(
        LocationReading(
            latitude=-23.55,
            longitude=-46.63,
            location_at=located,
            heading="NORTH",
            location_source="vehicleStatus",
        ),
        captured_at=new_capture,
    )
    assert same is state

    # Missing coordinates never blank cached lat/lon; heading/source can still merge.
    heading_only = state.with_location(LocationReading(heading="EAST"))
    assert heading_only.latitude == -23.55
    assert heading_only.longitude == -46.63
    assert heading_only.location_at == located
    assert heading_only.heading == "EAST"
    assert state.with_location(LocationReading()) is state


def test_extended_field_validation_errors() -> None:
    base = {"vin": "VW1", "captured_at": "2026-12-22T14:05:00Z"}
    with pytest.raises(StateValidationError, match="door_locks"):
        VehicleState.from_dict({**base, "door_locks": "bad"})
    with pytest.raises(StateValidationError, match="recalls"):
        VehicleState.from_dict({**base, "recalls": ["bad"]})
    with pytest.raises(StateValidationError, match="online_status_code"):
        VehicleState.from_dict({**base, "online_status_code": "abc"})


def test_trips_and_ethanol_roundtrip_and_validation() -> None:
    trips = {
        "available": True,
        "month": "2026-12",
        "summary": {
            "distance_km": 12.5,
            "trip_count": 2,
            "avg_fuel_economy_kmpl": 11.4,
            "avg_speed_kmh": 24.0,
        },
        "last_trip": None,
        "comparison": None,
        "recent_trips": [],
    }
    state = VehicleState.from_dict(
        {
            "vin": "VW1",
            "captured_at": "2026-12-22T12:00:00Z",
            "ethanol_level_percent": "55",
            "trips": trips,
        }
    )
    assert state.ethanol_level_percent == 55.0
    assert state.trips == trips
    data = state.to_dict()
    assert data["ethanol_level_percent"] == 55.0
    assert data["trips"] == trips
    assert VehicleState.from_dict(data) == state

    base = {"vin": "VW1", "captured_at": "2026-12-22T12:00:00Z"}
    with pytest.raises(StateValidationError, match="ethanol_level_percent"):
        VehicleState.from_dict({**base, "ethanol_level_percent": 101})
    with pytest.raises(StateValidationError, match="trips"):
        VehicleState.from_dict({**base, "trips": ["bad"]})
    with pytest.raises(StateValidationError, match="trips"):
        VehicleState(vin="VW1", captured_at=datetime(2026, 12, 22, 12, tzinfo=UTC), trips=[])  # type: ignore[arg-type]
