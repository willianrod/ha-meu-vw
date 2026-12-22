# Meu VW — optional Home Assistant Supervisor add-on (MQTT bridge)

> **Primary install path:** use the **Meu VW HACS integration** in
> `custom_components/ha_meu_vw/` (user guide: [`docs/SETUP.md`](../docs/SETUP.md)).
> This add-on is an **optional alternative** for setups that prefer polling in
> a Supervisor add-on and consuming the vehicle via MQTT Discovery. It shares
> the same `vwlib` client/auth library (vendored into `addon/app/vwlib/` by
> `scripts/sync_vwlib.sh`). Note: the optional add-on currently polls one
> selected vehicle per add-on instance (use one instance per VIN, or use the
> HACS integration for all vehicles in one account).

The add-on polls normalized telemetry for a Volkswagen using the Brazil **Meu VW**
app (Carro Conectado / Meu VW Connect — model-agnostic across the cars in the
app, with fuel fields for combustion/flex cars and a speculative, tolerant
mapping for EV fields). The Meu VW APK 52.5.0/60.6.4 has an `isElectric` flag
but **does not parse traction battery SOC, charging status/plug, electric
range, or climate data**, and has no charging/climate commands; see
[`../docs/API-RESEARCH.md`](../docs/API-RESEARCH.md). The add-on publishes
state and discovery to MQTT and serves an ingress status/login-test UI.

> Verification status: the shared `vwlib` interactive auth/client flow was
> verified live on 2026-12-22 via the HACS integration (login, token refresh,
> garage discovery, status read). This optional add-on's headless login path,
> Supervisor packaging and MQTT broker integration remain fixture-tested only;
> no live Supervisor install or real broker has been exercised yet. Mock mode
> is fully deterministic and needs no credentials.

## Repository layout

```text
addon/
├── config.yaml             # Supervisor manifest: name Meu VW, slug ha_meu_vw
├── build.yaml              # Base image per arch (python:3.13-slim-bookworm)
├── Dockerfile              # Standalone + Supervisor build
├── translations/en.yaml    # Option labels/descriptions
├── requirements.txt        # paho-mqtt, requests, cryptography
├── requirements-dev.txt    # + pytest
├── pytest.ini
├── Makefile
└── app/
    ├── ha_meu_vw_addon/    # add-on package (config, service, mqtt_bridge, web, main)
    └── vwlib/              # vendored copy of custom_components/ha_meu_vw/vwlib
repository.yaml             # root add-on repository metadata (url: this GitHub repo)
```

`repository.yaml` at the repository root lets Supervisor find the add-on at any
depth (`addon/`). After changing `custom_components/ha_meu_vw/vwlib/`, run:

```bash
./scripts/sync_vwlib.sh
```

The test suite checks that the vendored copy matches the shared `vwlib`.

## Install via custom add-on repository (Supervisor)

1. Home Assistant → **Settings → Add-ons → Add-on Store**.
2. Top-right menu → **Repositories** → add
   `https://github.com/willianrod/ha-meu-vw` → **Add**.
3. Install **Meu VW** from the **ha-meu-vw addons** section.
4. Open the add-on **Configuration** tab; for a first smoke test set `mock: true`
   and leave `mqtt_host` blank (uses Supervisor MQTT service discovery).
5. Start the add-on and open the **Meu VW** panel (or **Open Web UI**).

### Local add-on directory (without the git repository)

Copy this `addon/` directory (including `app/vwlib/`) into Home Assistant's
`/addons/ha_meu_vw/` share, reload the store and install from **Local add-ons**.
The directory name is not important; the slug comes from `config.yaml`.

## Options

Options live in `config.yaml`; every option can also be supplied as a
`HA_MEU_VW_*` environment variable for standalone Docker (env wins over
`/data/options.json`).

| Option | Default | Notes |
|---|---|---|
| `username` | `""` | Meu VW account e-mail. Required in live mode unless `session_token` is set. |
| `password` | `""` | Meu VW account password (`password` schema). Required in live mode unless `session_token` is set. |
| `vin` | `""` | Optional VIN selector. Blank = first vehicle returned by the account. |
| `region` | `BR` | Accepted values in config schema: `BR`, `EU`, `US` or `CN`. Only `BR` is researched/implemented for the Brazilian Meu VW client; other values are config labels only. |
| `poll_interval` | `300` | Seconds between polls, 30–3600; failures back off exponentially up to 3600 s. |
| `mock` | `false` | Deterministic mock backend; no VW API calls, no credentials required. |
| `enable_commands` | `false` | Expose lock/unlock + honk/flash/honk+flash/engine start/stop entities over MQTT. Off by default. |
| `spin` | `""` | Optional VW SPIN/PIN (`password` schema) used for remote engine start/stop. Never logged or shown in the UI. |
| `mqtt_host` | `""` | Broker host. Blank = Supervisor MQTT service discovery (`http://supervisor/services/mqtt`). |
| `mqtt_port` | `1883` | Broker port. |
| `mqtt_username` / `mqtt_password` | `""` | Explicit broker credentials (only when `mqtt_host` is set). |
| `mqtt_client_id` | `ha-meu-vw-addon` | MQTT client ID; keep unique on the broker. |
| `mqtt_ssl` | `false` | TLS for an explicit broker. |
| `log_level` | `info` | `trace`, `debug`, `info`, `notice`, `warning`, `error`, `fatal`. |
| `session_token` | `""` | Optional refresh-token seed when no `/data/session.json` exists; bypasses password login/interactive VW ID steps. |
| `client_secret` | `""` | Optional override for the app-embedded OAuth client secret. |

