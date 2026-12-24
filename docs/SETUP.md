# Setup guide — ha-meu-vw

This guide walks through installing **ha-meu-vw** in Home Assistant (HACS),
the first-run configuration, MFA/verification troubleshooting, the optional
Supervisor add-on path, supported vehicles and frequently asked questions.

> Unofficial project — not affiliated with Volkswagen. The Meu VW API is
> private and may change; see the disclaimer in [README](../README.md).
>
> Live status (2026-12-22): interactive e-mail/password login, token refresh,
> vehicle discovery and status read are verified against a real Brazilian
> Meu VW account; the first-run flow below is the verified path.

## 1. Before you start

- A **Meu VW (Brazil)** account (`br.com.vw.connected.car`) with your vehicle
  added and Carro Conectado active. Only the Brazilian Meu VW backend
  (`myvw-core-api.itd.vw.com.br`) is supported.
- Your **Meu VW e-mail and password**. That is all most users need.
- Home Assistant **2026.2 or newer** (Python 3.13+). For HACS, install HACS
  first if you do not already have it.
- Keep the official Meu VW app usable. The integration polls conservatively
  (default every 5 minutes) and avoids concurrent command sessions.

## 2. Install with HACS (recommended)

1. Open Home Assistant → **HACS**.
2. Open the top-right menu → **Custom repositories**.
3. Add `https://github.com/willianrod/ha-meu-vw` and choose category
   **Integration**, then **Add**.
4. Search for **Meu VW** in HACS and install it.
5. Restart Home Assistant.

### Manual installation (without HACS)

Copy `custom_components/ha_meu_vw/` into your Home Assistant configuration
directory as `config/custom_components/ha_meu_vw/`, then restart Home
Assistant.

## 3. First-run configuration

1. Go to **Settings → Devices & services → Add integration**, search for
   **Meu VW**.
