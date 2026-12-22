"""Small ingress web UI and status API for the Meu VW add-on.

Uses only the standard library (``http.server``) to keep the add-on image lean.
Home Assistant Ingress handles authentication in front of this server; the
standalone Docker setup exposes it on port 8099 directly.
"""

from __future__ import annotations

import copy
import html
import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from vwlib.models import VehicleState

from . import __version__

LOGGER = logging.getLogger(__name__)

LoginTester = Callable[[], tuple[bool, str]]


class StatusBoard:
    """Thread-safe snapshot of what the add-on is doing right now."""

    def __init__(self, *, mode: str, poll_interval: int, mqtt_enabled: bool) -> None:
        self._lock = threading.Lock()
        self._status: dict[str, Any] = {
            "version": __version__,
            "mode": mode,
            "vin": None,
            "poll_interval": poll_interval,
            "mqtt_enabled": mqtt_enabled,
            "mqtt_connected": False,
            "commands_enabled": False,
            "last_poll_at": None,
            "last_error": None,
            "poll_count": 0,
            "login_ok": None,
            "login_message": "",
            "login_checked_at": None,
            "vehicle": None,
        }

    def update(self, **fields: Any) -> None:
        """Update arbitrary status fields atomically."""
        with self._lock:
            self._status.update(fields)

    def record_login_result(self, ok: bool, message: str) -> None:
        """Record the result of a login (or login test) attempt."""
        with self._lock:
            self._status["login_ok"] = bool(ok)
            self._status["login_message"] = message
            self._status["login_checked_at"] = _iso_now()

    def record_poll(self, state: VehicleState) -> None:
        """Record a successful telemetry poll."""
        with self._lock:
            self._status["vehicle"] = state.to_dict()
            self._status["last_poll_at"] = _iso_now()
            self._status["last_error"] = None
            self._status["poll_count"] = int(self._status["poll_count"]) + 1

    def record_error(self, message: str) -> None:
        """Record the most recent failure without clearing the last state."""
        with self._lock:
            self._status["last_error"] = message

    def snapshot(self) -> dict[str, Any]:
        """Return a deep copy of the current status."""
        with self._lock:
            return copy.deepcopy(self._status)


def _iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


_MISSING = "—"


def _display(value: Any) -> str:
    if value is None:
        return _MISSING
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _format_number(value: Any, unit: str = "") -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return _MISSING if value is None else str(value)
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return f"{text} {unit}".strip()


def _openings_label(value: Any) -> str:
    """Render a door/window map as the names that are currently open."""
    if not isinstance(value, dict):
        return _MISSING if value is None else str(value)
    opened = [str(name) for name, is_open in value.items() if is_open is True]
    return ", ".join(opened) if opened else "none"


def _warnings_label(value: Any) -> str:
    if value is None:
        return "none"
    if isinstance(value, list):
        items = [str(item).strip() for item in value if str(item).strip()]
        return "; ".join(items) if items else "none"
    return str(value)


def _location_label(vehicle: dict[str, Any]) -> str:
    latitude = vehicle.get("latitude")
    longitude = vehicle.get("longitude")
    if latitude is None or longitude is None:
        return _MISSING
    return f"{latitude}, {longitude}"


