"""Home Assistant runtime tests for the ha_meu_vw integration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_meu_vw.const import (
    CONF_ENABLE_COMMANDS,
    CONF_MOCK,
    CONF_PASSWORD,
    CONF_REGION,
    CONF_SESSION,
    CONF_SESSION_TOKEN,
    CONF_USERNAME,
    CONF_VIN,
    CONF_VINS,
    DOMAIN,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow loading the repo's custom_components in tests."""
    yield


async def test_mock_entry_setup_entities_and_services(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="mock-test",
        data={
            CONF_MOCK: True,
            CONF_USERNAME: "",
            CONF_PASSWORD: "",
            CONF_VIN: "",
            CONF_ENABLE_COMMANDS: True,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    lock_ids = hass.states.async_entity_ids("lock")
    assert len(lock_ids) == 1
    lock_id = lock_ids[0]
    assert hass.states.get(lock_id).state == "locked"

    image_ids = hass.states.async_entity_ids("image")
    assert len(image_ids) == 1
    image_state = hass.states.get(image_ids[0])
    assert image_state.attributes["doors_locked"] is True
    assert image_state.attributes["trunk_open"] is False
    assert image_state.attributes["image_model"] == "nivus"
    from homeassistant.components.image import async_get_image

    image = await async_get_image(hass, image_ids[0])
    assert image.content_type == "image/svg+xml"
    assert image.content.startswith(b"<svg ")
    assert b"data:image/webp;base64," in image.content

    sensor_ids = hass.states.async_entity_ids("sensor")
    assert any("odometer" in entity_id for entity_id in sensor_ids)
    assert any("fuel_level" in entity_id for entity_id in sensor_ids)
    assert hass.states.async_entity_ids("device_tracker")
    button_ids = hass.states.async_entity_ids("button")
    assert any("honk" in entity_id for entity_id in button_ids)
    assert any("start_engine" in entity_id for entity_id in button_ids)
    zapay_button_id = next(e for e in button_ids if e.endswith("_open_zapay"))
    assert hass.states.get(zapay_button_id).attributes["url"] == "https://vw.usezapay.com.br/"

    # Standard lock entity command -> mock client -> coordinator refresh.
    await hass.services.async_call("lock", "unlock", {"entity_id": lock_id}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(lock_id).state == "unlocked"

    # Custom honk service.
    await hass.services.async_call(
        DOMAIN,
        "honk",
        {"entity_id": lock_id},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, "honk")
    assert hass.services.has_service(DOMAIN, "engine_start")

    # Engine start button works in mock mode without a real SPIN.
    await hass.services.async_call(
        DOMAIN,
        "engine_start",
        {"entity_id": lock_id, "spin": "1234"},
        blocking=True,
    )
    await hass.async_block_till_done()

    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await hass.async_block_till_done()

    tracker_ids = hass.states.async_entity_ids("device_tracker")
    tracker_state = hass.states.get(tracker_ids[0])
    assert tracker_state.attributes["latitude"] == -23.5505
    assert tracker_state.attributes["longitude"] == -46.6333
    assert tracker_state.attributes["heading"] == "NORTH"
    assert tracker_state.attributes["location_source"] == "vehicleStatus"
    sensor_state = hass.states.get(next(e for e in sensor_ids if "odometer" in e))
    assert sensor_state.state == "12345.6"

    # Extended live-verified entities/attributes from the mock fixture.
    new_sensor_keys = (
        "next_service",
        "warranty",
        "service_plan",
        "service_dealer",
        "vehicle_health",
        "recalls",
        "vehicle_details",
        "clamp_state",
        "instrument_cluster_time",
        "heading",
        "ethanol_level",
        "trip_distance_month",
        "trip_count_month",
        "trip_avg_fuel_economy",
        "trip_avg_speed",
        "last_trip_distance",
        "last_trip_fuel_economy",
        "last_trip_avg_speed",
        "last_trip_stops",
        "last_trip_start",
        "last_trip_end",
        "zapay",
    )
    for key in new_sensor_keys:
        assert any(key in entity_id for entity_id in sensor_ids), key
    next_service_state = hass.states.get(next(e for e in sensor_ids if "next_service" in e))
    assert next_service_state.state == "24680"
    assert next_service_state.attributes["next_service_date"] == "2027-06-15"
    assert next_service_state.attributes["warranty_status"] == "HAS_WARRANTY"
    assert next_service_state.attributes["plan"]["revision"] == 3
    assert next_service_state.attributes["dealer"]["partner_id"] == "0067"
    plan_state = hass.states.get(next(e for e in sensor_ids if "service_plan" in e))
    assert plan_state.state == "Terceira Revisão - 30.000 Km ou 3 ano(s)"
    assert plan_state.attributes["plan_available"] is True
    assert len(plan_state.attributes["offers"]) == 2
    assert plan_state.attributes["seals"]["seal_ok"] is True
    assert plan_state.attributes["scheduled"]["scheduled"] is False
    dealer_state = hass.states.get(next(e for e in sensor_ids if "service_dealer" in e))
    assert dealer_state.state == "Concessionária Exemplo"
    assert dealer_state.attributes["dealer"]["partner_id"] == "0067"
    assert dealer_state.attributes["localization"]["city"] == "Cidade Exemplo"
    recalls_state = hass.states.get(next(e for e in sensor_ids if e.endswith("_recalls")))
    assert recalls_state.state == "1"
    assert recalls_state.attributes["recall_count"] == 1
    assert recalls_state.attributes["has_recall"] is True
    assert recalls_state.attributes["recall_scheduled"] is False
    assert recalls_state.attributes["recalls"][0]["campaign_id"] == "RC-2026-001"
    trip_distance_state = hass.states.get(next(e for e in sensor_ids if "trip_distance_month" in e))
    assert trip_distance_state.state == "320.5"
    assert trip_distance_state.attributes["trips"]["summary"]["trip_count"] == 18
    assert "locations" not in str(trip_distance_state.attributes)
    assert hass.states.get(next(e for e in sensor_ids if "trip_count_month" in e)).state == "18"
    assert (
        hass.states.get(next(e for e in sensor_ids if "trip_avg_fuel_economy" in e)).state == "12.4"
    )
    assert hass.states.get(next(e for e in sensor_ids if "trip_avg_speed" in e)).state == "28.5"
    assert hass.states.get(next(e for e in sensor_ids if "last_trip_distance" in e)).state == "14.2"
    assert (
        hass.states.get(next(e for e in sensor_ids if "last_trip_fuel_economy" in e)).state
        == "13.1"
    )
    assert (
        hass.states.get(next(e for e in sensor_ids if "last_trip_avg_speed" in e)).state == "31.0"
    )
    assert hass.states.get(next(e for e in sensor_ids if "last_trip_stops" in e)).state == "2"
    assert hass.states.get(next(e for e in sensor_ids if "last_trip_start" in e)).state.startswith(
        "2026-12-21T11:10:00"
    )
    assert hass.states.get(next(e for e in sensor_ids if "last_trip_end" in e)).state.startswith(
        "2026-12-21T11:42:00"
    )
    assert hass.states.get(next(e for e in sensor_ids if "ethanol_level" in e)).state == "55.0"
    health_state = hass.states.get(next(e for e in sensor_ids if "vehicle_health" in e))
    assert health_state.state == "ALL_GOOD"
    assert health_state.attributes["priority"] == "D"
    details_state = hass.states.get(next(e for e in sensor_ids if "vehicle_details" in e))
    assert details_state.state == "CH24BY"
    assert details_state.attributes["engine"].startswith("R3 1,0l")
    assert "lockAndUnlockALL" in details_state.attributes["available_privileges"]
    assert details_state.attributes["telemetry_status_code"] == -1
    assert details_state.attributes["telemetry_fresh"] is False
    zapay_state = hass.states.get(next(e for e in sensor_ids if e.endswith("_zapay")))
    assert zapay_state.state == "https://vw.usezapay.com.br/"
    assert zapay_state.attributes["url"] == "https://vw.usezapay.com.br/"
    assert zapay_state.attributes["informational_only"] is True
    with patch(
        "custom_components.ha_meu_vw.button.persistent_notification.async_create"
    ) as create_notification:
        await hass.services.async_call(
            "button", "press", {"entity_id": zapay_button_id}, blocking=True
        )
        await hass.async_block_till_done()
    assert create_notification.call_count == 1
    assert "https://vw.usezapay.com.br/" in create_notification.call_args.args[1]
    assert hass.services.has_service("persistent_notification", "create")
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.enable_trips is True
    binary_ids = hass.states.async_entity_ids("binary_sensor")
    assert any("front_left" in e and "lock" in e for e in binary_ids)
    assert any("parking" in e for e in binary_ids)
    lock_state = hass.states.get(lock_id)
    assert lock_state.attributes["door_locks"]["frontLeft"] is True
    online_state = hass.states.get(next(e for e in binary_ids if "online" in e))
    assert online_state.attributes["status_code"] == 0
    assert online_state.attributes["last_checked"] == "2026-12-21T11:59:00+00:00"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def _start_credentials_flow(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert set(result["menu_options"]) >= {"credentials", "token", "mock"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "credentials"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    return result


async def _submit_credentials(hass, username: str, password: str):
    result = await _start_credentials_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: username, CONF_PASSWORD: password},
    )


async def test_image_rendering_runs_off_event_loop(hass, monkeypatch) -> None:
    import threading
    from dataclasses import replace

    from custom_components.ha_meu_vw import image as image_module

    loop_thread = threading.get_ident()
    original_render = image_module.render_car_svg
    render_threads: list[int] = []

    def tracking_render(state, **kwargs):
        render_threads.append(threading.get_ident())
        return original_render(state, **kwargs)

    monkeypatch.setattr(image_module, "render_car_svg", tracking_render)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="image-off-loop-test",
        data={CONF_MOCK: True, CONF_USERNAME: "", CONF_PASSWORD: ""},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert render_threads
    assert all(thread != loop_thread for thread in render_threads)

    # A coordinator update with a new layer signature must also render
    # off-loop and write the updated image entity state.
    coordinator = hass.data[DOMAIN][entry.entry_id]
    vin, snapshot = next(iter(coordinator.data.items()))
    updated_state = replace(
        snapshot.state,
        doors_open={**snapshot.state.doors_open, "frontLeft": True},
    )
    before = len(render_threads)
    coordinator.async_set_updated_data({vin: replace(snapshot, state=updated_state)})
    await hass.async_block_till_done()
    assert len(render_threads) > before
    assert all(thread != loop_thread for thread in render_threads)
    image_id = hass.states.async_entity_ids("image")[0]
    assert "frontLeft" in hass.states.get(image_id).attributes["open_doors"]


async def test_config_flow_mock_mode(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "mock"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MOCK] is True
    assert result["data"][CONF_VIN] == ""
    await hass.async_block_till_done()


class _FakeAuthClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.closed = False

    def login(self) -> None:
        if self.fail:
            from custom_components.ha_meu_vw.vwlib.auth import AuthError

            raise AuthError("invalid credentials")

    def list_vehicles(self):
        from custom_components.ha_meu_vw.vwlib.client import VehicleInfo

        return [VehicleInfo(vin="9BWZZZ377VT004251", model="Nivus")]

    @property
    def session(self):
        from datetime import datetime, timedelta

        from custom_components.ha_meu_vw.vwlib.auth import Session

        return Session(
            access_token="test-access",
            refresh_token="test-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            id_token="test-id",
        )

    def close(self) -> None:
        self.closed = True


async def test_config_flow_live_validates_and_stores_session(hass):
    fake = _FakeAuthClient()
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] == "driver@example.test"
    assert result["data"][CONF_SESSION]["access_token"] == "test-access"
    assert fake.closed is True


async def test_config_flow_live_invalid_auth_shows_error(hass):
    fake = _FakeAuthClient(fail=True)
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "wrong")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert fake.closed is True


async def test_config_flow_requires_credentials(hass):
    result = await _submit_credentials(hass, "", "")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {
        CONF_USERNAME: "credentials_required",
        CONF_PASSWORD: "credentials_required",
    }


async def test_diagnostics_redacts_secrets(hass):
    from custom_components.ha_meu_vw.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="diag-test",
        data={
            CONF_MOCK: True,
            CONF_USERNAME: "driver@example.test",
            CONF_PASSWORD: "super-secret-password",
            CONF_SESSION_TOKEN: "super-secret-token",
            "session": {"access_token": "secret-access", "refresh_token": "secret-refresh"},
        },
        options={"spin": "9876"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    blob = repr(diagnostics)
    for secret in (
        "driver@example.test",
        "super-secret-password",
        "super-secret-token",
        "secret-access",
        "secret-refresh",
        "9876",
    ):
        assert secret not in blob
    assert diagnostics["coordinator"]["vehicles"]


async def test_options_flow_updates_and_reloads(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="options-test",
        data={CONF_MOCK: True, CONF_ENABLE_COMMANDS: True},
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "poll_interval": 600,
            "enable_location_tracking": False,
            "location_poll_interval": 45,
            "location_grace_period": 180,
            "vins": [],
            "spin": "9999",
            "enable_commands": False,
            "enable_trips": False,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["poll_interval"] == 600
    assert entry.options["enable_location_tracking"] is False
    assert entry.options["location_poll_interval"] == 45
    assert entry.options["location_grace_period"] == 180
    assert entry.options["vins"] == []
    assert entry.options["spin"] == "9999"
    assert entry.options["enable_commands"] is False
    assert entry.options["enable_trips"] is False
    assert entry.state is ConfigEntryState.LOADED
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.enable_trips is False
    assert coordinator.enable_location_tracking is False
    assert coordinator.location_poll_interval == 45
    assert coordinator.location_grace_period == 180
    assert coordinator.update_interval.total_seconds() == 600

    # Commands are disabled after the options reload.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "unlock", {"vin": "VWMOCK00000000001"}, blocking=True
        )


class _FakeFleetClient:
    """Fake live client returning three differently-powered vehicles."""

    def __init__(self, *_args, **_kwargs) -> None:
        from datetime import datetime

        from custom_components.ha_meu_vw.vwlib.auth import Session
        from custom_components.ha_meu_vw.vwlib.capabilities import (
            Powertrain,
            VehicleCapabilities,
            derive_capabilities,
        )
        from custom_components.ha_meu_vw.vwlib.client import VehicleInfo
        from custom_components.ha_meu_vw.vwlib.models import VehicleState

        self._now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
        self._session = Session(
            access_token="fleet-access",
            refresh_token="fleet-refresh",
            expires_at=datetime(2026, 12, 22, 13, 0, tzinfo=UTC),
        )
        self._caps = {
            "9BWEV00000000001": derive_capabilities(
                info_payload={"vehicleModel": "ID.4"},
                telemetry_data={"soc": "75", "charging": "true"},
            ),
            "9BWICE0000000002": derive_capabilities(
                info_payload={
                    "vehicleModel": "Polo TSI",
                    "privileges": {
                        "lockAndUnlockALL": {"capabilityStatus": "AVAILABLE"},
                        "honkAndFlashALL": {"capabilityStatus": "AVAILABLE"},
                    },
                },
                telemetry_data={"fuellevel": "50"},
            ),
            "9BWUNK0000000003": VehicleCapabilities(),
        }
        self._info = {
            "9BWEV00000000001": VehicleInfo(
                vin="9BWEV00000000001",
                nickname="ID 4",
                model="ID.4",
                capabilities=self._caps["9BWEV00000000001"],
            ),
            "9BWICE0000000002": VehicleInfo(
                vin="9BWICE0000000002",
                nickname="Polo",
                model="Polo",
                version_name="TSI",
                capabilities=self._caps["9BWICE0000000002"],
            ),
            "9BWUNK0000000003": VehicleInfo(
                vin="9BWUNK0000000003",
                nickname="Mystery",
                model="Mystery",
                capabilities=self._caps["9BWUNK0000000003"],
            ),
        }
        self._states = {
            "9BWEV00000000001": VehicleState(
                vin="9BWEV00000000001",
                captured_at=self._now,
                odometer_km=1200.0,
                battery_voltage=12.6,
                battery_level_percent=75.0,
                range_km=350.0,
                charging=True,
                plugged_in=True,
                charge_power_kw=11.0,
                doors_locked=True,
                doors_open={"frontLeft": False, "trunk": False},
                windows_open={"frontLeft": False},
                latitude=-23.5,
                longitude=-46.6,
                online=True,
            ),
            "9BWICE0000000002": VehicleState(
                vin="9BWICE0000000002",
                captured_at=self._now,
                odometer_km=5000.0,
                fuel_level_percent=50.0,
                fuel_consumption_kmpl=14.0,
                doors_locked=False,
                doors_open={"frontLeft": False},
                windows_open={"frontLeft": False},
                online=False,
            ),
            "9BWUNK0000000003": VehicleState(
                vin="9BWUNK0000000003",
                captured_at=self._now,
                odometer_km=10.0,
                doors_locked=True,
            ),
        }
        # Silence unused import warning while documenting intent.
        assert Powertrain is not None

    @property
    def session(self):
        return self._session

    def login(self) -> None:
        return None

    def list_vehicles(self):
        return list(self._info.values())

    def get_capabilities(self, vin: str):
        return self._caps[vin.upper()]

    def get_telemetry(self, vin: str):
        return self._states[vin.upper()]

    def send_command(self, vin, command, *, spin=None, pairing=None):
        from custom_components.ha_meu_vw.vwlib.client import CommandResult

        return CommandResult(success=True, message=f"{command.value} fake", correlation_id="c1")

    def close(self) -> None:
        return None


async def test_multi_vehicle_generic_entities(hass):
    from homeassistant.helpers import entity_registry as er

    with patch(
        "custom_components.ha_meu_vw.coordinator.create_client",
        side_effect=lambda *a, **k: _FakeFleetClient(),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id="fleet-test",
            data={
                CONF_MOCK: False,
                CONF_USERNAME: "driver@example.test",
                CONF_PASSWORD: "pw",
                CONF_ENABLE_COMMANDS: True,
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    by_vin: dict[str, set[str]] = {}
    for item in entries:
        for vin in (
            "9BWEV00000000001",
            "9BWICE0000000002",
            "9BWUNK0000000003",
        ):
            if vin in item.unique_id:
                by_vin.setdefault(vin, set()).add(item.unique_id)

    bev = by_vin["9BWEV00000000001"]
    ice = by_vin["9BWICE0000000002"]
    unknown = by_vin["9BWUNK0000000003"]

    assert any(key.endswith("_sensor_battery_level") for key in bev)
    assert not any(key.endswith("_sensor_fuel_level") for key in bev)
    assert any(key.endswith("_binary_charging") for key in bev)
    assert not any(key.endswith("_binary_engine_running") for key in bev)
    assert not any(key.endswith("_button_engine_start") for key in bev)
    assert any(key.endswith("_lock") for key in bev)
    assert any(key.endswith("_device_tracker") for key in bev)

    assert any(key.endswith("_sensor_fuel_level") for key in ice)
    assert not any(key.endswith("_sensor_battery_level") for key in ice)
    assert any(key.endswith("_binary_engine_running") for key in ice)
    assert any(key.endswith("_button_honk") for key in ice)

    # Unknown model: graceful baseline + fallback entities, no crash.
    assert any(key.endswith("_lock") for key in unknown)
    assert any(key.endswith("_sensor_odometer") for key in unknown)
    assert any(key.endswith("_sensor_fuel_level") for key in unknown)
    # No EV fields/capability for the unknown car -> no invented EV sensors.
    assert not any(key.endswith("_sensor_battery_level") for key in unknown)


async def test_reauth_flow_updates_credentials_and_session(hass):
    fake = _FakeAuthClient()
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="reauth-test",
        data={
            CONF_MOCK: False,
            CONF_USERNAME: "old@example.test",
            CONF_PASSWORD: "old-password",
            CONF_REGION: "BR",
        },
        options={},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
                "unique_id": entry.unique_id,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "new@example.test",
                CONF_PASSWORD: "new-password",
                CONF_SESSION_TOKEN: "",
            },
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_USERNAME] == "new@example.test"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_SESSION]["access_token"] == "test-access"


class _FakeInteractiveSession:
    def __init__(self) -> None:
        from custom_components.ha_meu_vw.vwlib.auth import (
            InteractiveLoginField,
            InteractiveLoginStep,
        )

        self.step = InteractiveLoginStep(
            kind="form",
            url="https://identity.na.vwgroup.io/login/otp",
            title="OTP required",
            message="Enter the verification code",
            fields=(
                InteractiveLoginField(
                    name="otp-code",
                    kind="text",
                    label="Verification code",
                    required=True,
                ),
                InteractiveLoginField(
                    name="remember[me]",
                    kind="checkbox",
                    label="Remember this device",
                    required=False,
                    value=True,
                ),
                InteractiveLoginField(
                    name="method",
                    kind="select",
                    label="Delivery method",
                    required=False,
                    value="sms",
                    options=(("sms", "SMS"), ("email", "E-mail")),
                ),
            ),
            hidden={"_csrf": "synthetic-csrf"},
            action="https://identity.na.vwgroup.io/login/otp",
            method="post",
        )
        self.submissions: list[dict[str, object]] = []

    def start(self):
        return self.step

    def submit(self, values):
        from datetime import UTC, datetime, timedelta

        from custom_components.ha_meu_vw.vwlib.auth import AuthError, Session

        self.submissions.append(dict(values))
        if values.get("otp-code") != "123456":
            raise AuthError("Invalid verification code")
        return Session(
            access_token="interactive-access",
            refresh_token="interactive-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            id_token="interactive-id",
        )


class _FakeInteractiveAuth:
    def __init__(self) -> None:
        self.session = _FakeInteractiveSession()
        self.calls: list[tuple[str, str]] = []

    def start_interactive_login(self, username: str, password: str):
        self.calls.append((username, password))
        return self.session


class _FakeInteractiveClient(_FakeAuthClient):
    def __init__(self) -> None:
        super().__init__()
        self.auth = _FakeInteractiveAuth()

    def login(self) -> None:
        return None


async def test_config_flow_interactive_step_renders_and_completes(hass):
    fake = _FakeInteractiveClient()
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "interactive"
        assert result["description_placeholders"]["title"] == "OTP required"
        assert "verification code" in result["description_placeholders"]["message"].lower()
        assert (
            result["description_placeholders"]["url"] == "https://identity.na.vwgroup.io/login/otp"
        )
        assert "Verification code" in result["description_placeholders"]["fields"]
        schema_keys = [str(getattr(key, "schema", key)) for key in result["data_schema"].schema]
        assert "otp_code" in schema_keys
        assert "remember_me" in schema_keys
        assert all(
            key.replace("_", "").isalnum() and not key.startswith("_") for key in schema_keys
        )
        from homeassistant.helpers import selector as ha_selector

        schema_values = {
            str(getattr(key, "schema", key)): value
            for key, value in result["data_schema"].schema.items()
        }
        assert isinstance(schema_values["otp_code"], ha_selector.TextSelector)
        assert isinstance(schema_values["remember_me"], ha_selector.BooleanSelector)
        assert isinstance(schema_values["method"], ha_selector.SelectSelector)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "otp_code": "123456",
                "remember_me": False,
                "method": "email",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] == "driver@example.test"
    assert result["data"][CONF_SESSION]["access_token"] == "interactive-access"
    assert fake.closed is True
    interaction = fake.auth.session
    assert interaction.submissions == [
        {
            "otp-code": "123456",
            "remember[me]": False,
            "method": "email",
        }
    ]


