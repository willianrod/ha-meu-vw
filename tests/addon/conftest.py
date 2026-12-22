"""Shared pytest fixtures and an in-memory MQTT transport stub for add-on tests."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests
from requests.adapters import BaseAdapter

ADDON_ROOT = Path(__file__).resolve().parents[2] / "addon"
APP_DIR = ADDON_ROOT / "app"
CUSTOM_COMPONENTS_DIR = Path(__file__).resolve().parents[2] / "custom_components" / "ha_meu_vw"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
for path in (CUSTOM_COMPONENTS_DIR, APP_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from ha_meu_vw_addon import config as config_module  # noqa: E402


@dataclass(frozen=True)
class PublishedMessage:
    topic: str
    payload: str
    retain: bool
    qos: int
    wait: bool


class FakeMqttTransport:
    """In-memory MqttTransport used by unit and end-to-end tests."""

    def __init__(self, *, auto_connect: bool = True) -> None:
        self.published: list[PublishedMessage] = []
        self.callbacks: dict[str, Callable[[str, bytes], None]] = {}
        self.subscriptions: dict[str, int] = {}
        self.connect_callback: Callable[[], None] | None = None
        self.auto_connect = auto_connect
        self.loop_started = False
        self.loop_stopped = False
        self.disconnected = False

    def connect(self, on_connect: Callable[[], None]) -> None:
        self.connect_callback = on_connect
        if self.auto_connect:
            on_connect()

    def publish(
        self,
        topic: str,
        payload: str,
        retain: bool = False,
        qos: int = 0,
        wait: bool = False,
    ) -> None:
        self.published.append(
            PublishedMessage(topic=topic, payload=payload, retain=retain, qos=qos, wait=wait)
        )

    def subscribe(self, topic: str, callback: Callable[[str, bytes], None], qos: int = 0) -> None:
        self.callbacks[topic] = callback
        self.subscriptions[topic] = qos

    def loop_start(self) -> None:
        self.loop_started = True

    def loop_stop(self) -> None:
        self.loop_stopped = True

    def disconnect(self) -> None:
        self.disconnected = True

    def simulate_message(self, topic: str, payload: str | bytes) -> None:
        """Deliver a message to the subscriber registered for *topic*."""
        callback = self.callbacks[topic]
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        callback(topic, data)

    def messages_for(self, topic: str) -> list[PublishedMessage]:
        return [message for message in self.published if message.topic == topic]

    def payloads_for(self, topic: str) -> list[str]:
        return [message.payload for message in self.messages_for(topic)]

    def json_payloads_for(self, topic: str) -> list[Any]:
        return [json.loads(payload) for payload in self.payloads_for(topic)]

    @property
    def topics(self) -> list[str]:
        return [message.topic for message in self.published]


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent host env vars or a real /data/options.json from leaking into tests."""
    for name in list(os.environ):
        if (
            name.startswith("HA_MEU_VW_")
            or name.startswith("HA_MEU_VW_")
            or name == "SUPERVISOR_TOKEN"
        ):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config_module, "DEFAULT_OPTIONS_PATH", tmp_path / "no-default-options.json")


@dataclass
class FakeRoute:
    method: str
    url: str | Callable[[str], bool]
    status: int = 200
    json_data: Any = None
    body: str = ""
    headers: dict[str, str] | None = None
    remaining: int = 1

    def matches(self, method: str, url: str) -> bool:
        if self.remaining <= 0 or method.upper() != self.method.upper():
            return False
        if callable(self.url):
            return bool(self.url(url))
        return url == self.url


def _make_response(
    request: requests.PreparedRequest,
    route: FakeRoute,
) -> requests.Response:
    response = requests.Response()
    response.status_code = route.status
    response.request = request
    response.url = request.url or ""
    if route.json_data is not None:
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(route.json_data).encode("utf-8")
    else:
        response._content = route.body.encode("utf-8")
        response.headers.setdefault("Content-Type", "text/html; charset=utf-8")
    response.encoding = "utf-8"
    if route.headers:
        for key, value in route.headers.items():
            response.headers[key] = value
    return response


class _FakeAdapter(BaseAdapter):
    def __init__(self, transport: FakeHttpTransport) -> None:
        super().__init__()
        self._transport = transport

    def send(  # type: ignore[override]
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: Any = True,
        cert: Any = None,
        proxies: Any = None,
    ) -> requests.Response:
        del stream, timeout, verify, cert, proxies
        return self._transport.handle(request)

    def close(self) -> None:
        return None


class FakeHttpTransport:
    """In-memory HTTP transport mounted on a ``requests.Session``.

    No socket is opened; unmatched requests fail the test loudly. Routes are
    consumed in insertion order (one use each unless ``repeat`` is given).
    """

    def __init__(self) -> None:
        self.routes: list[FakeRoute] = []
        self.requests: list[requests.PreparedRequest] = []

    def add(
        self,
        method: str,
        url: str | Callable[[str], bool],
        *,
        status: int = 200,
        json_data: Any = None,
        body: str = "",
        headers: dict[str, str] | None = None,
        repeat: int = 1,
    ) -> FakeHttpTransport:
        self.routes.append(
            FakeRoute(
                method=method,
                url=url,
                status=status,
                json_data=json_data,
                body=body,
                headers=headers,
                remaining=repeat,
            )
        )
        return self

    def handle(self, request: requests.PreparedRequest) -> requests.Response:
        self.requests.append(request)
        method = (request.method or "GET").upper()
        url = request.url or ""
        for route in self.routes:
            if route.matches(method, url):
                route.remaining -= 1
                return _make_response(request, route)
        raise AssertionError(f"unexpected HTTP request in test: {method} {url}")

    def session(self) -> requests.Session:
        session = requests.Session()
        adapter = _FakeAdapter(self)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def calls(
        self, method: str | None = None, url_contains: str | None = None
    ) -> list[requests.PreparedRequest]:
        result = []
        for request in self.requests:
            if method is not None and (request.method or "").upper() != method.upper():
                continue
            if url_contains is not None and url_contains not in (request.url or ""):
                continue
            result.append(request)
        return result


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture
def sample_payload() -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / "sample_telemetry.json").read_text(encoding="utf-8"))


@pytest.fixture
def fixed_clock() -> Callable[[], datetime]:
    moment = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    return lambda: moment


@pytest.fixture(autouse=True)
def _allow_local_addon_sockets(request):
    """pytest-homeassistant-custom-component blocks sockets globally; the
    add-on's HTTP server tests need localhost sockets."""
    with contextlib.suppress(Exception):  # pytest_socket absent in lightweight envs
        request.getfixturevalue("socket_enabled")
    yield