2. Choose one of the options:
   - **Meu VW account (e-mail and password)** — recommended for almost
     everyone.
   - **Advanced: paste a refresh token** — only needed if VW ID shows a page
     that cannot be completed in the config flow (see
     [MFA troubleshooting](#4-mfa-and-vw-id-verification-troubleshooting)).
   - **Advanced: browser sign-in (paste callback URL)** — robust fallback when
     e-mail/password login is blocked by CAPTCHA, anti-bot or MFA pages: open
     the authorize URL shown in the form in a real browser, sign in, then paste
     the final callback URL from the browser address bar.
   - **Mock demo vehicle (offline, no account)** — adds a deterministic
     demo vehicle with no network calls, useful for trying entities/services.
3. On the account form enter your **Meu VW e-mail** and **password**, then
   submit. The integration automatically:
   - signs in through VW ID's legacy IDKit e-mail/password flow;
   - renews and rotates access/refresh tokens and saves them in the config
     entry;
   - prompts you with a form if VW ID asks for an OTP/verification code or
     terms acceptance on an ordinary HTML page;
   - discovers **every vehicle** in your Meu VW garage and creates devices and
     entities for each one;
   - asks you to accept Carro Conectado terms if the account/vehicle has not
     accepted them yet.
4. After setup, a device is created for each discovered vehicle. Open the
   integration's **Configure** button to adjust options:
   - **Poll interval** (default 300 s; allowed 60–3600 s, keep at least 300 s
     to avoid VW rate limits);
   - **Fast location polling while the car is on** (enabled by default; polls
     only `latestLocation` at 30 s by default while on/grace, configurable
     15–300 s), with a **post-off grace period** (default 120 s, 0–900 s) to
     capture the final parked position — see
     [`docs/LOCATION-TRACKING.md`](LOCATION-TRACKING.md);
   - **Vehicles to import** — multi-select list of discovered vehicles
     (leave empty to import all vehicles in the account);
   - **Enable remote commands** — lock/unlock, honk/flash and engine buttons
     and service calls;
   - **Enable trip statistics** — monthly aggregate trip statistics
     (independent of adaptive location tracking);
   - **SPIN** — optional security PIN used for SPIN validation and engine
     start/stop (stored in the config entry and redacted from diagnostics).

### Multi-vehicle accounts

All vehicles returned by `v2/core/vehicles/garage` become separate Home
Assistant devices with their own entities, model/capabilities and unique IDs.
You can restrict which vehicles are loaded at any time with **Configure →
Vehicles to import**.

### Re-authentication

If VW revokes or expires the session, Home Assistant starts a re-auth
notification. Open it, enter the current password (or a refresh token if
needed) and the integration refreshes the entry and reloads. Errors are shown
in the flow (`Invalid authentication`, `Could not reach the Meu VW API`, etc.)
with details in the Home Assistant logs.

## 4. MFA and VW ID verification troubleshooting

The VW ID identity provider sometimes asks for an extra step after the
password.

| Page / situation | What happens |
|---|---|
| Ordinary HTML form: OTP/e-mail verification code, terms/consent checkbox or select | The config flow shows a **VW ID verification** step with the page's fields; fill it in and submit. |
| Multiple steps (e.g. OTP then terms) | Each page is presented in turn; cookies and hidden fields are preserved. |
| CAPTCHA, JavaScript-only widget, device approval, authenticator app, "check your other device", anti-bot page | These cannot be automated headlessly. The flow shows **Manual VW ID verification**: complete the step in the official Meu VW app/browser and paste a **refresh token**, or use **Advanced: browser sign-in** (below) which lets you finish the full login in a real browser and paste the callback URL. |
| E-mail not registered / VW offers account registration | The login stops with an `email_not_registered` diagnostic instead of submitting the password to the registration page. Check the e-mail address (or use the browser sign-in option if you intentionally need registration). |
| Still seeing the old generic "use Avançado para colar um refresh token" text with no diagnostic line | That exact wording is from v0.2.0; update the HACS integration to **v0.3.1+ (latest v0.5.0)** and reload Home Assistant. v0.3.1+ shows the real VW step/HTTP status/error in **Last VW error** and in logs for HTTP 400/401 before or after the password POST. |
| HTTP 400 / `generalErrorBranded` from VW ID | v0.3.1 fixes IDKit form-action resolution (relative `login/authenticate` paths no longer become `/login/login/authenticate`; query strings are stripped only on credential endpoints; empty-action consent/terms forms post to the full current URL with query). The warning log now includes a redacted bounded response body and `errorDescription`/`errorTitle` so any remaining 400 can be diagnosed without debug mode. |
| Password rejected or generic “VW rejected the e-mail/password” error | The form now shows **Last VW error** with the exact step/HTTP status/VW error code (passwords/tokens redacted). Check the e-mail/password in the official app, wait a few minutes if VW rate-limits attempts, and check the Home Assistant logs (see [Diagnostics and logs](#diagnostics-and-logs)). VW may also require verification or block data-center/automated requests; use the browser sign-in fallback if the detail shows an anti-bot/CAPTCHA/HTTP 403/429 response. |
| Integration stopped updating for hours and logs show `VW refresh failed` then `VW authorize redirected straight to the app callback` | v0.4.2 fixes the automatic password re-login when VW ID has an active SSO session (it now completes the immediate callback code exchange, and retries once with a fresh login form if the SSO callback is stale). Transient IdP network/5xx/429 errors now retry on the next poll instead of forcing a manual re-auth. Update to **v0.4.2+** and reload Home Assistant. |

### Advanced: browser sign-in (callback URL)

1. In the Meu VW config flow menu choose **Advanced: browser sign-in (paste
   callback URL)**.
2. Copy the **Authorize URL** shown in the form into any desktop/mobile
   browser.
3. Sign in and complete any VW ID MFA/terms/CAPTCHA pages in the browser.
4. After the redirect to the app callback scheme, copy the complete final URL
   from the address bar (it contains `code=...` or `refresh_token=...`) and
   paste it into the form. The integration exchanges the one-time code (or
   uses the refresh token) locally and stores the resulting session in Home
   Assistant. The callback URL is treated as a secret; it is never logged.

### Where to get a refresh token (advanced fallback)

The config flow's **Advanced: paste a refresh token** option accepts a VW ID
refresh token. Complete the login in the official Meu VW app or in a browser
session first, then paste the token. Treat it like a password: it is stored
only in Home Assistant's config entry and redacted from diagnostics. Do not
share it in issues or logs.

If you already have a working entry, use **Configure** for polling/vehicle
options; use the re-auth flow (or remove and re-add the integration) if the
token expires or is revoked.

## Diagnostics and logs

Every login form now displays a **Last VW error** line with a short,
secret-scrubbed diagnostic such as:

```text
AuthError: VW login requires attention (HTTP 403): Access denied ...
AuthNetworkError: VW GET request failed: SSLError ...
AuthError: VW token endpoint rejected the client credentials (invalid_client, HTTP 401) ...
```

The same detail is written to the Home Assistant log at warning level, and
step-by-step IdP diagnostics (host/path without query strings, HTTP status,
redirect pages, form field names and VW error bodies with token-like values
redacted) are written at debug level. To collect shareable logs:

1. **Settings → Devices & services → Meu VW → Enable debug logging** (or add
   `custom_components.ha_meu_vw: debug` to `configuration.yaml` logger and
   restart).
2. Reproduce the failed login once.
3. Open **Settings → System → Logs**, filter for `Meu VW` /
   `custom_components.ha_meu_vw`, and download/share the relevant lines.
4. **Redact before sharing:** never share your password, refresh/access/ID
   tokens, callback URL, SPIN or VIN. The integration redacts passwords,
   client secrets and token-like query/body values from error messages and
   logs, but review logs before posting publicly.

The client sends browser/WebView-like headers (`User-Agent`, `Accept`,
`Accept-Language`, `Origin`/`Referer` on form posts) matching the real Meu VW
app WebView flow, and distinguishes network/TLS errors (`cannot_connect`) from
VW rejecting credentials/verification (`invalid_auth`). The app-embedded OAuth
client ID/secret in APK 60.6.4 remain the same, and a live credential-free probe
on 2026-12-22 confirmed the IdP still serves the legacy IDKit identifier page
and accepts the app client authentication at `/oidc/v1/token`.

## 5. Optional Supervisor add-on (MQTT bridge)

The HACS integration is the primary path and is self-contained. For Home
Assistant Supervisor/OS users who prefer an add-on and MQTT Discovery, the
repository also ships an optional add-on under [`addon/`](../addon/README.md):

1. In Home Assistant: **Settings → Add-ons → Add-on Store**.
2. Top-right menu → **Repositories** → add
   `https://github.com/willianrod/ha-meu-vw` → **Add**.
3. Install **Meu VW** from the **ha-meu-vw addons** section.
4. On the **Configuration** tab enter your Meu VW e-mail/password (or set
   `mock: true` first for an offline test). Leave `mqtt_host` blank to use the
   Supervisor MQTT service automatically, or fill explicit broker settings.
5. Start the add-on and open the **Meu VW** sidebar panel or **Open Web UI**
   for status/login testing. MQTT Discovery creates entities in Home Assistant.

Add-on limitations: it polls the same API and shares the same client library,
but is fixture-tested only (no live Supervisor/MQTT broker validation yet); it
stores its session in `/data/session.json` (mode `0600`). It is not required
for the HACS integration.

## 6. Supported vehicles

The integration is model-agnostic: it reads `vehicleModel`,
`vehicleVersionName`, model year, capability flags and the vehicle's status/
telemetry payload from the API.

- **Combustion / flex**: Nivus, Polo, Virtus, T-Cross, Taos, Gol, Voyage, Fox,
  SpaceFox, Saveiro, Amarok, Jetta, Tiguan, Golf (TSI/GTI), Passat, Up! and
  other models using the Brazilian Meu VW app.
- **BEV / PHEV**: models whose account/payload reports them (e.g. ID.4-family
  or eHybrid trims) get tolerant EV field mapping and capability detection.
  **Important:** APK 52.5.0 and 60.6.4 only read `config.vehicle.isElectric`
  as a powertrain discriminator and do **not** parse traction battery SOC,
  charging, plug or electric-range fields; no charging/climate commands exist.
  The EV mapping is future-facing/speculative until a live BEV/PHEV account is
  verified. See [docs/API-RESEARCH.md](API-RESEARCH.md).

Unknown or sparse models use tri-state capabilities and still get baseline
telemetry entities; missing values stay unavailable/unknown rather than fake
zeros. Fixtures cover ICE/flex, SUV/TSI, GTI, pickup, BEV, PHEV and a legacy
sparse car (`tests/fixtures/vehicle_models/`).

## 7. FAQ

**Do I need to enter a region or VIN?** No. Brazil (`BR`) is the only supported
region and all vehicles in the account are discovered automatically. Use
**Configure → Vehicles to import** if you want to hide some vehicles.

**Why do some entities appear on one car but not another?** Entities are
capability- and payload-driven: a BEV gets no fuel sensors, a car whose
privileges report honk/flash available gets those command buttons, and
doors/windows use whatever keys that model's status payload returns.

**Why are there no charging or climate entities?** Neither APK version contains
charging, preconditioning/climate or charging-schedule endpoints/fields; the
integration intentionally does not fabricate them.

**Remote commands return errors or buttons are missing.** Buttons/services
require `enable_commands`, the vehicle's `privileges.*.capabilityStatus` to be
`AVAILABLE`, and (for engine start) a configured SPIN. Server-side SPIN
enforcement and remote-start pairing acceptance are not live-verified yet; see
the limitations in [README](../README.md) and [API research](API-RESEARCH.md).

**How often does it update?** Full status/telemetry defaults to every 300
seconds. While the car is on (or in the post-off grace window), only the
lightweight `latestLocation` endpoint is polled at `location_poll_interval`
(default 30 s, configurable 15–300 s) to provide location points for a trip
visualizer; full polls keep their 300 s cadence. VW rate limits are unknown:
keep full polling ≥ 300 s, avoid restarting repeatedly, and avoid running the
official app concurrently during commands. HTTP 429 on location polling is
backed off using `Retry-After`; other location failures use exponential
backoff while cached data stays available. See
[`docs/LOCATION-TRACKING.md`](LOCATION-TRACKING.md) for the car-on assumption
and how to consume the device tracker history.

**Multiple vehicles: will my entities collide?** No. Unique IDs include the
VIN and devices have separate identifiers; one config entry can poll all
vehicles, and a failed vehicle is skipped without hiding the others.

**“Login succeeded but no vehicles were returned”.** Check that the car is
added to the Meu VW account and Carro Conectado is active/associated in the
official app. Vehicles without Carro Conectado/telemetry cannot be polled.

**Where are logs/diagnostics?** **Settings → Devices & services → Meu VW →
Diagnostics** downloads redacted configuration/coordinator data (credentials,
tokens, SPIN and session data are redacted). Use **Enable debug logging** on
the integration if you need detailed logs; never paste passwords/tokens/VINs in
public issues.

**Is my data safe?** The integration talks directly to the Meu VW API from
your Home Assistant instance. Credentials/tokens stay in Home Assistant's
config entry storage; no data is sent to the project. See
[SECURITY.md](../SECURITY.md).

**Uninstall.** Remove the integration from **Settings → Devices & services**
(and delete the config entry), then remove the repository/custom component
and restart HA. For the add-on, uninstall it from the add-on store.