async def test_config_flow_manual_auth_session_token_fallback(hass):
    from custom_components.ha_meu_vw.vwlib.auth import InteractiveLoginStep

    class _ManualInteractive(_FakeInteractiveSession):
        def start(self):
            return InteractiveLoginStep(
                kind="manual",
                url="https://identity.na.vwgroup.io/challenge",
                title="CAPTCHA required",
                message="Complete the challenge in the official app",
                instructions="Paste a refresh token after verification.",
            )

    fake_interactive = _FakeInteractiveClient()
    fake_interactive.auth.session = _ManualInteractive()
    fake_validation = _FakeAuthClient()
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        side_effect=[(fake_interactive, None), (fake_validation, None)],
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "manual_auth"
        assert result["description_placeholders"]["title"] == "CAPTCHA required"
        assert "Paste a refresh token" in result["description_placeholders"]["instructions"]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_SESSION_TOKEN: "pasted-refresh-token"},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SESSION_TOKEN] == "pasted-refresh-token"
    assert result["data"][CONF_SESSION]["access_token"] == "test-access"
    assert fake_validation.closed is True


async def test_reauth_flow_supports_interactive_steps(hass):
    fake = _FakeInteractiveClient()
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="reauth-interactive-test",
        data={
            CONF_MOCK: False,
            CONF_USERNAME: "old@example.test",
            CONF_PASSWORD: "old-password",
            CONF_REGION: "BR",
        },
        options={},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
                "unique_id": entry.unique_id,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_USERNAME: "new@example.test",
                CONF_PASSWORD: "new-password",
                CONF_SESSION_TOKEN: "",
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "interactive"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"otp_code": "123456", "remember_me": True, "method": "sms"},
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_USERNAME] == "new@example.test"
    assert entry.data[CONF_SESSION]["access_token"] == "interactive-access"
    assert fake.closed is True


