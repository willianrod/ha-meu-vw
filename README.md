# ha-meu-vw

[![Tests](https://github.com/willianrod/ha-meu-vw/actions/workflows/tests.yml/badge.svg)](https://github.com/willianrod/ha-meu-vw/actions/workflows/tests.yml)
[![Validate](https://github.com/willianrod/ha-meu-vw/actions/workflows/validate.yml/badge.svg)](https://github.com/willianrod/ha-meu-vw/actions/workflows/validate.yml)
[![hassfest](https://github.com/willianrod/ha-meu-vw/actions/workflows/hassfest.yml/badge.svg)](https://github.com/willianrod/ha-meu-vw/actions/workflows/hassfest.yml)

Home Assistant integration for the Brazilian **Meu VW** app
(`br.com.vw.connected.car`). It polls vehicle data directly from the Meu VW
cloud API, exposes sensors, binary sensors, a central lock, a GPS device
tracker and remote-command buttons/services, and works with the models and
powertrains present in the app rather than being hardcoded to one car.

**New here?** See the step-by-step [Setup guide](docs/SETUP.md) for HACS
installation, first-run onboarding, MFA troubleshooting, the optional
Supervisor add-on and FAQ.

> **Unofficial project.** Not affiliated with, endorsed by or supported by
> Volkswagen. It talks to the same private cloud API as the official Meu VW
> Android app; that API can change or break without notice. Use at your own
> risk. Poll conservatively (300 s or slower), keep the official app usable,
> and do not run concurrent sessions while a remote command is in flight.

## Features

- **HACS integration** in `custom_components/ha_meu_vw/` — self-contained;
  no MQTT broker or add-on required.
- **Model-agnostic**: reads `vehicleModel`, version, model year and the
  capability/config payload for each car; multiple vehicles per account or
  an optional single-VIN filter. Unknown/legacy models use tri-state
  capability fallback instead of crashing or hiding baseline telemetry.
- **Config flow**: e-mail/password login through VW ID's legacy IDKit flow
  (live-verified 2026-12-22 for sign-in, token refresh, vehicle discovery and
  status read), generic HTML form steps (e.g. OTP/e-mail verification/terms),
  browser sign-in/refresh-token fallbacks, reauthentication, and offline
  **mock mode**.
- **Entities**: odometer, 12 V battery, fuel, warnings, openings/lock/online,
  GPS tracker, service plan/offers/dealer/warranty seals, recalls, monthly trip
  statistics, and a link-only Zapay entry when the account enables that module,
  plus tolerant (unverified) EV/charging entity mappings when a vehicle reports
  them. See [`docs/TRIPS-AND-SERVICE.md`](docs/TRIPS-AND-SERVICE.md) and
  [`docs/ZAPAY.md`](docs/ZAPAY.md).
- **Remote commands**: lock/unlock, honk/flash, engine start/stop (subject to
  vehicle privileges and live SPIN/pairing acceptance — see limitations).
- **Adaptive location tracking**: while the car is on (status
  `clampState`/engine-running signal) and for a grace window after it is seen
  off, the coordinator polls only `latestLocation` at a fast configurable
  interval (default 30 s) so a trip visualizer can use the device tracker; full
  status/telemetry stays at the normal slow interval. Includes HTTP 429
  `Retry-After`/exponential backoff and cached-timestamp preservation. See
  [`docs/LOCATION-TRACKING.md`](docs/LOCATION-TRACKING.md).
- **Services**, **options flow**, **diagnostics** (credentials, tokens, SPIN
  and session data redacted), English and Brazilian Portuguese translations.
- **Optional Supervisor add-on** (`addon/`, MQTT Discovery + ingress UI),
  fixture-tested only (no live Supervisor/MQTT broker validation yet). See
  [`addon/README.md`](addon/README.md). HACS is the recommended install path.

## Supported vehicles

The integration reads vehicle identity and capability flags from the API
rather than shipping per-model code. Model families observed/expected in the
Brazilian Meu VW app include:

- **Combustion / flex**: Nivus, Polo, Virtus, T-Cross, Taos, Gol, Voyage, Fox,
  SpaceFox, Saveiro, Amarok, Jetta, Tiguan, Golf (TSI/GTI), Passat, Up!.
- **Electrified**: models such as ID.4/ID.Buzz-family or hybrid trims
  (e.g. Tiguan eHybrid) **where the account/payload reports them**. See the
  honest note below before planning EV features.

### Important BEV/PHEV note

Static analysis of APK **52.5.0** and **60.6.4** found:

- The only powertrain discriminator the app reads is the boolean
  `config.vehicle.isElectric` (plus `sobConfig.isElectricWithoutDsp` and
  model/version display text). There is no fuel/powertrain enum field.
- **Neither APK parses traction battery state-of-charge, charging status or
  plug state, charging power, electric range, or climate/AC data.** The only
  battery field is 12 V starter battery voltage (`bateryvoltage`, upstream
  spelling). `powerStatus.fuelPercentRemaining` and
  `powerStatus.cruiseRange` are fuel-named fields; whether a BEV/PHEV server
  repurposes them is unknown.
- The app has **only four remote command endpoints**: lock/unlock,
  honk/flash, engine start and engine stop. There are no charging, climate or
  preconditioning commands.

The integration therefore maps the evidenced fuel/status/telemetry fields
for all cars, and includes tolerant alias mapping for possible future EV
fields (`batteryLevel`, `soc`, `charging`, `pluggedIn`, `electricRange`,
`chargePower`, etc.) and heuristic powertrain detection (BEV/PHEV/ICE/flex,
tri-state/unknown). That EV mapping is **speculative future-facing code, not
verified against a live BEV/PHEV or proven to exist upstream**. The
`_speculative_ev_extension` blocks in the ID.4 and Tiguan fixtures are
constructed test data, not API evidence. Details and fixture provenance are
in [`docs/API-RESEARCH.md`](docs/API-RESEARCH.md).

Fixtures cover ICE/flex, SUV/TSI, GTI, pickup, BEV, PHEV and a sparse legacy
model (`tests/fixtures/vehicle_models/`). Live verification on 2026-12-22
confirmed interactive e-mail/password login, token refresh, garage discovery
and status/telemetry read against a real Brazilian Meu VW account; no
credentials, tokens, VINs or personal data are stored in this repository.

## Installation (HACS — recommended)

1. In Home Assistant open **HACS → Integrations** (HACS is integrated into
   Home Assistant's Marketplace/settings from HA 2026.11).
2. Open the menu → **Custom repositories**, add
   `https://github.com/willianrod/ha-meu-vw` with category **Integration**.
3. Install **Meu VW** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Meu VW**.
5. Choose **Meu VW account (e-mail and password)** and enter only the e-mail
   and password you use in the official Meu VW app. The flow handles VW ID
   login, token renewal, vehicle discovery, interactive HTML verification/OTP
   or terms pages, and Carro Conectado terms acceptance. The menu also offers
   **Advanced: paste a refresh token**, **Advanced: browser sign-in (paste
   callback URL)** and an offline **Mock demo vehicle**.
6. Optionally open the integration's **Configure** to set the poll interval,
   choose which discovered vehicles to import, enable/disable remote commands,
   or store a SPIN.

See [docs/SETUP.md](docs/SETUP.md) for the full user guide and FAQ.

### Manual installation

Copy `custom_components/ha_meu_vw/` into your Home Assistant
`config/custom_components/ha_meu_vw/`, restart Home Assistant, and add the
integration as above.

### Supervisor add-on (optional MQTT bridge)

The add-on in [`addon/`](addon/README.md) is an alternative path for
Supervisor users who prefer MQTT Discovery and an ingress status UI. It shares
the same client library; its Supervisor/MQTT packaging is fixture-tested only
and does not replace the HACS integration.

## Configuration

The primary onboarding asks only for your Meu VW **e-mail** and **password**;
region is fixed to Brazil (`BR`), all vehicles in the account are discovered,
and token renewal/vehicle discovery/MFA form steps/Carro Conectado terms are
handled automatically. Advanced fallbacks are separate menu entries:

| Entry option / field | Default | Description |
|---|---|---|
| Menu: **Meu VW account (e-mail and password)** | — | Recommended: enters only `username` and `password`; stored in the config entry and redacted in diagnostics. |
| Menu: **Advanced: paste a refresh token** | — | `session_token` fallback when VW ID shows CAPTCHA/JavaScript/device-approval pages; stored in the config entry and redacted. |
| Menu: **Mock demo vehicle** | — | Offline deterministic demo vehicle; no credentials or network calls. |
| `region` (stored in entry) | `BR` | Only Brazil (`BR`) is supported by the researched API. |
| `enable_commands` (stored in entry) | `true` | Ensure remote command entities/services are available; can be toggled in Configure. |

Options flow (**Configure**):

| Option | Default | Description |
|---|---|---|
| `poll_interval` | `300` | Seconds between full status/telemetry polls (allowed range 60–3600; keep ≥ 300 to avoid rate limits). |
| `enable_location_tracking` | `true` | Poll the lightweight `latestLocation` endpoint faster while the car is on or in the post-off grace window; disable to use only normal full polls. |
| `location_poll_interval` | `30` | Seconds between `latestLocation` requests while the car is on (allowed 15–300). Full status polls still use `poll_interval`. |
| `location_grace_period` | `120` | Extra seconds to keep fast location polling after the car is first seen off (allowed 0–900), to capture the final parked position. |
| `vins` | `[]` (all) | Multi-select list of discovered vehicles to import; leave empty to import every vehicle in the account. Legacy single-`vin` filters remain supported. |
| `enable_commands` | `true` | Enable/disable command entities and service calls. |
| `enable_trips` | `true` | Fetch monthly trip statistics from the read-only Carnet `remotetripstats` endpoint (cached hourly; GPS location arrays are stripped). Set to `false` to skip all trip-statistics requests. |
| `spin` | `""` | Optional SPIN/security PIN used for validation/SPIN header and remote engine start/stop. Stored in the config entry; redacted in diagnostics. |

The app-embedded OAuth client ID and client secret are public app constants
(not user secrets) and are used for token exchange/refresh. The optional add-on
exposes a `client_secret` override in case VW rotates it. Refreshed tokens are
persisted in Home Assistant's config entry storage; `diagnostics.py` redacts
all credentials, tokens, session data and SPIN.

## Entities

Entity IDs use the VIN in unique IDs, so multiple vehicles are supported.
Availability is honest: missing API values remain `unknown`/unavailable rather
than fake zeros.

| Platform | Entities |
|---|---|
| `sensor` | Odometer (km), 12 V battery voltage (V), fuel level (%), ethanol level (%, flex-fuel when reported), fuel consumption (km/L; unit inferred), range (km; created for all vehicles, populated when reported), warning count (with `warnings` attribute). Live-verified extras (2026-12-22): next service (km; enriched attributes include plan, offers, dealer, warranty seals/flags, scheduled booking, recalls and service history), warranty, service plan (state = next revision description; attributes: `plan`, `offers`, `dealer`, `seals`, `scheduled`, recalls, `next_service`), service dealer (state = dealer name; attributes: dealer details), vehicle health report (`ALL_GOOD` etc.; attributes: priority, checked_at, categories, maintenance events), recalls (count; attributes: normalized `recalls`, `recall_count`, `has_recall`, `recall_scheduled`), vehicle details (model code + engine/fuel/transmission/drive/manufacturer/production/platform/OCU/connectivity/available-privileges + `telemetry_status`/`telemetry_status_code`/`telemetry_fresh`/`telemetry_last_update` attributes), clamp state, instrument cluster time, heading. Trip statistics (monthly): `trip_distance_month` (km; attributes include sanitized `trips` dict: summary/comparison/last_trip/recent_trips), `trip_count_month`, `trip_avg_fuel_economy` (km/L), `trip_avg_speed` (km/h), `last_trip_distance`, `last_trip_fuel_economy`, `last_trip_avg_speed`, `last_trip_stops`, `last_trip_start`, `last_trip_end`; all stay unknown when unavailable and never store GPS locations. Zapay (link-only): state is the Zapay URL (`https://vw.usezapay.com.br/`) when the account `modules` includes `zapay`, with attributes `url`, `available`, `informational_only`, `note` — no debt polling (see [docs/ZAPAY.md](docs/ZAPAY.md)). Speculative/supported-when-detected: traction battery level (%), electric range (km), charging power (kW), charging time remaining (min). |
| `binary_sensor` | Doors open and windows open (aggregate), one entity per door/window key returned by the API (e.g. front/rear left/right, trunk/tailgate, hood, sunroof), per-door lock entities (from `doorLockStatus`; on = locked), per-light entities (from `lightStatus`, e.g. parking lights), online (attributes: `last_checked`, `status_code`). If electric/charging support is reported: charging, plugged in. Engine running (not for BEVs). |
| `lock` | Central lock (`lock` / `unlock`) using Carro Conectado `lockStatus`, with `door_locks` and `clamp_state` attributes. |
| `device_tracker` | GPS location from status/latest-location data, with `location_timestamp`, `heading` and `location_source` attributes when available. Updated by fast `latestLocation`-only ticks while the car is on/grace; see [trip visualizer consumption](docs/LOCATION-TRACKING.md#consuming-the-data-for-a-trip-visualizer). |
| `image` | Vehicle status image: the same layered top-down car used by the official app, rendering open doors (swung-out red door), open windows (red window highlight), open trunk, open bonnet and model-specific body; attributes include `doors_locked`, `doors_open`, `windows_open`, `door_locks`, `open_doors`, `open_windows`, `trunk_open`, `hood_open`, `any_open`, `image_model`. See [docs/VEHICLE-IMAGE.md](docs/VEHICLE-IMAGE.md). |
| `button` | Honk, flash lights, start engine, stop engine — only with `enable_commands` and explicit capability support (no engine button on BEVs). Open Zapay — shown when the account enables the `zapay` module; pressing it loads `persistent_notification` if needed and creates a persistent notification with the `https://vw.usezapay.com.br/` link (no network call). The same URL is the state of the Zapay sensor. |

Fuel entities are skipped for detected BEVs; fuel/EV capability flags
(`fuel`, `electric`, `charging`) are tri-state, so unknown models still get
baseline telemetry and benign entities. The speculative EV entities only
appear when the payload/model heuristics mark them supported and are not
verified live.

## Services

Services accept `vin` or `entity_id` to choose the vehicle. With exactly one
loaded vehicle both can be omitted; with multiple vehicles you must specify
one. `refresh` with no target refreshes all loaded vehicles.

| Service | Description |
|---|---|
| `ha_meu_vw.lock` / `ha_meu_vw.unlock` | Lock/unlock central doors (`{lock: true|false}` API body). |
| `ha_meu_vw.honk` / `ha_meu_vw.flash` | Honk (horn+lights) / flash lights using the confirmed `{horn, lights}` body. |
| `ha_meu_vw.engine_start` / `ha_meu_vw.engine_stop` | Remote engine start/stop; `engine_start` and `engine_stop` accept an optional `spin` override. Requires `enable_commands` and supported vehicle privileges; see limitations for live SPIN/pairing acceptance. |
| `ha_meu_vw.refresh` | Request an immediate coordinator refresh. |

Login failures now surface a scrubbed diagnostic detail on the config/reauth
form and in logs; see [docs/SETUP.md](docs/SETUP.md#diagnostics-and-logs).

```yaml
service: ha_meu_vw.unlock
data:
  vin: YOUR_VEHICLE_VIN
```

Command services raise an error when commands are disabled in options or when
the selected vehicle/API rejects the command.

## Authentication and interactive VW ID steps

The integration uses the same public OAuth client embedded in the Meu VW APK
against `identity.na.vwgroup.io`, then renews access tokens with the refresh
token and persists rotated tokens in the config entry.

- **Simple onboarding:** choose **Meu VW account**, enter e-mail + password
  only; discovery, token persistence/rotation and vehicle setup run
  automatically (see [docs/SETUP.md](docs/SETUP.md)).
- **Password login** follows the legacy VW ID IDKit flow: it GETs the authorize
  URL, submits the e-mail identifier form, parses the password page's
  `window._IDK` CSRF/HMAC/relay-state data, submits the password, follows
  HTTPS redirects manually, and parses the `myvw://callback` code/tokens.
- **Generic HTML form steps** returned by the IdP (for example OTP, e-mail
  verification, or terms/consent pages that are ordinary HTML forms) are
  presented by the config flow and submitted with their hidden fields and
  cookies.
- **Unsupported interactive pages** that require CAPTCHA, JavaScript-only
  widgets or device approval cannot be scripted. Use **Advanced: browser
  sign-in** (open the shown authorize URL in a real browser, sign in, paste the
  final callback URL), or complete login in the official app and paste a
  refresh token in **Advanced: paste a refresh token**.
- **Diagnostics on failure:** forms show a secret-scrubbed **Last VW error**
  with the exact step/HTTP status/VW error code; detailed debug logs (URL
  paths, HTTP statuses, form field names, redacted error bodies; never
  passwords/tokens) are available via **Enable debug logging** in Home
  Assistant. Network/TLS failures map to `cannot_connect` instead of being
  reported as bad credentials. See [docs/SETUP.md](docs/SETUP.md#diagnostics-and-logs).
- **Carro Conectado terms**: when the account/vehicle reports Carro Conectado
  terms not accepted, the config flow offers a TOS acceptance step using the
  `manifest`/`manifestVersion` returned by
  `GET v2/carnet/tsds/securecontent/tos` and the enrollment endpoints. Terms
  may also be accepted in the official app first.
- If authentication expires, Home Assistant prompts reauthentication; refresh
  failures fall back to password login when credentials are stored.

Full request details, endpoints and open questions are in
[`docs/API-RESEARCH.md`](docs/API-RESEARCH.md).

## Remote commands

All command endpoints expect a `{ "data": { "correlationId": "..." } }`
response and are gated by vehicle privilege flags
(`lockAndUnlockALL`, `honkAndFlashALL`, `remoteStartALL` with
`capabilityStatus === "AVAILABLE"`), plus `enable_commands`. Live response
shapes and server-side SPIN enforcement are not yet live-verified.

| Command | Request | Body / notes |
|---|---|---|
| Lock / unlock | `PUT v2/carnet/remote/lockunlock/vehicle/{vehicleId}` | Confirmed body `{"lock": true}` / `{"lock": false}`. |
| Honk / flash | `PUT v2/carnet/remote/honkflash/vehicle/{vehicleId}` | Confirmed `{horn, lights}` body: honk/honk+flash uses `{"horn":true,"lights":true}`; flash uses `{"horn":false,"lights":true}`. |
| Engine stop | `POST v2/carnet/remote/engine/stop/vehicle/{vehicleId}` | Confirmed request, no body. |
| Engine start | `POST v2/carnet/remote/engine/start/vehicle/{vehicleId}` | Builds the APK-reconstructed body: `{timestamp: {remoteStartButtonSelect, firstSPINDigitEntry, lastSPINDigitEntry}, pairingId, privateKey}` with epoch-second timestamps and a P-256 PKCS#8 private key. |

A SPIN configured in integration options/entry is used for SPIN validation and
the `SPIN` header on Carnet requests (plus `x-user-id` when known). Engine
start success requires a server-recognized pairing (`pairingId` tied to the
key) and SPIN acceptance; both are **blocked on live-account verification**.
See [`docs/API-RESEARCH.md`](docs/API-RESEARCH.md) for SPIN/pairing endpoint
details and the implementation-vs-unverified table.

## Limitations

- **Live verification is partial:** interactive Meu VW e-mail/password login,
  token refresh, vehicle discovery and status/telemetry read were verified live
  on 2026-12-22 against a real Brazilian account/vehicle. Still not
  live-verified: MFA/OTP/CAPTCHA pages, Carro Conectado terms acceptance,
  remote commands/SPIN/pairing/engine-start acceptance, BEV/PHEV payloads or
  other vehicle models, a real Home Assistant/HACS install, and the optional
  Supervisor add-on/MQTT broker. The API contract is reverse-engineered from
  APK 52.5.0/60.6.4 (with 52.6.0 BuildConfig cross-check).
- **Brazil only:** the researched backend is `myvw-core-api.itd.vw.com.br` /
  Brazilian Meu VW. Other regions use different apps/APIs.
- **BEV/PHEV fields are speculative:** the APK has `isElectric` but no
  traction SOC/charging/electric-range/climate parsing or commands. Tolerant
  EV aliases are future-facing test surface, not confirmed upstream fields.
- **Interactive auth is best-effort:** generic HTML pages are handled and the
  live IDKit login succeeded after the relative-action fix; CAPTCHA/JavaScript/
  device-approval pages still cannot be automated headlessly — use browser
  sign-in or `session_token` if a step cannot be completed.
- **Engine start/pairing acceptance is unverified:** the payload is
  reconstructed from bytecode; whether VW accepts a client-generated P-256
  key and pairing is unknown. Never rely on remote engine start in enclosed
  spaces or unsafe situations.
- **Inferred units/fields:** fuel consumption (`long_fuel_consumption` and
  status `fuelConsumption`) is inferred as km/L; naive telemetry timestamps are
  interpreted as Brazil time (`-03:00`); `latestLocation`/`onlinestatus` and
  the extended status fields were confirmed live on 2026-12-22 (see
  [`docs/LIVE-ENDPOINT-SWEEP.md`](docs/LIVE-ENDPOINT-SWEEP.md)); history
  outcomes remain partly unknown and failures are tolerated. The live account
  returned `onlinestatus` and status fields with the VW Play Connect telemetry
  block inactive (`telemetry.status = -1`).
- **Service/trip data is read-only:** the integration only performs GETs for
  the SOB maintenance plan/offers and dealer lookup (cached 24 h) and monthly
  Carnet trip statistics (cached 1 h, disabled with `enable_trips: false`).
  It does not create/cancel bookings, submit claims, add/delete service
  history, create revalidation intentions or dispatch roadside assistance.
  Trip GPS `locations` and trip IDs are stripped before storage/attributes.
  See [`docs/TRIPS-AND-SERVICE.md`](docs/TRIPS-AND-SERVICE.md).
- **Rate limits unknown:** full status/telemetry polling defaults to 300 s
  (UI minimum 60 s). While the car is on, only the lightweight
  `latestLocation` endpoint is polled faster (default 30 s); HTTP 429 honors
  `Retry-After` and other location failures back off exponentially, with
  cached data kept available. Avoid running conflicting sessions with the
  official app.
- **Car-on signal assumption:** live status exposes `clampState` (observed
  `OFF` only); the integration treats documented `ON` values as car-on and
  falls back to mapped `engine_running` aliases when absent. Unknown values
  stay in normal slow mode, so adaptive location is best-effort until a live
  on-cycle confirms the active value. See
  [`docs/LOCATION-TRACKING.md`](docs/LOCATION-TRACKING.md).
- **Add-on:** optional and fixture-tested only; no live Supervisor or MQTT
  broker validation yet (the shared interactive client login was verified via
  the HACS integration).

## Verification status

| Check | Status |
|---|---|
| Unit, fixture and HA runtime tests | Local HA-harness `pytest` suite: **467 passed** (includes HA 2026.2.3 runtime harness, adaptive location scheduling/backoff, login diagnostics/action-resolution, multi-vehicle and add-on tests); lightweight add-on suite: **434 passed, 2 skipped**; `ruff check .`, `ruff format --check .` and `mypy` clean; also wired in `.github/workflows/tests.yml` |
| Hassfest | Passed locally via `ghcr.io/home-assistant/hassfest` (all 25 plugins, `Integrations: 1`, `Invalid integrations: 0`) |
| HACS validation action | Passed `ghcr.io/hacs/action:main` (category `integration`) against the public repository: **All (10) checks passed** (archived, brands, description, hacs.json, information, categories, manifest, issues, license, topics); workflow `.github/workflows/validate.yml` runs the same check |
| Live Meu VW account | **Partially verified** (2026-12-22): interactive e-mail/password login, token refresh, garage discovery and status/telemetry read succeeded on a real BR account/vehicle; MFA/terms, remote commands/SPIN/pairing, BEV/PHEV and other models still unverified live |
| Live Home Assistant install via HACS | **Not verified** — needs real HA instance reload/upgrade test |
| Optional Supervisor add-on | **Fixture-tested only** (shared interactive auth verified via HACS integration) |

## Development

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, tests, linting,
hassfest/HACS validation and the `vwlib` sync workflow for the add-on. Reverse
engineering notes (endpoints, payloads, evidence labels, fixture provenance,
confirmed vs. inferred) live in [`docs/API-RESEARCH.md`](docs/API-RESEARCH.md);
the 2026-12-22 live endpoint sweep and hidden-field findings are in
[`docs/LIVE-ENDPOINT-SWEEP.md`](docs/LIVE-ENDPOINT-SWEEP.md).

## Disclaimer

MIT licensed. Repository: <https://github.com/willianrod/ha-meu-vw>. Not
affiliated with Volkswagen AG. "Volkswagen", "Meu VW", "Carro Conectado" and
vehicle model names are trademarks of their respective owners. Use only with
vehicles/accounts you are authorized to access and obey local laws regarding
remote vehicle control.