Runtime-only env vars: `HA_MEU_VW_DATA_DIR` (default `/data`),
`HA_MEU_VW_WEB_HOST` (`0.0.0.0`), `HA_MEU_VW_WEB_PORT` (`8099`),
`HA_MEU_VW_MQTT_DISCOVERY_PREFIX` (`homeassistant`),
`HA_MEU_VW_MQTT_BASE_TOPIC` (`meu_vw`), `HA_MEU_VW_OPTIONS_FILE`.
Option env vars follow the same prefix: `HA_MEU_VW_USERNAME`,
`HA_MEU_VW_PASSWORD`, `HA_MEU_VW_SPIN`, `HA_MEU_VW_MQTT_HOST`, …

Secrets (`password`, `spin`, `mqtt_password`, `session_token`, `client_secret`)
are redacted from logs and the status UI and excluded from dataclass `repr`.

## MQTT topics and discovery

Defaults: base topic `meu_vw`, discovery prefix `homeassistant`, node/unique-id
prefix `meu_vw_<vin-slug>` (VIN lowercased, non-alphanumerics → `_`).

| Purpose | Topic | Retain |
|---|---|---|
| Discovery configs | `<discovery_prefix>/<component>/meu_vw_<slug>/<object_id>/config` | yes |
| Normalized state JSON | `meu_vw/<slug>/state` | yes |
| GPS location JSON | `meu_vw/<slug>/location` | yes (when lat+lon present) |
| Availability (`online`/`offline`) | `meu_vw/<slug>/availability` | yes |
| Lock command (`LOCK`/`UNLOCK`) | `meu_vw/<slug>/lock/set` | no |
| Generic commands (`HONK`, `FLASH`, `HONK_FLASH`, `ENGINE_START`, `ENGINE_STOP`) | `meu_vw/<slug>/command/set` | no |

MQTT 3.1.1; the will (LWT) publishes `offline` retained. On connect the bridge
publishes discovery, `online`, and republishes last state after reconnect.

Discovery entities are capability/state-driven rather than model-specific:

- Common: `sensor` odometer (full normalized JSON as attributes) and 12 V
  `battery_voltage`; `binary_sensor` doors locked/open, windows open, online,
  engine running (unless explicitly unsupported/BEV); GPS `device_tracker`.
- Fuel (non-BEV / when fuel is reported): `fuel_level`, `fuel_consumption`.
- Electric/hybrid (speculative mapping when capabilities or state report EV
  fields; no EV fields are parsed by the researched APK): `battery_level`,
  `range`, `electric_range`, `charge_power`, `charge_time_remaining`; binary
  `charging`, `plugged_in`.
- With `enable_commands`: `lock.central_lock` plus `button` entities for
  `honk`, `flash`, `honk_flash`, `engine_start`, `engine_stop` (filtered out if
  capabilities explicitly mark them unsupported). Buttons publish to
  `meu_vw/<slug>/command/set`; the bridge dispatches to the shared client.

Device metadata uses `VehicleInfo` (nickname/model, manufacturer Volkswagen) and
`origin.name = ha-meu-vw-addon`; no model is hardcoded.

## Ingress UI

Stdlib HTTP server on `0.0.0.0:8099` (`ingress: true`, panel **Meu VW**):
`/` dashboard (auto-refresh, shows fuel and EV fields when present), `/api/status`,
`/api/state`, `POST /api/test-login`, `/healthz`. The UI has no authentication of
its own outside Home Assistant Ingress.

## Standalone Docker

```bash
docker build -t ha-meu-vw-addon:dev addon

# One-shot mock dry run (state + discovery payloads, no broker)
docker run --rm ha-meu-vw-addon:dev python -m ha_meu_vw_addon --mock --once

# Mock mode UI on localhost:8099
docker run --rm -p 127.0.0.1:8099:8099 \
  -e HA_MEU_VW_MOCK=true \
  ha-meu-vw-addon:dev
```

Mount a Supervisor-style options file with
`-v "$PWD/options.json:/data/options.json:ro"`; `/data` stores `session.json`
(mode `0600`).

## Local development / tests

```bash
cd addon
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# From the repository root:
PYTHONPATH=addon/app addon/.venv/bin/python -m pytest tests/addon
# One-shot mock output:
PYTHONPATH=addon/app addon/.venv/bin/python -m ha_meu_vw_addon --mock --once
```

CLI flags: `--options PATH`, `--mock`, `--once`, `--vin VIN`, `--log-level LEVEL`,
`--web-port PORT`, `--version`.

## Limitations

- Fixture-tested only for the add-on packaging/headless path: no live Supervisor install or real broker (shared interactive client flow live-verified via HACS integration)
  verification yet. The config flow/scripted login here handles legacy IDKit
  e-mail/password; interactive VW ID steps (MFA/OTP/terms/CAPTCHA) require
  `session_token` or completing them in the official app first. Carro Conectado
  terms acceptance is available through the integration config flow, not the
  add-on.
- Remote commands use the researched request contracts: lock/unlock, honk/flash
  (`{horn, lights}`), engine stop and a reconstructed engine-start payload
  (SPIN validation + P-256 key/pairing). Server-side SPIN enforcement and
  pairing/engine-start acceptance are **not live-verified** and may still fail;
  see `../docs/API-RESEARCH.md`.
- One vehicle per add-on instance; poll conservatively (default 300 s).
- `amd64` and `aarch64` only.