def _vehicle_rows(vehicle: dict[str, Any]) -> list[tuple[str, Any]]:
    """Build the dashboard rows for whatever telemetry the vehicle reports."""
    rows: list[tuple[str, Any]] = [
        ("Captured at", vehicle.get("captured_at")),
        ("Status at", vehicle.get("status_at") or _MISSING),
        ("Online", _display(vehicle.get("online"))),
        ("Odometer", _format_number(vehicle.get("odometer_km"), "km")),
    ]
    if (
        vehicle.get("fuel_level_percent") is not None
        or vehicle.get("fuel_consumption_kmpl") is not None
    ):
        rows.extend(
            [
                ("Fuel level", _format_number(vehicle.get("fuel_level_percent"), "%")),
                (
                    "Fuel consumption",
                    _format_number(vehicle.get("fuel_consumption_kmpl"), "km/L"),
                ),
            ]
        )
    rows.append(("Battery voltage", _format_number(vehicle.get("battery_voltage"), "V")))
    if vehicle.get("battery_level_percent") is not None:
        rows.append(("Battery level", _format_number(vehicle.get("battery_level_percent"), "%")))
    if vehicle.get("range_km") is not None:
        rows.append(("Range", _format_number(vehicle.get("range_km"), "km")))
    if vehicle.get("electric_range_km") is not None:
        rows.append(("Electric range", _format_number(vehicle.get("electric_range_km"), "km")))
    if vehicle.get("charging") is not None:
        rows.append(("Charging", _display(vehicle.get("charging"))))
    if vehicle.get("plugged_in") is not None:
        rows.append(("Plugged in", _display(vehicle.get("plugged_in"))))
    if vehicle.get("charge_power_kw") is not None:
        rows.append(("Charge power", _format_number(vehicle.get("charge_power_kw"), "kW")))
    if vehicle.get("charge_time_remaining_minutes") is not None:
        rows.append(
            (
                "Charge time remaining",
                _format_number(vehicle.get("charge_time_remaining_minutes"), "min"),
            )
        )
    if vehicle.get("engine_running") is not None:
        rows.append(("Engine running", _display(vehicle.get("engine_running"))))
    rows.extend(
        [
            ("Doors locked", _display(vehicle.get("doors_locked"))),
            ("Doors open", _openings_label(vehicle.get("doors_open"))),
            ("Windows open", _openings_label(vehicle.get("windows_open"))),
            ("Location", _location_label(vehicle)),
            ("Location at", vehicle.get("location_at") or _MISSING),
            ("Warnings", _warnings_label(vehicle.get("warnings"))),
        ]
    )
    return rows


