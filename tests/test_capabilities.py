"""Tests for generic multi-model capability and powertrain detection."""

from __future__ import annotations

from vwlib.capabilities import (
    Powertrain,
    VehicleCapabilities,
    derive_capabilities,
)


def test_nivus_ice_flex_defaults() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Nivus", "vehicleVersionName": "Highline"},
        config_payload={
            "telemetry": {"status": 1, "data": {"odometer": "1"}},
            "modules": {"carnet": True},
        },
        telemetry_data={"fuellevel": "50", "odometer": "1"},
    )
    assert caps.powertrain is Powertrain.ICE
    assert caps.fuel is True
    assert caps.electric is False
    assert caps.charging is False
    assert caps.telemetry is True
    assert caps.supports("honk") is True
    assert caps.is_supported("engine_start") is False


def test_tsi_suv_and_pickup_are_combustion_with_fuel() -> None:
    for model in ("T-Cross", "Taos", "Amarok", "Saveiro", "Polo TSI", "Golf GTI"):
        caps = derive_capabilities(
            info_payload={"vehicleModel": model},
            config_payload={"telemetry": {"status": 1, "data": {}}},
            telemetry_data={"fuellevel": "40", "long_fuel_consumption": "12.5"},
        )
        assert caps.powertrain in (Powertrain.ICE, Powertrain.FLEX), model
        assert caps.fuel is True, model
        assert caps.electric is False, model


def test_bev_detected_from_model_and_battery_data() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "ID.4", "vehicleVersionName": "Pro"},
        config_payload={},
        telemetry_data={
            "batteryLevel": "78",
            "range": "380",
            "charging": "true",
            "pluggedIn": "true",
            "chargePower": "11",
        },
    )
    assert caps.powertrain is Powertrain.BEV
    assert caps.fuel is False
    assert caps.electric is True
    assert caps.charging is True


def test_bev_without_model_name_uses_power_payload_fields() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Unknown EV"},
        telemetry_data={"soc": "55", "chargingStatus": "CHARGING"},
    )
    assert caps.powertrain is Powertrain.BEV
    assert caps.fuel is False
    assert caps.electric is True


def test_phev_detected_when_fuel_and_electric_data_present() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Tiguan", "vehicleVersionName": "eHybrid"},
        telemetry_data={"fuellevel": "70", "batteryLevel": "60", "charging": "false"},
    )
    assert caps.powertrain is Powertrain.PHEV
    assert caps.fuel is True
    assert caps.electric is True
    assert caps.charging is True


def test_unknown_sparse_vehicle_has_graceful_tristate_fallback() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Mystery"},
        config_payload={},
        status_data={},
        telemetry_data={},
    )
    assert caps.powertrain is Powertrain.UNKNOWN
    assert caps.fuel is None
    assert caps.electric is None
    assert caps.charging is None
    assert caps.honk is None
    # benign features default enabled, disruptive commands require explicit support
    assert caps.supports("lock_unlock") is True
    assert caps.supports("fuel") is True
    assert caps.supports("engine_start", default=False) is False
    assert caps.is_supported("engine_start") is False


def test_capability_flags_override_model_defaults() -> None:
    caps = derive_capabilities(
        info_payload={
            "vehicleModel": "Nivus",
            "privileges": {
                "remoteStartALL": {"capabilityStatus": "NOT_AVAILABLE"},
                "honkflash": {"capabilityStatus": "CAPABILITY_AVAILABLE"},
            },
        },
        config_payload={
            "privileges": {
                "remoteStartALL": {"capabilityStatus": "NOT_AVAILABLE"},
                "honkflash": {"capabilityStatus": "CAPABILITY_AVAILABLE"},
                "lockunlock": {"status": "UNAVAILABLE"},
            },
            "telemetry": {"status": 0},
        },
    )
    assert caps.engine_start is False
    assert caps.engine_stop is False
    assert caps.honk is True
    assert caps.flash is True
    assert caps.lock_unlock is False
    assert caps.telemetry is False


def test_capability_flags_available_values_and_charging_override() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "ID.4"},
        config_payload={
            "privileges": {
                "remoteStart": {"capabilityStatus": "AVAILABLE"},
                "charging": {"capabilityStatus": "NOT_AVAILABLE"},
            }
        },
    )
    assert caps.powertrain is Powertrain.BEV
    assert caps.engine_start is True
    assert caps.charging is False


def test_vehicle_capabilities_supports_and_to_dict() -> None:
    caps = VehicleCapabilities(
        powertrain=Powertrain.FLEX,
        lock_unlock=True,
        honk=None,
        flash=False,
        fuel=True,
        electric=False,
        flags={"fuel": True},
    )
    assert caps.supports("lock_unlock") is True
    assert caps.supports("honk") is True
    assert caps.supports("flash") is False
    assert caps.supports("engine_start", default=False) is False
    assert caps.is_combustion is True
    assert caps.is_electrified is False
    data = caps.to_dict()
    assert data["powertrain"] == "flex"
    assert data["flash"] is False
    assert data["flags"] == {"fuel": True}


def test_is_electric_flag_overrides_model_name_heuristics() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Golf"},
        config_payload={
            "vehicle": {"isElectric": True, "hasCarnet": True},
            "modules": {"carnet": True, "vwplay": True},
            "telemetry": {"status": 0, "data": None},
            "carnet": {
                "status": 1,
                "privileges": {
                    "lockAndUnlockALL": {"capabilityStatus": "AVAILABLE"},
                    "honkAndFlashALL": {"capabilityStatus": "AVAILABLE"},
                    "remoteStartALL": {"capabilityStatus": "UNAVAILABLE"},
                },
            },
        },
    )
    assert caps.powertrain is Powertrain.BEV
    assert caps.fuel is False
    assert caps.electric is True
    assert caps.lock_unlock is True
    assert caps.honk is True
    assert caps.flash is True
    assert caps.engine_start is False


def test_modules_carnet_false_gates_all_remote_commands() -> None:
    caps = derive_capabilities(
        info_payload={"vehicleModel": "Gol"},
        config_payload={
            "vehicle": {"hasCarnet": False, "hasVwPlay": False},
            "modules": {"carnet": False, "vwplay": False, "telemetry": False},
            "carnet": None,
            "telemetry": {"status": 0, "data": None},
        },
    )
    assert caps.lock_unlock is False
    assert caps.honk is False
    assert caps.flash is False
    assert caps.engine_start is False
    assert caps.engine_stop is False
    assert caps.telemetry is False
