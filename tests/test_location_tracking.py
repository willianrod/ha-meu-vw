"""Tests for adaptive latestLocation polling, grace and backoff handling."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ha_meu_vw.const import (
    CONF_ENABLE_LOCATION_TRACKING,
    CONF_LOCATION_GRACE_PERIOD,
    CONF_LOCATION_POLL_INTERVAL,
    CONF_MOCK,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_USERNAME,
    DOMAIN,
)
from custom_components.ha_meu_vw.coordinator import MeuVwCoordinator
from custom_components.ha_meu_vw.vwlib.capabilities import VehicleCapabilities
from custom_components.ha_meu_vw.vwlib.client import ApiError, VehicleInfo
from custom_components.ha_meu_vw.vwlib.models import LocationReading, VehicleState

VIN = "VWTRACK0000000001"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow loading the repo's custom_components in tests."""
    yield


class TrackingClient:
    """Minimal client whose full and location-only calls are separately counted."""

    def __init__(self, *, clamp_state: str = "ON") -> None:
        self.clamp_state = clamp_state
        self.full_calls = 0
        self.location_calls: list[str] = []
        self.location_error: Exception | None = None
        self.telemetry_error: Exception | None = None
        self.state = VehicleState(
            vin=VIN,
            captured_at=datetime(2026, 12, 22, 14, 0, tzinfo=UTC),
            odometer_km=12345.0,
            fuel_level_percent=60.0,
            latitude=-23.55,
            longitude=-46.63,
            location_at=datetime(2026, 12, 22, 14, 0, tzinfo=UTC),
            heading="NORTH",
            location_source="vehicleStatus",
            clamp_state=clamp_state,
        )
        self.next_reading = LocationReading(
            latitude=-23.54,
            longitude=-46.62,
            location_at=datetime(2026, 12, 22, 14, 0, 30, tzinfo=UTC),
            heading="SOUTH",
            location_source="vehicleStatus",
        )

    @property
    def session(self):
        return None

    def login(self) -> None:
        return None

    def list_vehicles(self) -> list[VehicleInfo]:
        return [
            VehicleInfo(
                vin=VIN,
                model="Nivus",
                version_name="Highline",
                capabilities=VehicleCapabilities(location=True, fuel=True),
            )
        ]

    def get_capabilities(self, vin: str) -> VehicleCapabilities:
        del vin
        return VehicleCapabilities(location=True, fuel=True)

    def get_telemetry(self, vin: str) -> VehicleState:
        del vin
        self.full_calls += 1
        if self.telemetry_error is not None:
            raise self.telemetry_error
        return replace(
            self.state,
            clamp_state=self.clamp_state,
            captured_at=datetime.now(UTC),
        )

    def get_latest_location(self, vin: str) -> LocationReading:
        self.location_calls.append(vin)
        if self.location_error is not None:
            raise self.location_error
        return self.next_reading

    def send_command(self, vin, command, *, spin=None, pairing=None):
        del vin, command, spin, pairing
        raise AssertionError("commands are not used in these tests")

    def close(self) -> None:
        return None


def _entry(*, unique_id: str, options: dict | None = None) -> MockConfigEntry:
    merged_options = {
        CONF_POLL_INTERVAL: 300,
        CONF_ENABLE_LOCATION_TRACKING: True,
        CONF_LOCATION_POLL_INTERVAL: 30,
        CONF_LOCATION_GRACE_PERIOD: 120,
    }
    if options:
        merged_options.update(options)
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        data={
            CONF_MOCK: False,
            CONF_USERNAME: "driver@example.test",
            CONF_PASSWORD: "synthetic-secret",
        },
        options=merged_options,
    )