class _FakeTermsClient(_FakeAuthClient):
    def __init__(self, *, fetch_error: bool = False) -> None:
        super().__init__()
        self.fetch_error = fetch_error
        self.accept_terms_calls: list[tuple[str, object, object]] = []
        self.owner_calls: list[tuple[str, str, str]] = []
        self.privacy_calls: list[tuple[str, str]] = []
        self._config_payload = {
            "carnet": {
                "associationStatus": "ASSOCIATION_PENDING",
                "tosStatus": "TOS_PENDING",
            }
        }

    def needs_terms_acceptance(self, vin=None) -> bool:
        del vin
        return True

    def fetch_carnet_terms(self):
        if self.fetch_error:
            raise RuntimeError("terms endpoint unavailable")
        return {
            "title": "Termos Carro Conectado",
            "manifest": {"version": 3, "text": "Synthetic terms"},
            "manifestVersion": "3",
            "url": "https://example.test/terms",
        }

    def accept_carnet_terms(self, vin, *, manifest=None, manifest_version=None):
        self.accept_terms_calls.append((vin, manifest, manifest_version))
        return {}

    def accept_owner_terms(self, vin, first_name, last_name):
        self.owner_calls.append((vin, first_name, last_name))
        return {}

    def accept_privacy_terms(self, first_name, last_name):
        self.privacy_calls.append((first_name, last_name))
        return {}


