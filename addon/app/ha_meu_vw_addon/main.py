"""CLI entry point: run the add-on service or a one-shot mock/dry-run."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from collections.abc import Sequence
from contextlib import suppress
from typing import Any

from vwlib.client import VehicleClient, VehicleInfo, create_client
from vwlib.mock import MOCK_NICKNAME

from . import __version__
from .config import LOG_LEVELS, AddonConfig, ConfigError, load_config, with_overrides
from .mqtt_bridge import build_discovery_messages, topics_for
from .service import MeuVwService, build_status_board
from .supervisor import SupervisorError, resolve_mqtt_config
from .web import WebServer

LOGGER = logging.getLogger("ha_meu_vw_addon")

_LEVEL_MAP: dict[str, int] = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}


def configure_logging(level_name: str) -> None:
    """Configure root logging for a Home Assistant log level name."""
    level = _LEVEL_MAP.get(level_name.lower(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


def build_parser() -> argparse.ArgumentParser:
    """Create the command line parser."""
    parser = argparse.ArgumentParser(
        prog="ha-meu-vw-addon",
        description=(
            "Meu VW Home Assistant add-on: poll vehicle telemetry and publish it "
            "over MQTT Discovery. Use --mock for the deterministic offline backend."
        ),
    )
    parser.add_argument(
        "--options",
        metavar="PATH",
        help="Path to a Supervisor-style options.json (default: /data/options.json if present)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force mock mode (no VW API calls)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Poll once in mock mode and print vehicle state + MQTT payloads without connecting",
    )
    parser.add_argument("--vin", help="Select a specific VIN (overrides options)")
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        help="Override the configured log level",
    )
    parser.add_argument(
        "--web-port",
        type=int,
        help="Override the ingress UI port (default 8099)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"ha-meu-vw-addon {__version__}",
    )
    return parser


def _load_effective_config(args: argparse.Namespace) -> AddonConfig:
    config = load_config(args.options)
    overrides: dict[str, Any] = {}
    if args.mock:
        overrides["mock"] = True
    if args.vin is not None:
        overrides["vin"] = args.vin
    if args.log_level is not None:
        overrides["log_level"] = args.log_level
    if args.web_port is not None:
        overrides["web_port"] = args.web_port
    if overrides:
        config = with_overrides(config, **overrides)
    return config.validate()


def _select_vehicle(client: VehicleClient, config: AddonConfig) -> VehicleInfo:
    vehicles = client.list_vehicles()
    if not vehicles:
        raise RuntimeError("account returned no vehicles")
    if config.vin:
        wanted = config.vin.lower()
        for vehicle in vehicles:
            if vehicle.vin.lower() == wanted:
                return vehicle
        available = ", ".join(vehicle.vin for vehicle in vehicles)
        raise RuntimeError(
            f"configured VIN {config.vin} not found in account (available: {available})"
        )
    return vehicles[0]


def run_once(config: AddonConfig) -> int:
    """Poll once, print normalized state and MQTT payloads, don't connect."""
    client = create_client(config)
    capabilities = None
    vehicle: VehicleInfo | None = None
    try:
        client.login()
        vehicle = _select_vehicle(client, config)
        vin = vehicle.vin
        try:
            capabilities = client.get_capabilities(vin)
        except Exception:
            capabilities = vehicle.capabilities
        state = client.get_telemetry(vin)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        with suppress(Exception):
            client.close()

    topics = topics_for(
        vin,
        base_topic=config.mqtt.base_topic,
        discovery_prefix=config.mqtt.discovery_prefix,
    )
    nickname = MOCK_NICKNAME if config.mock else (vehicle.nickname or vehicle.model or "live")
    discovery = build_discovery_messages(
        vin,
        enable_commands=config.enable_commands,
        mqtt_config=config.mqtt,
        vehicle=vehicle,
        capabilities=capabilities,
        state=state,
    )

    print(f"Mode: {'mock' if config.mock else 'live'} ({nickname})")
    print(f"VIN: {vin}")
    print("")
    print("Normalized state:")
    print(json.dumps(state.to_dict(), indent=2, sort_keys=True, ensure_ascii=False))
    print("")
    print(f"MQTT state topic: {topics.state}")
    print(f"MQTT state payload: {state.to_json()}")
    location = state.to_location_dict()
    if location is not None:
        print(f"MQTT location topic: {topics.location}")
        print(
            "MQTT location payload: " + json.dumps(location, sort_keys=True, separators=(",", ":"))
        )
    print(f"MQTT availability topic: {topics.availability} (online/offline, LWT offline)")
    print("")
    print(f"MQTT discovery payloads ({len(discovery)}) — not published:")
    for message in discovery:
        payload = json.dumps(
            message.payload,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        print(f"--- {message.topic} ---")
        print(payload)
    print("")
    print("Dry run: no MQTT connection was opened.")
    return 0


def _install_signal_handlers(stop_event: threading.Event) -> dict[int, Any]:
    if threading.current_thread() is not threading.main_thread():
        return {}

    def _handle(signum: int, frame: Any) -> None:
        del frame
        LOGGER.info("Received signal %s — shutting down", signum)
        stop_event.set()

    previous: dict[int, Any] = {}
    for signum in (signal.SIGTERM, signal.SIGINT):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, _handle)
    return previous


def _restore_signal_handlers(previous: dict[int, Any]) -> None:
    if threading.current_thread() is not threading.main_thread():
        return
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def run_service(config: AddonConfig) -> int:
    """Run the long-lived add-on service until SIGTERM/SIGINT."""
    LOGGER.info("Starting ha-meu-vw-addon %s", __version__)
    LOGGER.info(
        "mode=%s vin=%s region=%s poll_interval=%ss commands=%s",
        "mock" if config.mock else "live",
        config.vin or "(auto)",
        config.region,
        config.poll_interval,
        config.enable_commands,
    )

    try:
        mqtt_settings = resolve_mqtt_config(config)
    except SupervisorError as exc:
        LOGGER.warning("Supervisor MQTT discovery failed (%s) — continuing without MQTT", exc)
        mqtt_settings = None
    if mqtt_settings is None:
        LOGGER.warning(
            "MQTT is not configured (mqtt_host blank and no Supervisor MQTT service) "
            "— running the ingress UI only"
        )
    else:
        LOGGER.info(
            "MQTT broker %s:%s (ssl=%s, client_id=%s)",
            mqtt_settings.host,
            mqtt_settings.port,
            mqtt_settings.ssl,
            mqtt_settings.client_id,
        )

    client = create_client(config)
    board = build_status_board(config, mqtt_settings)
    service = MeuVwService(
        config,
        client,
        board,
        mqtt_settings=mqtt_settings,
    )
    web = WebServer(
        board,
        login_tester=service.test_login,
        host=config.web_host,
        port=config.web_port,
    )
    try:
        web.start()
    except OSError as exc:
        LOGGER.error("Cannot start ingress UI on %s:%s: %s", config.web_host, config.web_port, exc)
        service.shutdown()
        return 1

    stop_event = threading.Event()
    previous_handlers = _install_signal_handlers(stop_event)
    exit_code = 0
    try:
        service.run(stop_event)
    except Exception:
        LOGGER.exception("Service loop crashed")
        exit_code = 1
    finally:
        service.shutdown()
        web.stop()
        _restore_signal_handlers(previous_handlers)
        LOGGER.info("Stopped")
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and dispatch to the one-shot or service runner."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = _load_effective_config(args)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    configure_logging(config.log_level)

    if args.once:
        return run_once(config)
    return run_service(config)


if __name__ == "__main__":
    raise SystemExit(main())