async def test_adaptive_location_scheduler_fast_poll_grace_and_revert(hass, monkeypatch):
    fake_now = [1000.0]
    monkeypatch.setattr("custom_components.ha_meu_vw.coordinator.monotonic", lambda: fake_now[0])
    client = TrackingClient(clamp_state="ON")
    entry = _entry(unique_id="adaptive-direct")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_meu_vw.coordinator.create_client", return_value=client):
        coordinator = MeuVwCoordinator(hass, entry)

    first = await coordinator._async_update_data()
    coordinator.data = first
    assert client.full_calls == 1
    assert client.location_calls == []
    assert coordinator.update_interval == timedelta(seconds=30)
    assert coordinator._tracking_on_vins == {VIN}
    assert coordinator._next_full_poll_at == 1300.0
    assert coordinator._next_location_poll_at == 1030.0

    # Fast tick: only latestLocation is requested and cached fields survive.
    fake_now[0] = 1030.0
    second = await coordinator._async_update_data()
    coordinator.data = second
    assert client.full_calls == 1
    assert client.location_calls == [VIN]
    snapshot = second[VIN]
    assert snapshot.state.latitude == -23.54
    assert snapshot.state.longitude == -46.62
    assert snapshot.state.location_at == datetime(2026, 12, 22, 14, 0, 30, tzinfo=UTC)
    assert snapshot.state.heading == "SOUTH"
    assert snapshot.state.odometer_km == 12345.0
    assert snapshot.state.clamp_state == "ON"

    # Identical location reading causes no data churn/listener update.
    fake_now[0] = 1060.0
    unchanged = await coordinator._async_update_data()
    coordinator.data = unchanged
    assert client.location_calls == [VIN, VIN]
    assert unchanged[VIN].state is snapshot.state

    # Next normal full poll sees the car off: fast polling continues through
    # the grace window (until 1300 + 120 = 1420) and the full schedule stays.
    fake_now[0] = 1300.0
    client.clamp_state = "OFF"
    off = await coordinator._async_update_data()
    coordinator.data = off
    assert client.full_calls == 2
    assert coordinator._tracking_on_vins == set()
    assert coordinator._tracking_grace_until == {VIN: 1420.0}
    assert coordinator.update_interval == timedelta(seconds=30)
    assert coordinator._next_full_poll_at == 1600.0

    fake_now[0] = 1330.0
    client.next_reading = LocationReading(
        latitude=-23.53,
        longitude=-46.61,
        location_at=datetime(2026, 12, 22, 14, 5, 0, tzinfo=UTC),
        heading="EAST",
        location_source="vehicleStatus",
    )
    grace_poll = await coordinator._async_update_data()
    coordinator.data = grace_poll
    assert client.location_calls[-1] == VIN
    assert len(client.location_calls) == 3
    assert grace_poll[VIN].state.latitude == -23.53
    assert grace_poll[VIN].state.location_at == datetime(2026, 12, 22, 14, 5, 0, tzinfo=UTC)

    # Once grace expires the coordinator stops waking for location-only polls
    # and waits for the next normal full poll.
    fake_now[0] = 1420.0
    expired = await coordinator._async_update_data()
    coordinator.data = expired
    assert len(client.location_calls) == 3
    assert coordinator._tracking_grace_until == {}
    assert coordinator.update_interval == timedelta(seconds=180)

    fake_now[0] = 1600.0
    normal = await coordinator._async_update_data()
    coordinator.data = normal
    assert client.full_calls == 3
    assert coordinator.update_interval == timedelta(seconds=300)
    assert coordinator._next_location_poll_at is None


async def test_location_rate_limit_retry_after_and_exponential_backoff(hass, monkeypatch):
    fake_now = [2000.0]
    monkeypatch.setattr("custom_components.ha_meu_vw.coordinator.monotonic", lambda: fake_now[0])
    client = TrackingClient(clamp_state="ON")
    entry = _entry(unique_id="adaptive-backoff")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_meu_vw.coordinator.create_client", return_value=client):
        coordinator = MeuVwCoordinator(hass, entry)
    coordinator.data = await coordinator._async_update_data()
    assert coordinator.update_interval == timedelta(seconds=30)

    client.location_error = ApiError(
        "VW API GET latestLocation rate limited (HTTP 429)",
        status_code=429,
        retry_after="120",
    )
    fake_now[0] = 2030.0
    cached = await coordinator._async_update_data()
    coordinator.data = cached
    assert len(client.location_calls) == 1
    assert cached[VIN].state.latitude == -23.55
    assert coordinator._api_backoff_until == 2150.0
    assert coordinator.update_interval == timedelta(seconds=120)
    assert coordinator._location_failures == 1

    # During the server Retry-After window no request is made.
    fake_now[0] = 2060.0
    still_cached = await coordinator._async_update_data()
    assert len(client.location_calls) == 1
    assert still_cached[VIN].state.latitude == -23.55
    assert coordinator.update_interval == timedelta(seconds=90)

    # After the backoff expires the next fast tick resumes and metrics reset.
    fake_now[0] = 2150.0
    client.location_error = None
    client.next_reading = LocationReading(
        latitude=-23.52,
        longitude=-46.60,
        location_at=datetime(2026, 12, 22, 14, 10, 30, tzinfo=UTC),
        heading="WEST",
        location_source="vehicleStatus",
    )
    recovered = await coordinator._async_update_data()
    coordinator.data = recovered
    assert len(client.location_calls) == 2
    assert recovered[VIN].state.latitude == -23.52
    assert coordinator._api_backoff_until is None
    assert coordinator._location_failures == 0
    assert coordinator.update_interval == timedelta(seconds=30)

    # Non-429 failures back off exponentially for location-only polls while
    # the normal full poll schedule remains intact.
    client.location_error = ApiError("latestLocation network error", status_code=500)
    fake_now[0] = 2180.0
    await coordinator._async_update_data()
    assert coordinator._location_failures == 1
    assert coordinator._next_location_poll_at == 2240.0
    assert coordinator.update_interval == timedelta(seconds=60)

    fake_now[0] = 2240.0
    await coordinator._async_update_data()
    assert coordinator._location_failures == 2
    assert coordinator._next_location_poll_at == 2360.0
    # Next scheduled wake is the normal full poll at 2300, not a location hit.
    assert coordinator.update_interval == timedelta(seconds=60)