def render_dashboard(status: dict[str, Any]) -> str:
    """Render the ingress dashboard HTML for a status snapshot."""
    esc = html.escape
    mode = str(status.get("mode", "unknown"))
    vehicle = status.get("vehicle")
    if not isinstance(vehicle, dict):
        vehicle = {}

    login_ok = status.get("login_ok")
    login_label = {True: "ok", False: "failed", None: "not tested"}.get(login_ok, "unknown")
    error = status.get("last_error")
    mqtt_label = "disabled"
    if status.get("mqtt_enabled"):
        mqtt_label = "connected" if status.get("mqtt_connected") else "disconnected"

    if vehicle:
        rows = "".join(
            f"<tr><th>{esc(str(label))}</th><td>{esc(str(value))}</td></tr>"
            for label, value in _vehicle_rows(vehicle)
        )
        vehicle_html = (
            "<h2>Vehicle state</h2>"
            f"<table>{rows}</table>"
            "<h3>Raw normalized payload</h3>"
            f"<pre>{esc(json.dumps(vehicle, indent=2, sort_keys=True, ensure_ascii=False))}</pre>"
        )
    else:
        vehicle_html = (
            '<h2>Vehicle state</h2><p class="muted">No telemetry has been received yet.</p>'
        )

    error_html = (
        f'<p class="error"><strong>Last error:</strong> {esc(str(error))}</p>' if error else ""
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="15">
<title>Meu VW — add-on status</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 1.5rem; line-height: 1.45; }}
  main {{ max-width: 52rem; margin: 0 auto; }}
  h1 {{ margin-top: 0; font-size: 1.5rem; }}
  h2 {{ margin-top: 1.75rem; font-size: 1.15rem; }}
  h3 {{ font-size: 1rem; margin-bottom: .4rem; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ text-align: left; padding: .35rem .5rem; border-bottom: 1px solid rgba(128,128,128,.3); vertical-align: top; }}
  th {{ width: 14rem; font-weight: 600; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: .75rem; }}
  .card {{ border: 1px solid rgba(128,128,128,.35); border-radius: .5rem; padding: .75rem; }}
  .card .label {{ font-size: .78rem; text-transform: uppercase; letter-spacing: .04em; opacity: .7; }}
  .card .value {{ font-size: 1.05rem; margin-top: .2rem; word-break: break-word; }}
  .muted {{ opacity: .7; }}
  .error {{ color: #c62828; }}
  .banner {{ border: 1px solid #f0ad4e; background: rgba(240,173,78,.15); border-radius: .4rem; padding: .6rem .8rem; }}
  button {{ font: inherit; padding: .45rem .9rem; border-radius: .35rem; border: 1px solid rgba(128,128,128,.5); cursor: pointer; }}
  pre {{ overflow-x: auto; border: 1px solid rgba(128,128,128,.3); border-radius: .4rem; padding: .75rem; }}
</style>
</head>
<body>
<main>
  <h1>Meu VW add-on</h1>
  {'<p class="banner"><strong>Mock mode:</strong> no Volkswagen API calls are made.</p>' if mode == "mock" else ""}
  <div class="cards">
    <div class="card"><div class="label">Mode</div><div class="value">{esc(mode)}</div></div>
    <div class="card"><div class="label">VIN</div><div class="value">{esc(str(status.get("vin") or _MISSING))}</div></div>
    <div class="card"><div class="label">MQTT</div><div class="value">{esc(mqtt_label)}</div></div>
    <div class="card"><div class="label">Last poll</div><div class="value">{esc(str(status.get("last_poll_at") or _MISSING))}</div></div>
    <div class="card"><div class="label">Poll count</div><div class="value">{esc(str(status.get("poll_count", 0)))}</div></div>
    <div class="card"><div class="label">Poll interval</div><div class="value">{esc(str(status.get("poll_interval", _MISSING)))} s</div></div>
    <div class="card"><div class="label">Login</div><div class="value">{esc(login_label)}</div></div>
    <div class="card"><div class="label">Version</div><div class="value">{esc(str(status.get("version", "")))}</div></div>
  </div>
  <p class="muted">Login check: {esc(str(status.get("login_message") or "no attempt recorded"))}
     (last checked: {esc(str(status.get("login_checked_at") or _MISSING))})</p>
  {error_html}
  <p><button id="test-login" type="button">Test login</button></p>
  {vehicle_html}
</main>
<script>
document.getElementById('test-login').addEventListener('click', async (event) => {{
  const button = event.currentTarget;
  button.disabled = true;
  const base = window.location.pathname.endsWith('/')
    ? window.location.pathname
    : window.location.pathname + '/';
  try {{
    const response = await fetch(base + 'api/test-login', {{ method: 'POST' }});
    const result = await response.json();
    alert(result.ok ? 'Login OK: ' + result.message : 'Login failed: ' + result.message);
    window.location.reload();
  }} catch (err) {{
    alert('Login test request failed: ' + err);
  }} finally {{
    button.disabled = false;
  }}
}});
</script>
</body>
</html>
"""


def _make_handler(
    board: StatusBoard, login_tester: LoginTester | None
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"ha-meu-vw/{__version__}"

        def log_message(self, format: str, *args: Any) -> None:
            LOGGER.debug("web: " + format, *args)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send_html(render_dashboard(board.snapshot()))
            elif path == "/api/status":
                self._send_json(board.snapshot())
            elif path == "/api/state":
                self._send_json(board.snapshot().get("vehicle"))
            elif path == "/healthz":
                self._send_json({"status": "ok"})
            else:
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path != "/api/test-login":
                self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
                return
            if login_tester is None:
                self._send_json(
                    {"ok": False, "message": "login tester is not configured"},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
                return
            try:
                ok, message = login_tester()
            except Exception as exc:
                ok, message = False, f"login test failed: {exc}"
            board.record_login_result(ok, message)
            self._send_json({"ok": ok, "message": message})

        def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, text: str, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return Handler


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class WebServer:
    """Lifecycle wrapper around :class:`ThreadingHTTPServer`."""

    def __init__(
        self,
        board: StatusBoard,
        *,
        login_tester: LoginTester | None = None,
        host: str = "0.0.0.0",
        port: int = 8099,
    ) -> None:
        self.board = board
        self.login_tester = login_tester
        self.host = host
        self.port = port
        self._server: _HttpServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        """Actual port bound (useful when ``port=0`` in tests)."""
        if self._server is None:
            return self.port
        return int(self._server.server_address[1])

    def start(self) -> None:
        """Start serving in a daemon thread. Idempotent."""
        if self._server is not None:
            return
        handler = _make_handler(self.board, self.login_tester)
        server = _HttpServer((self.host, self.port), handler)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="ha-meu-vw-web",
            daemon=True,
        )
        self._server = server
        self._thread = thread
        thread.start()
        LOGGER.info("Ingress UI listening on http://%s:%s", self.host, self.bound_port)

    def stop(self) -> None:
        """Stop the server and wait briefly for its thread."""
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