async def test_config_flow_accept_terms_step_creates_entry(hass):
    fake = _FakeTermsClient()
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        assert result["description_placeholders"]["title"] == "Termos Carro Conectado"
        assert result["description_placeholders"]["manifest_version"] == "3"
        assert result["description_placeholders"]["vin"] == "9BWZZZ377VT004251"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "accept_terms": True,
                "first_name": "Ana",
                "last_name": "Silva",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_SESSION]["access_token"] == "test-access"
    assert fake.accept_terms_calls == [
        (
            "9BWZZZ377VT004251",
            {"version": 3, "text": "Synthetic terms"},
            "3",
        )
    ]
    assert fake.owner_calls == [("9BWZZZ377VT004251", "Ana", "Silva")]
    assert fake.privacy_calls == [("Ana", "Silva")]
    assert fake.closed is True


async def test_config_flow_decline_terms_aborts(hass):
    fake = _FakeTermsClient()
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"accept_terms": False, "first_name": "", "last_name": ""},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "terms_declined"
    assert fake.accept_terms_calls == []
    assert fake.closed is True


async def test_config_flow_terms_fetch_failure_shows_error_and_allows_retry(hass):
    fake = _FakeTermsClient(fetch_error=True)
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "secret-password")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        assert result["errors"] == {"base": "terms_unavailable"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"accept_terms": True, "first_name": "Ana", "last_name": "Silva"},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake.accept_terms_calls == [("9BWZZZ377VT004251", None, None)]
    assert fake.closed is True


