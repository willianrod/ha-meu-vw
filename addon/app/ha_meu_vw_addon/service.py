"""Polling loop and orchestration between the vehicle client, MQTT and the UI."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from vwlib.capabilities import VehicleCapabilities
from vwlib.client import VehicleClient, VehicleCommand, VehicleInfo

from .config import AddonConfig, MqttConfig
from .mqtt_bridge import CommandHandler, MqttBridge, MqttTransport
from .web import StatusBoard

LOGGER = logging.getLogger(__name__)

MAX_BACKOFF_SECONDS = 3600

TransportFactory = Callable[[MqttConfig, str, bool], MqttTransport]


def compute_backoff(failures: int, base_interval: int) -> int:
    """Exponential backoff capped at one hour (and at least the base interval)."""
    if failures <= 0:
        return base_interval
    exponent = min(failures - 1, 16)
    return min(base_interval * (2**exponent), MAX_BACKOFF_SECONDS)


def build_status_board(config: AddonConfig, mqtt_settings: MqttConfig | None) -> StatusBoard:
    """Create the initial status board for a config."""
    board = StatusBoard(
        mode="mock" if config.mock else "live",
        poll_interval=config.poll_interval,
        mqtt_enabled=mqtt_settings is not None and mqtt_settings.enabled,
    )
    board.update(
        vin=config.vin or None,
        commands_enabled=config.enable_commands,
    )
    return board


class MeuVwService:
    """Owns login, vehicle selection, polling, MQTT publishing and shutdown."""

    def __init__(
        self,
        config: AddonConfig,
        client: VehicleClient,
        board: StatusBoard,
        *,
        mqtt_settings: MqttConfig | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.board = board
        self.mqtt_settings = mqtt_settings
        self._transport_factory = transport_factory
        self._client_lock = threading.Lock()
        self._bridge_lock = threading.Lock()
        self.bridge: MqttBridge | None = None
        self.vin: str | None = None
        self.vehicle: VehicleInfo | None = None
        self._capabilities: VehicleCapabilities | None = None
        self._logged_in = False
        self._consecutive_failures = 0

    @property
    def consecutive_failures(self) -> int:
        """Number of consecutive failed poll/initialize attempts."""
        return self._consecutive_failures

    def initialize(self) -> bool:
        """Log in (if needed), list vehicles, pick a VIN and start MQTT."""
        with self._client_lock:
            if not self._logged_in:
                try:
                    self.client.login()
                except Exception as exc:
                    message = f"login failed: {exc}"
                    LOGGER.error(message)
                    self.board.record_login_result(False, str(exc))
                    self.board.record_error(message)
                    return False
                self._logged_in = True
                self.board.record_login_result(True, "authenticated")

            try:
                vehicles = self.client.list_vehicles()
            except Exception as exc:
                message = f"vehicle list failed: {exc}"
                LOGGER.error(message)
                self.board.record_error(message)
                return False

            if not vehicles:
                message = "account returned no vehicles"
                LOGGER.error(message)
                self.board.record_error(message)
                return False

            selected, error = self._select_vehicle(vehicles)
            if selected is None:
                assert error is not None
                LOGGER.error(error)
                self.board.record_error(error)
                return False

        self.vehicle = selected
        self.vin = selected.vin
        try:
            self._capabilities = self.client.get_capabilities(selected.vin)
        except Exception as exc:  # capability discovery must not block polling
            LOGGER.warning("Capability discovery failed for %s: %s", selected.vin, exc)
            self._capabilities = selected.capabilities or None
        LOGGER.info(
            "Selected vehicle %s (%s) — mode=%s",
            selected.vin,
            selected.nickname or selected.model or selected.version_name,
            "mock" if self.config.mock else "live",
        )
        self.board.update(
            vin=selected.vin,
            mode="mock" if self.config.mock else "live",
            commands_enabled=self.config.enable_commands,
            mqtt_enabled=self.mqtt_settings is not None and self.mqtt_settings.enabled,
        )
        if self.mqtt_settings is not None and self.mqtt_settings.enabled:
            self._ensure_bridge()
        return True

    def _select_vehicle(self, vehicles: list[VehicleInfo]) -> tuple[VehicleInfo | None, str | None]:
        if self.config.vin:
            wanted = self.config.vin.lower()
            for vehicle in vehicles:
                if vehicle.vin.lower() == wanted:
                    return vehicle, None
            available = ", ".join(vehicle.vin for vehicle in vehicles)
            return (
                None,
                f"configured VIN {self.config.vin} not found in account (available: {available})",
            )
        return vehicles[0], None

    def _ensure_bridge(self) -> None:
        """Create and start the MQTT bridge once a VIN is known."""
        if self.mqtt_settings is None or self.vin is None:
            return
        with self._bridge_lock:
            if self.bridge is not None:
                return
            transport: MqttTransport | None = None
            if self._transport_factory is not None:
                transport = self._transport_factory(
                    self.mqtt_settings, self.vin, self.config.enable_commands
                )
            handler: CommandHandler | None = (
                self._handle_command if self.config.enable_commands else None
            )
            bridge = MqttBridge(
                self.mqtt_settings,
                self.vin,
                enable_commands=self.config.enable_commands,
                transport=transport,
                command_handler=handler,
                connection_callback=lambda connected: self.board.update(mqtt_connected=connected),
                vehicle=self.vehicle,
                capabilities=self._capabilities,
            )
            try:
                bridge.start()
            except Exception as exc:
                LOGGER.warning("MQTT connection failed: %s", exc)
                self.board.record_error(f"MQTT connection failed: {exc}")
                return
            self.bridge = bridge

    def poll_once(self) -> bool:
        """Fetch telemetry once and publish it. Returns True on success."""
        if (not self._logged_in or self.vin is None) and not self.initialize():
            return False
        assert self.vin is not None

        try:
            with self._client_lock:
                state = self.client.get_telemetry(self.vin)
        except Exception as exc:
            message = f"telemetry poll failed: {exc}"
            LOGGER.warning(message)
            self.board.record_error(message)
            return False

        self.board.record_poll(state)
        self.board.update(mqtt_connected=bool(self.bridge and self.bridge.connected))

        if self.mqtt_settings is not None and self.mqtt_settings.enabled and self.bridge is None:
            self._ensure_bridge()

        bridge = self.bridge
        if bridge is not None:
            try:
                bridge.publish_state(state)
            except Exception as exc:
                message = f"MQTT publish failed: {exc}"
                LOGGER.warning(message)
                self.board.record_error(message)
                return False
        return True

    def _handle_command(self, vin: str, command: VehicleCommand) -> None:
        """Handle a remote command message from MQTT (runs on the broker thread)."""
        LOGGER.info("Remote command %s requested for %s", command.value, vin)
        try:
            with self._client_lock:
                if (
                    command in (VehicleCommand.ENGINE_START, VehicleCommand.ENGINE_STOP)
                    and self.config.spin
                ):
                    result = self.client.send_command(vin, command, spin=self.config.spin)
                else:
                    result = self.client.send_command(vin, command)
        except Exception as exc:
            message = f"remote command {command.value} failed: {exc}"
            LOGGER.exception(message)
            self.board.record_error(message)
            return
        if result.success:
            LOGGER.info(
                "Remote command %s for %s succeeded: %s",
                command.value,
                vin,
                result.message,
            )
        else:
            message = f"remote command {command.value} rejected: {result.message}"
            LOGGER.warning(message)
            self.board.record_error(message)
        # Refresh state so HA reflects the new state promptly.
        self.poll_once()

    def test_login(self) -> tuple[bool, str]:
        """Attempt a login for the ingress UI's \"Test login\" button."""
        with self._client_lock:
            try:
                self.client.login()
            except Exception as exc:
                LOGGER.warning("Login test failed: %s", exc)
                return False, str(exc)
            self._logged_in = True
        return True, "authenticated"

    def run(self, stop_event: threading.Event) -> None:
        """Run until *stop_event* is set, polling with exponential backoff."""
        initialized = self.initialize()
        ok = self.poll_once() if initialized else False
        self._consecutive_failures = 0 if ok else 1

        while not stop_event.is_set():
            delay = compute_backoff(self._consecutive_failures, self.config.poll_interval)
            if self._consecutive_failures:
                LOGGER.info("Next retry in %s seconds", delay)
            if stop_event.wait(delay):
                break
            ok = self.poll_once()
            if ok:
                self._consecutive_failures = 0
            else:
                self._consecutive_failures += 1

    def shutdown(self) -> None:
        """Publish offline availability and close transports cleanly."""
        with self._bridge_lock:
            bridge = self.bridge
            self.bridge = None
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:
                LOGGER.exception("Error while stopping MQTT bridge")
        self.board.update(mqtt_connected=False)
        try:
            self.client.close()
        except Exception:
            LOGGER.exception("Error while closing vehicle client")
