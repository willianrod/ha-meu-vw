"""Tests for configuration loading, validation and redaction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ha_meu_vw_addon.config import (
    AddonConfig,
    ConfigError,
    MqttConfig,
    build_config,
    load_config,
    with_overrides,
)


def test_defaults_and_live_credentials_required() -> None:
    config = build_config({})
    assert config.mock is False
    assert config.region == "BR"
    assert config.poll_interval == 300
    assert config.enable_commands is False
    assert config.log_level == "info"
    assert config.mqtt.enabled is False
    assert config.mqtt.port == 1883
    assert config.mqtt.client_id == "ha-meu-vw-addon"
    assert config.mqtt.base_topic == "meu_vw"
    assert config.spin == ""
    assert config.web_port == 8099
    assert str(config.data_dir) == "/data"

    with pytest.raises(ConfigError, match="username and password are required"):
        config.validate()


def test_mock_mode_does_not_require_credentials() -> None:
    config = build_config({"mock": True}).validate()
    assert config.mock is True


@pytest.mark.parametrize("missing", ["username", "password"])
def test_live_mode_requires_both_credentials(missing: str) -> None:
    options = {"username": "driver@example.test", "password": "secret-value"}
    options[missing] = ""
    with pytest.raises(ConfigError, match="username and password are required"):
        build_config(options).validate()


def test_live_mode_accepts_refresh_token_seed_without_password() -> None:
    config = build_config({"session_token": "refresh-token-value"}).validate()
    assert config.session_token == "refresh-token-value"
    assert config.username == ""
    assert config.password == ""


def test_client_secret_option_and_redaction() -> None:
    config = build_config(
        {"username": "u", "password": "p", "client_secret": "override-secret"}
    ).validate()
    assert config.client_secret == "override-secret"
    assert "override-secret" not in repr(config)
    assert config.redacted_dict()["client_secret"] == "***"
    assert "override-secret" not in json.dumps(config.redacted_dict())

    updated = with_overrides(config, client_secret="another-secret")
    assert updated.client_secret == "another-secret"


def test_option_types_and_values() -> None:
    config = build_config(
        {
            "username": " driver@example.test ",
            "password": "pw",
            "vin": " VW123 ",
            "region": "eu",
            "poll_interval": 60,
            "mock": False,
            "enable_commands": True,
            "spin": "2468",
            "mqtt_host": " core-mosquitto ",
            "mqtt_port": 8883,
            "mqtt_username": "mqtt-user",
            "mqtt_password": "mqtt-pass",
            "mqtt_client_id": "my-client",
            "mqtt_ssl": True,
            "log_level": "debug",
            "session_token": "refresh-token-value",
        }
    ).validate()
    assert config.username == "driver@example.test"
    assert config.vin == "VW123"
    assert config.region == "EU"
    assert config.poll_interval == 60
    assert config.enable_commands is True
    assert config.spin == "2468"
    assert config.log_level == "debug"
    assert config.session_token == "refresh-token-value"
    assert config.client_secret == ""
    assert config.mqtt == MqttConfig(
        host="core-mosquitto",
        port=8883,
        username="mqtt-user",
        password="mqtt-pass",
        client_id="my-client",
        ssl=True,
    )
    assert config.mqtt.enabled is True


def test_secrets_are_not_in_repr_or_redacted_dict() -> None:
    config = build_config(
        {
            "username": "user",
            "password": "super-secret-password",
            "mqtt_password": "broker-secret",
            "session_token": "refresh-secret",
            "spin": "spin-secret",
        }
    )
    rendered = repr(config)
    assert "super-secret-password" not in rendered
    assert "broker-secret" not in rendered
    assert "refresh-secret" not in rendered
    assert "spin-secret" not in rendered

    redacted = config.redacted_dict()
    assert redacted["password"] == "***"
    assert redacted["session_token"] == "***"
    assert redacted["spin"] == "***"
    assert redacted["mqtt"]["password"] == "***"
    dumped = json.dumps(redacted)
    assert "super-secret-password" not in dumped
    assert "broker-secret" not in dumped
    assert "refresh-secret" not in dumped
    assert "spin-secret" not in dumped


@pytest.mark.parametrize(
    "options, message",
    [
        ({"region": "ZZ"}, "region"),
        ({"poll_interval": 29}, "poll_interval"),
        ({"poll_interval": 3601}, "poll_interval"),
        ({"poll_interval": "300"}, "poll_interval"),
        ({"poll_interval": True}, "poll_interval"),
        ({"poll_interval": 300.5}, "poll_interval"),
        ({"log_level": "verbose"}, "log_level"),
        ({"mock": "true"}, "mock"),
        ({"enable_commands": 1}, "enable_commands"),
        ({"mqtt_port": 0}, "mqtt_port"),
        ({"mqtt_port": 70000}, "mqtt_port"),
        ({"mqtt_ssl": "yes"}, "mqtt_ssl"),
        ({"username": 123}, "username"),
        ({"vin": ["VW"]}, "vin"),
        ({"spin": 1234}, "spin"),
    ],
)
def test_invalid_values_raise(options: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        build_config(options)


def test_malformed_options_mapping_raises() -> None:
    with pytest.raises(ConfigError, match="options must be a JSON object"):
        build_config(["not", "an", "object"])  # type: ignore[arg-type]


def test_load_config_from_options_file(tmp_path: Path) -> None:
    options_file = tmp_path / "options.json"
    options_file.write_text(
        json.dumps(
            {
                "username": "user",
                "password": "pw",
                "mock": False,
                "poll_interval": 120,
                "region": "BR",
            }
        ),
        encoding="utf-8",
    )
    config = load_config(options_file, env={}).validate()
    assert config.username == "user"
    assert config.password == "pw"
    assert config.poll_interval == 120


def test_load_config_env_overrides_file(tmp_path: Path) -> None:
    options_file = tmp_path / "options.json"
    options_file.write_text(
        json.dumps(
            {
                "username": "file-user",
                "password": "file-pass",
                "mock": False,
                "poll_interval": 120,
                "mqtt_host": "file-mosquitto",
                "mqtt_port": 1883,
            }
        ),
        encoding="utf-8",
    )
    config = load_config(
        options_file,
        env={
            "HA_MEU_VW_USERNAME": "env-user",
            "HA_MEU_VW_MOCK": "true",
            "HA_MEU_VW_POLL_INTERVAL": "45",
            "HA_MEU_VW_ENABLE_COMMANDS": "1",
            "HA_MEU_VW_SPIN": "env-spin",
            "HA_MEU_VW_MQTT_HOST": "env-mosquitto",
            "HA_MEU_VW_MQTT_PORT": "1884",
            "HA_MEU_VW_MQTT_SSL": "yes",
            "HA_MEU_VW_LOG_LEVEL": "DEBUG",
            "HA_MEU_VW_CLIENT_SECRET": "env-client-secret",
            "HA_MEU_VW_REGION": "eu",
            "HA_MEU_VW_DATA_DIR": "/tmp/vw-data",
            "HA_MEU_VW_WEB_HOST": "127.0.0.1",
            "HA_MEU_VW_WEB_PORT": "9100",
            "HA_MEU_VW_MQTT_DISCOVERY_PREFIX": "ha",
            "HA_MEU_VW_MQTT_BASE_TOPIC": "custom/vw",
            "HA_MEU_VW_OPTIONS_FILE": str(tmp_path / "ignored.json"),
        },
    ).validate()
    assert config.username == "env-user"
    assert config.password == "file-pass"
    assert config.mock is True
    assert config.poll_interval == 45
    assert config.enable_commands is True
    assert config.spin == "env-spin"
    assert config.log_level == "debug"
    assert config.client_secret == "env-client-secret"
    assert config.region == "EU"
    assert str(config.data_dir) == "/tmp/vw-data"
    assert config.web_host == "127.0.0.1"
    assert config.web_port == 9100
    assert config.mqtt.host == "env-mosquitto"
    assert config.mqtt.port == 1884
    assert config.mqtt.ssl is True
    assert config.mqtt.discovery_prefix == "ha"
    assert config.mqtt.base_topic == "custom/vw"


def test_load_config_uses_options_file_env_var(tmp_path: Path) -> None:
    options_file = tmp_path / "custom.json"
    options_file.write_text(json.dumps({"mock": True}), encoding="utf-8")
    config = load_config(env={"HA_MEU_VW_OPTIONS_FILE": str(options_file)})
    assert config.mock is True


@pytest.mark.parametrize(
    "contents, match",
    [
        ("{not json", "not valid JSON"),
        ("[1, 2, 3]", "must contain a JSON object"),
    ],
)
def test_load_config_rejects_bad_options_file(tmp_path: Path, contents: str, match: str) -> None:
    options_file = tmp_path / "options.json"
    options_file.write_text(contents, encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        load_config(options_file, env={})


def test_load_config_missing_explicit_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read options file"):
        load_config(tmp_path / "does-not-exist.json", env={})


@pytest.mark.parametrize(
    "env, match",
    [
        ({"HA_MEU_VW_MOCK": "maybe"}, "HA_MEU_VW_MOCK|mock"),
        ({"HA_MEU_VW_POLL_INTERVAL": "soon"}, "poll_interval"),
        ({"HA_MEU_VW_MQTT_PORT": "abc"}, "mqtt_port"),
        ({"HA_MEU_VW_LOG_LEVEL": "loud"}, "log_level"),
        ({"HA_MEU_VW_MQTT_DISCOVERY_PREFIX": "/"}, "discovery_prefix"),
        ({"HA_MEU_VW_MQTT_BASE_TOPIC": "///"}, "base_topic"),
    ],
)
def test_invalid_env_values_raise(env: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        load_config(env=env)


def test_with_overrides_and_unknown_fields() -> None:
    base = build_config({"username": "u", "password": "p", "poll_interval": 300})
    updated = with_overrides(base, mock=True, vin="VWX", region="us", poll_interval=90, spin="2468")
    assert updated.mock is True
    assert updated.spin == "2468"
    assert updated.vin == "VWX"
    assert updated.region == "US"
    assert updated.poll_interval == 90
    updated.validate()

    data_override = with_overrides(base, data_dir="/tmp/x", web_host="127.0.0.1", web_port=9000)
    assert str(data_override.data_dir) == "/tmp/x"
    assert data_override.web_host == "127.0.0.1"
    assert data_override.web_port == 9000

    mqtt_override = with_overrides(
        base,
        mqtt=MqttConfig(
            host="broker.local",
            port=1884,
            username="mqtt",
            password="pw",
            client_id="client-2",
            ssl=True,
            discovery_prefix="foo",
            base_topic="bar",
        ),
    )
    assert mqtt_override.mqtt.host == "broker.local"
    assert mqtt_override.mqtt.discovery_prefix == "foo"
    assert mqtt_override.mqtt.base_topic == "bar"

    with pytest.raises(ConfigError, match="unknown config override"):
        with_overrides(base, nope=1)
    with pytest.raises(ConfigError, match="MqttConfig"):
        with_overrides(base, mqtt={"host": "x"})
    with pytest.raises(ConfigError, match="poll_interval"):
        with_overrides(base, poll_interval=5)
    with pytest.raises(ConfigError, match="web_port"):
        with_overrides(base, web_port=0)


def test_addon_config_equality_ignores_secret_repr() -> None:
    config = AddonConfig()
    assert config.password == ""
    assert "password" not in repr(config)

    spin_config = AddonConfig(spin="super-secret-spin")
    assert spin_config.spin == "super-secret-spin"
    assert "super-secret-spin" not in repr(spin_config)