async def test_full_poll_rate_limit_uses_retry_after_and_blocks_initial_success(hass, monkeypatch):
    from homeassistant.helpers.update_coordinator import UpdateFailed

    fake_now = [3000.0]
    monkeypatch.setattr("custom_components.ha_meu_vw.coordinator.monotonic", lambda: fake_now[0])
    client = TrackingClient(clamp_state="ON")
    client.telemetry_error = ApiError(
        "VW API GET vehiclesStatus rate limited (HTTP 429)",
        status_code=429,
        retry_after="90",
    )
    entry = _entry(unique_id="adaptive-full-429")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_meu_vw.coordinator.create_client", return_value=client):
        coordinator = MeuVwCoordinator(hass, entry)

    with pytest.raises(UpdateFailed) as exc_info:
        await coordinator._async_update_data()
    assert exc_info.value.retry_after == 90.0
    assert coordinator._api_backoff_until == 3090.0
    assert coordinator.update_interval == timedelta(seconds=90)

    # Backoff before any successful data must still be a failure, not an empty
    # success that would mark the config entry loaded with no vehicles.
    fake_now[0] = 3030.0
    with pytest.raises(UpdateFailed) as exc_info:
        await coordinator._async_update_data()
    assert exc_info.value.retry_after == 60.0
    assert client.full_calls == 1


async def test_ha_scheduler_fast_location_updates_device_tracker(hass, monkeypatch):
    fake_now = [1000.0]
    monkeypatch.setattr("custom_components.ha_meu_vw.coordinator.monotonic", lambda: fake_now[0])
    client = TrackingClient(clamp_state="ON")
    entry = _entry(unique_id="adaptive-ha")
    entry.add_to_hass(hass)
    with patch("custom_components.ha_meu_vw.coordinator.create_client", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert client.full_calls == 1
    assert client.location_calls == []

    tracker_ids = hass.states.async_entity_ids("device_tracker")
    assert len(tracker_ids) == 1
    tracker_id = tracker_ids[0]
    initial = hass.states.get(tracker_id)
    assert initial.attributes["latitude"] == -23.55
    assert initial.attributes["longitude"] == -46.63
    assert initial.attributes["location_timestamp"] == "2026-12-22T14:00:00+00:00"

    client.next_reading = LocationReading(
        latitude=-23.54,
        longitude=-46.62,
        location_at=datetime(2026, 12, 22, 14, 0, 30, tzinfo=UTC),
        heading="SOUTH",
        location_source="vehicleStatus",
    )
    fake_now[0] = 1030.0
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=40))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert client.full_calls == 1
    assert client.location_calls == [VIN]
    state = hass.states.get(tracker_id)
    assert state.attributes["latitude"] == -23.54
    assert state.attributes["longitude"] == -46.62
    assert state.attributes["location_timestamp"] == "2026-12-22T14:00:30+00:00"
    assert state.attributes["heading"] == "SOUTH"
    assert state.attributes["location_source"] == "vehicleStatus"

    # Manual refresh still forces a full telemetry poll while tracking is on.
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await hass.async_block_till_done()
    assert client.full_calls == 2

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
