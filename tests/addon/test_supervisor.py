"""Tests for Supervisor MQTT service discovery."""

from __future__ import annotations

import pytest
from ha_meu_vw_addon.config import MqttConfig, build_config
from ha_meu_vw_addon.supervisor import (
    SupervisorError,
    fetch_mqtt_service,
    resolve_mqtt_config,
)


def _supervisor_response(**data) -> dict:
    payload = {
        "result": "ok",
        "data": {
            "host": "core-mosquitto",
            "port": 1883,
            "ssl": False,
            "protocol": "3.1.1",
            "username": "addons",
            "password": "broker-password",
        },
    }
    payload["data"].update(data)
    return payload


def test_fetch_mqtt_service_without_token_returns_none() -> None:
    called: list[tuple] = []

    def getter(url: str, token: str, timeout: float):
        called.append((url, token, timeout))
        return {}

    assert fetch_mqtt_service(None, http_get=getter) is None
    assert fetch_mqtt_service("", http_get=getter) is None
    assert called == []


def test_fetch_mqtt_service_parses_response() -> None:
    seen: list[tuple[str, str, float]] = []

    def getter(url: str, token: str, timeout: float):
        seen.append((url, token, timeout))
        return _supervisor_response(port=1884, ssl=True)

    info = fetch_mqtt_service("token-123", http_get=getter)
    assert seen == [("http://supervisor/services/mqtt", "token-123", 5.0)]
    assert info is not None
    assert info.host == "core-mosquitto"
    assert info.port == 1884
    assert info.username == "addons"
    assert info.password == "broker-password"
    assert info.ssl is True


def test_fetch_mqtt_service_defaults_port_and_empty_credentials() -> None:
    def getter(url: str, token: str, timeout: float):
        return {"result": "ok", "data": {"host": "mosquitto"}}

    info = fetch_mqtt_service("token", http_get=getter)
    assert info is not None
    assert info.port == 1883
    assert info.username == ""
    assert info.password == ""
    assert info.ssl is False


@pytest.mark.parametrize(
    "payload, match",
    [
        ("not a dict", "not an object"),
        ({"result": "error", "message": "mudi not enabled"}, "mudi not enabled"),
        ({"result": "ok"}, "no data object"),
        ({"result": "ok", "data": {"port": 1883}}, "missing host"),
        ({"result": "ok", "data": {"host": 123}}, "missing host"),
        ({"result": "ok", "data": {"host": "x", "port": True}}, "invalid port"),
        ({"result": "ok", "data": {"host": "x", "port": 0}}, "out of range"),
        ({"result": "ok", "data": {"host": "x", "port": 70000}}, "out of range"),
        ({"result": "ok", "data": {"host": "x", "username": 5}}, "credentials"),
        ({"result": "ok", "data": {"host": "x", "ssl": "yes"}}, "ssl flag"),
    ],
)
def test_fetch_mqtt_service_rejects_bad_responses(payload, match: str) -> None:
    with pytest.raises(SupervisorError, match=match):
        fetch_mqtt_service("token", http_get=lambda url, token, timeout: payload)


def test_fetch_mqtt_service_wraps_getter_exceptions() -> None:
    def getter(url: str, token: str, timeout: float):
        raise RuntimeError("socket boom")

    with pytest.raises(SupervisorError, match="socket boom"):
        fetch_mqtt_service("token", http_get=getter)


def test_resolve_prefers_explicit_mqtt_settings() -> None:
    config = build_config({"mqtt_host": "explicit-broker", "mqtt_port": 1884, "mock": True})

    def getter(url: str, token: str, timeout: float):
        raise AssertionError("Supervisor should not be queried when mqtt_host is set")

    resolved = resolve_mqtt_config(config, token="token", http_get=getter, env={})
    assert resolved == config.mqtt
    assert resolved is not None
    assert resolved.host == "explicit-broker"
    assert resolved.port == 1884


def test_resolve_discovers_from_supervisor_preserving_prefixes() -> None:
    config = build_config(
        {"mock": True, "mqtt_client_id": "my-client"},
        runtime={"discovery_prefix": "ha", "base_topic": "fleet/vw"},
    )
    resolved = resolve_mqtt_config(
        config,
        token="token",
        http_get=lambda url, token, timeout: _supervisor_response(ssl=True),
        env={},
    )
    assert resolved is not None
    assert resolved == MqttConfig(
        host="core-mosquitto",
        port=1883,
        username="addons",
        password="broker-password",
        client_id="my-client",
        ssl=True,
        discovery_prefix="ha",
        base_topic="fleet/vw",
    )


def test_resolve_uses_supervisor_token_env() -> None:
    config = build_config({"mock": True})
    seen_tokens: list[str] = []

    def getter(url: str, token: str, timeout: float):
        seen_tokens.append(token)
        return _supervisor_response()

    resolved = resolve_mqtt_config(config, http_get=getter, env={"SUPERVISOR_TOKEN": "env-token"})
    assert resolved is not None
    assert resolved.host == "core-mosquitto"
    assert seen_tokens == ["env-token"]


def test_resolve_returns_none_without_explicit_host_or_token() -> None:
    config = build_config({"mock": True})
    assert resolve_mqtt_config(config, env={}) is None
    assert (
        resolve_mqtt_config(
            config,
            token="",
            env={},
            http_get=lambda url, token, timeout: _supervisor_response(),
        )
        is None
    )


def test_resolve_propagates_supervisor_errors() -> None:
    config = build_config({"mock": True})
    with pytest.raises(SupervisorError, match="mudi not enabled"):
        resolve_mqtt_config(
            config,
            token="token",
            env={},
            http_get=lambda url, token, timeout: {
                "result": "error",
                "message": "mudi not enabled",
            },
        )