async def test_credentials_form_only_asks_email_and_password(hass):
    result = await _start_credentials_flow(hass)
    keys = {str(getattr(key, "schema", key)) for key in result["data_schema"].schema}
    assert keys == {CONF_USERNAME, CONF_PASSWORD}
    assert result["step_id"] == "credentials"


async def test_credentials_password_is_preserved_and_username_trimmed(hass):
    fake = _FakeAuthClient()
    captured: dict[str, str] = {}

    def _fake_build(**kwargs):
        captured.update(kwargs)
        return fake, None

    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        side_effect=_fake_build,
    ):
        result = await _submit_credentials(hass, "  driver@example.test  ", "  pass with spaces  ")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert captured["username"] == "driver@example.test"
    assert captured["password"] == "  pass with spaces  "
    assert captured["region"] == "BR"
    assert captured["session_token"] == ""


async def test_advanced_token_flow_hashes_unique_id_and_creates_entry(hass):
    fake = _FakeAuthClient()
    token = "synthetic-refresh-token-for-flow-test"
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ) as build:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "token"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "token"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SESSION_TOKEN: token}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data[CONF_SESSION_TOKEN] == token
    assert entry.data[CONF_USERNAME] == ""
    assert entry.data[CONF_PASSWORD] == ""
    assert entry.data[CONF_SESSION]["access_token"] == "test-access"
    assert entry.unique_id.startswith("token-")
    assert token not in entry.unique_id
    assert build.call_args.kwargs["session_token"] == token


