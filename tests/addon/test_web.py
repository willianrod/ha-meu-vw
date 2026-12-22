"""Tests for the status board and ingress HTTP server."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from ha_meu_vw_addon.web import StatusBoard, WebServer, render_dashboard
from vwlib.mock import MockVehicleClient
from vwlib.models import VehicleState

VIN = "VWMOCK00000000001"


def _http_request(port: int, path: str, method: str = "GET") -> tuple[int, dict[str, str], bytes]:
    url = f"http://127.0.0.1:{port}{path}"
    data = b"" if method == "POST" else None
    request = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def test_status_board_lifecycle(fixed_clock) -> None:
    board = StatusBoard(mode="mock", poll_interval=300, mqtt_enabled=True)
    initial = board.snapshot()
    assert initial["version"] == "0.3.4"
    assert initial["mode"] == "mock"
    assert initial["poll_interval"] == 300
    assert initial["mqtt_enabled"] is True
    assert initial["mqtt_connected"] is False
    assert initial["poll_count"] == 0
    assert initial["vehicle"] is None
    assert initial["last_error"] is None

    board.record_login_result(True, "authenticated")
    assert board.snapshot()["login_ok"] is True
    assert board.snapshot()["login_message"] == "authenticated"
    assert board.snapshot()["login_checked_at"] is not None

    client = MockVehicleClient(clock=fixed_clock)
    client.login()
    state = client.get_telemetry(VIN)
    board.record_poll(state)
    snapshot = board.snapshot()
    assert snapshot["poll_count"] == 1
    assert snapshot["last_poll_at"] is not None
    assert snapshot["vehicle"]["fuel_level_percent"] == 62.0
    assert snapshot["vehicle"]["vin"] == VIN
    assert snapshot["last_error"] is None

    board.record_error("telemetry poll failed: timeout")
    assert board.snapshot()["last_error"] == "telemetry poll failed: timeout"
    assert board.snapshot()["vehicle"]["fuel_level_percent"] == 62.0

    board.record_poll(state)
    assert board.snapshot()["poll_count"] == 2
    assert board.snapshot()["last_error"] is None

    board.update(vin=VIN, mqtt_connected=True)
    assert board.snapshot()["vin"] == VIN
    assert board.snapshot()["mqtt_connected"] is True

    # snapshot is a copy
    copy_status = board.snapshot()
    copy_status["vehicle"]["fuel_level_percent"] = -1
    assert board.snapshot()["vehicle"]["fuel_level_percent"] == 62.0


def test_render_dashboard_escapes_and_shows_state(fixed_clock) -> None:
    board = StatusBoard(mode="mock", poll_interval=60, mqtt_enabled=True)
    board.update(vin=VIN, mqtt_connected=True)
    client = MockVehicleClient(clock=fixed_clock)
    client.login()
    board.record_poll(client.get_telemetry(VIN))
    board.update(last_error="<script>alert(1)</script>")
    html = render_dashboard(board.snapshot())
    assert "Meu VW add-on" in html
    assert "Mock mode" in html
    assert VIN in html
    assert "12345.6 km" in html
    assert "62 %" in html
    assert "13.2 km/L" in html
    assert "12.6 V" in html
    assert "Service due soon" in html
    assert "-23.5505, -46.6333" in html
    assert "connected" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>alert(1)" not in html
    assert "Test login" in html
    assert "State of charge" not in html
    assert "Charging state" not in html
    assert "Charging" not in html  # hidden for ICE/flex state
    assert "Engine running" not in html


def test_render_dashboard_without_state_or_error() -> None:
    board = StatusBoard(mode="live", poll_interval=300, mqtt_enabled=False)
    html = render_dashboard(board.snapshot())
    assert "No telemetry has been received yet." in html
    assert "disabled" in html
    assert "not tested" in html
    assert "Mock mode" not in html


def test_web_server_routes_and_login_test(fixed_clock) -> None:
    board = StatusBoard(mode="mock", poll_interval=300, mqtt_enabled=False)
    calls: list[int] = []

    def login_tester() -> tuple[bool, str]:
        calls.append(1)
        return True, "authenticated"

    server = WebServer(board, login_tester=login_tester, host="127.0.0.1", port=0)
    server.start()
    server.start()  # idempotent
    port = server.bound_port
    assert port > 0
    try:
        status, headers, body = _http_request(port, "/healthz")
        assert status == 200
        assert headers["Content-Type"].startswith("application/json")
        assert json.loads(body) == {"status": "ok"}

        status, _, body = _http_request(port, "/api/status")
        assert status == 200
        assert json.loads(body)["mode"] == "mock"

        status, _, body = _http_request(port, "/api/state")
        assert status == 200
        assert json.loads(body) is None

        client = MockVehicleClient(clock=fixed_clock)
        client.login()
        board.record_poll(client.get_telemetry(VIN))
        status, _, body = _http_request(port, "/api/state")
        assert status == 200
        assert json.loads(body)["fuel_level_percent"] == 62.0

        status, headers, body = _http_request(port, "/")
        assert status == 200
        assert headers["Content-Type"].startswith("text/html")
        text = body.decode("utf-8")
        assert "Meu VW add-on" in text
        assert VIN in text

        status, _, body = _http_request(port, "/api/test-login", method="POST")
        assert status == 200
        assert json.loads(body) == {"ok": True, "message": "authenticated"}
        assert calls == [1]
        snapshot = board.snapshot()
        assert snapshot["login_ok"] is True
        assert snapshot["login_checked_at"] is not None

        status, _, body = _http_request(port, "/nope")
        assert status == 404
        assert json.loads(body) == {"error": "not found"}

        status, _, body = _http_request(port, "/api/other", method="POST")
        assert status == 404
    finally:
        server.stop()
    server.stop()  # idempotent


def test_web_server_handles_login_tester_failure_and_missing_tester() -> None:
    board = StatusBoard(mode="live", poll_interval=300, mqtt_enabled=False)

    def broken_tester() -> tuple[bool, str]:
        raise RuntimeError("network down")

    server = WebServer(board, login_tester=broken_tester, host="127.0.0.1", port=0)
    server.start()
    try:
        status, _, body = _http_request(server.bound_port, "/api/test-login", method="POST")
        assert status == 200
        payload = json.loads(body)
        assert payload["ok"] is False
        assert "network down" in payload["message"]
        assert board.snapshot()["login_ok"] is False
        assert "network down" in board.snapshot()["login_message"]
    finally:
        server.stop()

    server_without_tester = WebServer(board, host="127.0.0.1", port=0)
    server_without_tester.start()
    try:
        status, _, body = _http_request(
            server_without_tester.bound_port, "/api/test-login", method="POST"
        )
        assert status == 503
        assert json.loads(body)["ok"] is False
    finally:
        server_without_tester.stop()


def test_render_dashboard_shows_ev_fields_when_present() -> None:
    state = VehicleState.from_dict(
        {
            "vin": VIN,
            "captured_at": "2026-12-21T12:00:00Z",
            "battery_level_percent": 80.0,
            "range_km": 320.0,
            "electric_range_km": 310.0,
            "charging": True,
            "plugged_in": True,
            "charge_power_kw": 7.2,
            "charge_time_remaining_minutes": 45.0,
            "engine_running": False,
        }
    )
    board = StatusBoard(mode="live", poll_interval=300, mqtt_enabled=False)
    board.record_poll(state)
    html = render_dashboard(board.snapshot())
    assert "Battery level" in html
    assert "80 %" in html
    assert "320 km" in html
    assert "310 km" in html
    assert "Charging" in html
    assert "Plugged in" in html
    assert "7.2 kW" in html
    assert "45 min" in html
    assert "Engine running" in html
