"""Smoke tests: package imports, wiring, and add-on manifest consistency."""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

from ha_meu_vw_addon import __version__
from ha_meu_vw_addon.config import MqttConfig, build_config
from ha_meu_vw_addon.mqtt_bridge import MqttBridge, PahoMqttTransport
from ha_meu_vw_addon.service import MeuVwService, build_status_board
from ha_meu_vw_addon.supervisor import resolve_mqtt_config
from ha_meu_vw_addon.web import StatusBoard, WebServer
from vwlib.auth import MockAuthClient, SessionStore, VwAuthClient
from vwlib.client import VwVehicleClient, create_client
from vwlib.mock import MockVehicleClient

from .conftest import ADDON_ROOT, FakeMqttTransport

CONFIG_YAML = ADDON_ROOT / "config.yaml"
TRANSLATIONS = ADDON_ROOT / "translations" / "en.yaml"


def _section_keys(text: str, section: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(f"{section}:")
    keys: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line.startswith(" "):
            break
        match = re.match(r"^  ([a-z0-9_]+):", line)
        if match:
            keys.append(match.group(1))
    return keys


def test_version_matches_addon_manifest() -> None:
    text = CONFIG_YAML.read_text(encoding="utf-8")
    match = re.search(r'^version:\s*"([^"]+)"', text, re.MULTILINE)
    assert match is not None
    assert match.group(1) == __version__


def test_config_yaml_manifest_defaults() -> None:
    text = CONFIG_YAML.read_text(encoding="utf-8")
    assert "slug: ha_meu_vw" in text
    assert "name: Meu VW" in text
    assert "panel_title: Meu VW" in text
    assert "ingress: true" in text
    assert "ingress_port: 8099" in text
    assert "boot: auto" in text
    assert "panel_icon: mdi:car-connected" in text
    assert "- mqtt:want" in text
    assert "Nivus" not in text
    assert "vw_nivus" not in text

    options = _section_keys(text, "options")
    schema = _section_keys(text, "schema")
    assert options == schema
    assert set(options) == {
        "username",
        "password",
        "vin",
        "region",
        "poll_interval",
        "mock",
        "enable_commands",
        "spin",
        "mqtt_host",
        "mqtt_port",
        "mqtt_username",
        "mqtt_password",
        "mqtt_client_id",
        "mqtt_ssl",
        "log_level",
        "session_token",
        "client_secret",
    }
    assert 'password: "password?"' in text
    assert 'spin: "password?"' in text
    assert 'session_token: "password?"' in text
    assert 'client_secret: "password?"' in text
    assert "int(30,3600)" in text
    assert 'mqtt_client_id: "ha-meu-vw-addon"' in text


def test_translations_cover_all_options() -> None:
    config_text = CONFIG_YAML.read_text(encoding="utf-8")
    translations = TRANSLATIONS.read_text(encoding="utf-8")
    for key in _section_keys(config_text, "options"):
        assert re.search(rf"^  {key}:$", translations, re.MULTILINE), key
    assert "SPIN" in translations
    assert "Nivus" not in translations


def test_repository_yaml_exists() -> None:
    repository = (ADDON_ROOT.parent / "repository.yaml").read_text(encoding="utf-8")
    assert "name: ha-meu-vw addons" in repository
    assert "url: https://github.com/willianrod/ha-meu-vw" in repository


def test_build_and_docker_files() -> None:
    build = (ADDON_ROOT / "build.yaml").read_text(encoding="utf-8")
    assert "amd64: docker.io/library/python:3.13-slim-bookworm" in build
    assert "aarch64: docker.io/library/python:3.13-slim-bookworm" in build

    dockerfile = (ADDON_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG BUILD_FROM=python:3.13-slim-bookworm" in dockerfile
    assert "FROM ${BUILD_FROM}" in dockerfile
    assert "EXPOSE 8099" in dockerfile
    assert 'CMD ["python", "-m", "ha_meu_vw_addon"]' in dockerfile
    assert "COPY app/ha_meu_vw_addon /app/ha_meu_vw_addon" in dockerfile
    assert "COPY app/vwlib /app/vwlib" in dockerfile
    assert "HA_MEU_VW_" in dockerfile
    assert "VW_NIVUS" not in dockerfile
    assert "/data" in dockerfile

    requirements = (ADDON_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "paho-mqtt" in requirements
    assert "requests" in requirements
    dev_requirements = (ADDON_ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "-r requirements.txt" in dev_requirements
    assert "pytest" in dev_requirements


def test_vendored_vwlib_matches_shared_copy() -> None:
    repo_root = ADDON_ROOT.parent
    shared = repo_root / "custom_components" / "ha_meu_vw" / "vwlib"
    vendored = ADDON_ROOT / "app" / "vwlib"
    shared_files = sorted(
        path.relative_to(shared)
        for path in shared.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )
    vendored_files = sorted(
        path.relative_to(vendored)
        for path in vendored.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    )
    assert shared_files == vendored_files
    for relative in shared_files:
        assert (shared / relative).read_bytes() == (vendored / relative).read_bytes(), relative


def test_all_modules_import_and_wire_together(tmp_path: Path, fixed_clock) -> None:
    for module_name in (
        "ha_meu_vw_addon",
        "ha_meu_vw_addon.config",
        "ha_meu_vw_addon.main",
        "ha_meu_vw_addon.mqtt_bridge",
        "ha_meu_vw_addon.service",
        "ha_meu_vw_addon.supervisor",
        "ha_meu_vw_addon.web",
        "vwlib",
        "vwlib.auth",
        "vwlib.client",
        "vwlib.mock",
        "vwlib.models",
    ):
        assert importlib.import_module(module_name) is not None

    config = build_config(
        {"mock": True, "enable_commands": True, "mqtt_host": "broker.local"},
        runtime={"data_dir": str(tmp_path)},
    ).validate()
    assert isinstance(create_client(config), MockVehicleClient)
    live_config = build_config(
        {"username": "user", "password": "pw"},
        runtime={"data_dir": str(tmp_path)},
    ).validate()
    assert isinstance(create_client(live_config), VwVehicleClient)

    board: StatusBoard = build_status_board(config, config.mqtt)
    client = MockVehicleClient(clock=fixed_clock)
    service = MeuVwService(
        config,
        client,
        board,
        mqtt_settings=config.mqtt,
        transport_factory=lambda settings, vin, enable: FakeMqttTransport(),
    )
    web = WebServer(board, login_tester=service.test_login, host="127.0.0.1", port=0)
    bridge = MqttBridge(config.mqtt, "VWMOCK00000000001")
    assert isinstance(bridge._transport, PahoMqttTransport)
    assert isinstance(PahoMqttTransport(config.mqtt, will_topic="x")._client, object)

    assert MockAuthClient(clock=fixed_clock) is not None
    assert VwAuthClient() is not None
    assert SessionStore(tmp_path / "session.json") is not None
    assert resolve_mqtt_config(config, env={}) == config.mqtt

    web.start()
    try:
        assert service.initialize() is True
        assert service.poll_once() is True
        assert board.snapshot()["vehicle"]["fuel_level_percent"] == 62.0
    finally:
        service.shutdown()
        web.stop()


def test_mqtt_settings_defaults_are_disabled() -> None:
    assert MqttConfig().enabled is False
    assert MqttConfig().client_id == "ha-meu-vw-addon"
    assert MqttConfig().base_topic == "meu_vw"
    assert MqttConfig(host="broker").enabled is True


def test_packaged_fixture_matches_test_fixture(fixtures_dir: Path) -> None:
    from vwlib.mock import load_sample_payload

    test_fixture = json.loads((fixtures_dir / "sample_telemetry.json").read_text(encoding="utf-8"))
    assert load_sample_payload() == test_fixture