async def test_multi_vehicle_options_select_subset_and_reload(hass):
    with patch(
        "custom_components.ha_meu_vw.coordinator.create_client",
        side_effect=lambda *a, **k: _FakeFleetClient(),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id="fleet-options-test",
            data={
                CONF_MOCK: False,
                CONF_USERNAME: "driver@example.test",
                CONF_PASSWORD: "pw",
                CONF_ENABLE_COMMANDS: True,
            },
            options={},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = hass.data[DOMAIN][entry.entry_id]
        assert set(coordinator.data) == {
            "9BWEV00000000001",
            "9BWICE0000000002",
            "9BWUNK0000000003",
        }

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        schema = {
            str(getattr(key, "schema", key)): value
            for key, value in result["data_schema"].schema.items()
        }
        assert CONF_VINS in schema
        assert "enable_location_tracking" in schema
        assert "location_poll_interval" in schema
        assert "location_grace_period" in schema
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "poll_interval": 300,
                "vins": ["9BWEV00000000001", "9BWICE0000000002"],
                "spin": "",
                "enable_commands": True,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_VINS] == ["9BWEV00000000001", "9BWICE0000000002"]
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert set(coordinator.data) == {
        "9BWEV00000000001",
        "9BWICE0000000002",
    }


class _RaisingAuth:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    def start_interactive_login(self, username: str, password: str):
        del username, password
        return self

    def start(self):
        raise self.exc


class _RaisingInteractiveClient(_FakeAuthClient):
    def __init__(self, exc: BaseException) -> None:
        super().__init__()
        self.auth = _RaisingAuth(exc)


async def test_credentials_failure_surfaces_scrubbed_diagnostic_detail(hass, caplog):
    import logging

    from custom_components.ha_meu_vw.vwlib.auth import AuthError

    caplog.set_level(logging.DEBUG)
    secret_password = "Secret-Password-123"
    exc = AuthError(
        f"VW login requires attention (HTTP 403): Access denied for {secret_password} token=raw-secret-token",
        status_code=403,
        error_code="access_denied",
        stage="password",
    )
    fake = _RaisingInteractiveClient(exc)
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", secret_password)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}
    detail = result["description_placeholders"]["error_detail"]
    assert "HTTP 403" in detail
    assert "Access denied" in detail
    assert "AuthError" in detail
    assert secret_password not in detail
    assert "raw-secret-token" not in detail
    assert "token=***" in detail
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "HTTP 403" in logs
    assert secret_password not in logs
    assert "raw-secret-token" not in logs


async def test_credentials_network_failure_maps_to_cannot_connect_with_detail(hass):
    from custom_components.ha_meu_vw.vwlib.auth import AuthNetworkError

    fake = _RaisingInteractiveClient(
        AuthNetworkError("VW GET request failed: ConnectionError: dns failed", stage="authorize")
    )
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "pw")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert "AuthNetworkError" in result["description_placeholders"]["error_detail"]
    assert "ConnectionError" in result["description_placeholders"]["error_detail"]


class _FakeBrowserAuth:
    def __init__(self, session=None, error: BaseException | None = None) -> None:
        self.session = session
        self.error = error
        self.calls: list[tuple[str, str | None]] = []

    def complete_manual_callback(self, callback_url: str, *, expected_state: str | None = None):
        from datetime import UTC, datetime, timedelta

        from custom_components.ha_meu_vw.vwlib.auth import Session

        self.calls.append((callback_url, expected_state))
        if self.error is not None:
            raise self.error
        return self.session or Session(
            access_token="browser-access",
            refresh_token="browser-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            id_token="browser-id",
        )


class _FakeBrowserClient(_FakeAuthClient):
    def __init__(self, *, error: BaseException | None = None) -> None:
        super().__init__()
        self.auth = _FakeBrowserAuth(error=error)


async def test_browser_signin_flow_creates_entry(hass):
    fake = _FakeBrowserClient()
    callback = "myvw://callback#code=browser-code&state=flow-state"
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert "browser" in result["menu_options"]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "browser"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "browser"
        assert "identity.na.vwgroup.io" in result["description_placeholders"]["authorize_url"]
        assert "/oidc/v1/authorize" in result["description_placeholders"]["authorize_url"]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": callback}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "Meu VW (browser sign-in)"
    assert entry.data[CONF_SESSION]["access_token"] == "browser-access"
    assert entry.data[CONF_USERNAME] == ""
    assert entry.data[CONF_PASSWORD] == ""
    assert entry.unique_id.startswith("browser-")
    assert "browser-refresh" not in entry.unique_id
    assert fake.auth.calls == [(callback, fake.auth.calls[0][1])]
    assert fake.auth.calls[0][1]


async def test_browser_signin_failure_shows_detail_and_new_url(hass):
    from custom_components.ha_meu_vw.vwlib.auth import AuthError

    fake = _FakeBrowserClient(
        error=AuthError("VW callback URL did not contain a code", stage="callback")
    )
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(fake, None),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "browser"}
        )
        first_url = result["description_placeholders"]["authorize_url"]
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"callback_url": "myvw://callback#state=bad"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "browser"
    assert result["errors"] == {"base": "invalid_auth"}
    assert "did not contain a code" in result["description_placeholders"]["error_detail"]
    assert result["description_placeholders"]["authorize_url"] != first_url


def _live_like_login_transport(
    *,
    password_response: dict | None = None,
    identifier_response: dict | None = None,
):
    """Real VwAuthClient transport reaching a synthetic live-shaped password page."""
    from conftest import FakeHttpTransport

    from custom_components.ha_meu_vw.vwlib.auth import DEFAULT_CLIENT_ID

    identity = "https://identity.na.vwgroup.io"
    signin = f"{identity}/signin-service/v1/{DEFAULT_CLIENT_ID}"
    transport = FakeHttpTransport()
    transport.add(
        "GET",
        lambda url: url.startswith(f"{identity}/oidc/v1/authorize?"),
        status=302,
        headers={"Location": f"{signin}?relayState=relay-0"},
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{signin}?relayState="),
        body=(Path(__file__).parent / "fixtures" / "auth_login_identifier.html").read_text(
            encoding="utf-8"
        ),
    )
    transport.add(
        "POST",
        f"{signin}/login/identifier",
        **(
            identifier_response
            or {
                "status": 303,
                "headers": {"Location": f"{signin}/login/authenticate?relayState=relay-p"},
            }
        ),
    )
    password_page = (
        "<!DOCTYPE html><html><head><title>Fazer login - Introduzir senha</title>"
        "<script>window._IDK = {templateModel: {"
        'template: "loginAuthenticate", hmac: "h", relayState: "relay-p",'
        ' postAction: "login/authenticate", error: null'
        '}, csrf_parameterName: "_csrf", csrf_token: "c"};</script>'
        '</head><body><div id="app"></div></body></html>'
    )
    transport.add(
        "GET",
        lambda url: url.startswith(f"{signin}/login/authenticate?"),
        body=password_page,
    )
    transport.add(
        "POST",
        f"{signin}/login/authenticate",
        **(
            password_response
            or {
                "status": 401,
                "json_data": {"error": "invalid", "error_description": "Invalid password"},
            }
        ),
    )
    return transport


@pytest.mark.parametrize(
    ("case", "expected_detail"),
    [
        (
            "identifier_400",
            ["HTTP 400", "identifier denied by VW"],
        ),
        (
            "password_400_general",
            ["HTTP 400", "Acesso bloqueado", "Muitas tentativas de login"],
        ),
        (
            "password_401",
            ["HTTP 401", "Invalid password"],
        ),
    ],
)
async def test_config_flow_surfaces_real_vw_http_400_401_details(hass, case, expected_detail):
    from custom_components.ha_meu_vw.vwlib.auth import MemorySessionStore, VwAuthClient
    from custom_components.ha_meu_vw.vwlib.client import VwVehicleClient
    from custom_components.ha_meu_vw.vwlib.config import ClientConfig

    if case == "identifier_400":
        transport = _live_like_login_transport(
            identifier_response={
                "status": 400,
                "json_data": {"error": "access_denied", "message": "identifier denied by VW"},
            }
        )
    elif case == "password_400_general":
        general_error = (
            "<!DOCTYPE html><html><head><title>Volkswagen ID</title></head><body>"
            "<div>Alguma coisa deu errado. Tente novamente.</div>"
            "<script>window._IDK = {templateModel: {"
            'template: "generalErrorBranded", errorTitle: "Acesso bloqueado",'
            ' errorDescription: "Muitas tentativas de login"}, csrf_token: "x"'
            "};</script></body></html>"
        )
        transport = _live_like_login_transport(
            password_response={
                "status": 400,
                "body": general_error,
                "headers": {"Content-Type": "text/html"},
            }
        )
    else:
        transport = _live_like_login_transport(
            password_response={
                "status": 401,
                "json_data": {
                    "error": "login.errors.password_invalid",
                    "error_description": "Invalid password",
                },
            }
        )

    client = VwVehicleClient(
        ClientConfig(username="driver@example.test", password="synthetic-password"),
        auth=VwAuthClient(
            session=transport.session(), state="synthetic-state", nonce="synthetic-nonce"
        ),
        session_store=MemorySessionStore(),
    )
    with patch(
        "custom_components.ha_meu_vw.config_flow._build_client",
        return_value=(client, None),
    ):
        result = await _submit_credentials(hass, "driver@example.test", "synthetic-password")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": "invalid_auth"}
    detail = result["description_placeholders"]["error_detail"]
    for fragment in expected_detail:
        assert fragment in detail, detail
    assert "synthetic-password" not in detail


async def test_coordinator_persists_rotated_session_on_failed_poll(hass):
    from homeassistant.helpers.update_coordinator import UpdateFailed

    from custom_components.ha_meu_vw.coordinator import MeuVwCoordinator
    from custom_components.ha_meu_vw.vwlib.auth import Session
    from custom_components.ha_meu_vw.vwlib.client import ApiError

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="coordinator-persist-test",
        data={CONF_MOCK: False, CONF_USERNAME: "driver@example.test", CONF_PASSWORD: "secret"},
    )
    entry.add_to_hass(hass)

    class RotatingThenFailingClient:
        def __init__(self) -> None:
            self._session = Session(
                access_token="old-access",
                refresh_token="old-refresh",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )

        @property
        def session(self):
            return self._session

        def login(self) -> None:
            self._session = Session(
                access_token="new-access",
                refresh_token="new-refresh",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )

        def list_vehicles(self):
            raise ApiError("VW API GET failed (HTTP 500)", status_code=500)

        def close(self) -> None:
            return None

    client = RotatingThenFailingClient()
    with patch("custom_components.ha_meu_vw.coordinator.create_client", return_value=client):
        coordinator = MeuVwCoordinator(hass, entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert entry.data[CONF_SESSION]["refresh_token"] == "new-refresh"


async def test_coordinator_distinguishes_transient_and_reauth_auth_errors(hass):
    from homeassistant.exceptions import ConfigEntryAuthFailed
    from homeassistant.helpers.update_coordinator import UpdateFailed

    from custom_components.ha_meu_vw.coordinator import MeuVwCoordinator
    from custom_components.ha_meu_vw.vwlib.auth import AuthError, AuthNetworkError

    class RaisingClient:
        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        @property
        def session(self):
            return None

        def login(self) -> None:
            raise self.exc

        def close(self) -> None:
            return None

    cases = (
        (AuthNetworkError("VW token request failed: network error", stage="token"), UpdateFailed),
        (AuthError("rate limited", status_code=429, stage="token"), UpdateFailed),
        (
            AuthError("invalid_grant", error_code="invalid_grant", stage="token"),
            ConfigEntryAuthFailed,
        ),
    )
    for index, (exc, expected) in enumerate(cases):
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=f"coordinator-auth-test-{index}",
            data={CONF_MOCK: False, CONF_USERNAME: "driver@example.test", CONF_PASSWORD: "secret"},
        )
        entry.add_to_hass(hass)
        with patch(
            "custom_components.ha_meu_vw.coordinator.create_client",
            return_value=RaisingClient(exc),
        ):
            coordinator = MeuVwCoordinator(hass, entry)
        with pytest.raises(expected):
            await coordinator._async_update_data()
