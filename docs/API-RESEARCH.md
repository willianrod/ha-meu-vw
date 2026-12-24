# Meu VW Brazil API research notes

**Research date:** 2026-12-21 / 2026-12-22 (America/Sao_Paulo)
**Target:** Volkswagen **Meu VW** Android app, Brazil (`br.com.vw.connected.car`)
**Scope:** model-agnostic reverse engineering of the LATAM/Brazil connected-car API (ICE, flex,
TSI/GTI, SUVs, pickups, BEV/PHEV where the app exposes a discriminator). The contract below came
from static APK analysis and credential-free probes; a follow-up live verification on
**2026-12-22** with an owner account confirmed interactive e-mail/password login, token refresh,
garage discovery and status/telemetry read (after fixing client-relative IDKit action resolution).
No credentials, tokens, VINs or personal data are reproduced here; MFA/terms, remote commands,
SPIN/pairing, BEV/PHEV and other models remain live-unverified.

This document combines static bytecode analysis of the Brazil APKs (52.5.0 and 60.6.4), public
sources, and credential-free probes of the identity provider. It contains **no personal
credentials**. The only credential material reproduced below is the OAuth client ID and the
app-embedded client secret that are already embedded in the public APK and in this repository's
code.

> **Verification status:** live verification against a real Meu VW account and vehicle is pending.
> Request shapes marked **Confirmed** come from bytecode, not from captured traffic. Everything
> requiring live server behaviour is listed in [§11](#11-implementation-vs-unverified).

---

## 1. Scope, evidence labels and artifacts

### 1.1 Evidence labels

| Label | Meaning |
|---|---|
| **Confirmed** | Directly observed in bytecode/DEX: the app reads this exact path/key/string or calls this exact method/path. |
| **Inferred** | Follows from surrounding client code (expected wrapper, server requirement, field unit), but the live response/value was not observed. |
| **Constructed** | Chosen for a synthetic fixture/test; **not** observed in the APK or live API. |
| **Unknown / not found** | Searched both bundles and did not find a read, string or endpoint. Absence is from the inspected bundles, not proof the server never returns it. |
| **Live probe** | Observed unauthenticated against the identity provider on 2026-12-22. |

Function references use Hermes bytecode function IDs: `52#NNNNN` = APK 52.5.0, `60#NNNNN` = APK
60.6.4. Line references point at the disassembly files on the research machine.

### 1.2 Artifacts outside the repository

APK binaries, dex/bundle files, disassemblies, captured HTML and credential-free probe data are
kept **outside** this repository (under research scratch directories) and are not committed. This
repository contains only documentation, synthetic fixtures and source code. In particular:

- No APK/`.dex`/`.hasm`/`.so` binaries or decompiled dumps.
- No real user credentials, tokens, cookies, SPINs, VINs or captured responses in git.
- Test fixtures use synthetic VINs, plates, IDs, dates and values.

<details>
<summary>Research artifact inventory (not in repo)</summary>

| Item | Notes |
|---|---|
| Brazil 52.5.0 | versionCode **578**, Nov 2025, React Native + Hermes HBC v96; end-to-end disassembled (primary source `#NNNNN` 52 IDs). |
| Brazil 60.6.4 | versionCode **781**, minSdk 24/targetSdk 36; Aptoide base-only APK sha256 `8db4e3840fffee9791faf11b8d9c152c34c09fcd51b7b14ec10b2ad691516573`; disassembled for delta/command/SPIN comparison. |
| Brazil 52.6.0 | BuildConfig cross-check only (client ID/secret/URLs unchanged). |
| Argentina 50.0.0 | `br.com.vw.connected.car.argentina`, versionCode 120, plain JS bundle; uses the same backend URLs and client ID/secret with `COUNTRYCODE=AR`. |
| Tools | Python 3.13, Node 24, androguard 4.1.4, hermes-dec (HBC v96); jadx failed on a JVM security config error and nothing relies on it. |

</details>

### 1.3 Evidence sources

- Bytecode disassembly: `52#NNNNN` and `60#NNNNN` references throughout this document.
- Credential-free IdP probes on 2026-12-22 (`GET /oidc/v1/authorize`, dummy `POST /oidc/v1/token`,
  `/.well-known/openid-configuration`).
- Prior 52.5.0 contract notes retained for auth/transport details not re-inspected in the newer
  passes; where a detail was not re-verified in 60.6.4 it is marked **Inferred** or noted.
- Public VW Brazil pages and OSS clients were used only as background/reference (see §12).

---

## 2. Summary

- Brazil is a **separate LATAM connected-car stack** (Volkswagen do Brasil / `itd.vw.com.br`), not
  the EU/NA VW Connect / Car-Net / CARIAD-BFF stack: no `emea.bff.cariad.digital`, no
  `mal-*.prd.ece.vwg-connect.com`, no EU client `a24fba63-...`, no `con-veh.net`.
- Bespoke REST API under `/api/v2/core/...` and `/api/v2/carnet/...` on
  `myvw-core-api.itd.vw.com.br`.
- OAuth via the VW Group NA/LATAM IdP `identity.na.vwgroup.io` with a **confidential** OIDC client
  (client ID + embedded app secret, Basic auth at token endpoint) and a legacy IDKit HTML login.
- Argentina "Mi Volkswagen" (`br.com.vw.connected.car.argentina`, v50.0.0) shares the same backend
  URLs and client credentials with `COUNTRYCODE=AR`, suggesting one LATAM codebase/backend with
  per-country build config.
- Carro Conectado status/location and remote commands are available for models whose config
  enables `modules.carnet`. Meu VW Connect telemetry (odometer, fuel, consumption, 12 V battery) is
  embedded in `v2/core/configuration/country` for VW Play models.
- **Important BEV/PHEV limitation:** the APK has an `isElectric` vehicle flag but does **not**
  parse traction battery state-of-charge, charging status/plug, electric range, or climate data in
  either inspected version. No charging or climate endpoints exist in the APK. See §5.5.

---

## 3. Authentication

### 3.1 Constants

Confirmed from 60.6.4 `classes2.dex` `br.com.vw.connected.car.BuildConfig`; the same core constants
are present in 52.5.0.

| Constant | Value | Notes |
|---|---|---|
| `VW_ID_BASE_URL` | `https://identity.na.vwgroup.io/oidc/` | OIDC authorize/token/logout (revoke added in 60.6.4). |
| `CORE_API_URL` | `https://myvw-core-api.itd.vw.com.br/api/` | All `v2/...` Core/Carnet paths append without a leading slash. |
| `VW_ID_CLIENT_ID` | `98a2cbe5-4f0e-4917-991f-78ffa7e07d00@apps_vw-dilab_com` | Embedded public OAuth client ID. |
| `VW_ID_CLIENT_SECRET` | *embedded public-APK app credential (literal kept in `vwlib/auth.py` as `EMBEDDED_CLIENT_SECRET`, not duplicated in docs)* | Embedded **app** credential (not a user secret) shipped inside the Android APK; sent via Basic auth at token/revoke. Kept so e-mail/password onboarding works without asking users for it; overridable with `client_secret` if VW rotates it. |
| `VW_ID_CALLBACK` | `myvw://callback` | Primary redirect scheme. |
| `VW_ID_SCHEME` | `my.volkswagen.app.scheme://callback` | Alternate scheme string intercepted by WebView. |
| Scopes | `openid profile address cars phone` | Hard-coded in authorize URL. |
| Response type | `code id_token token` | Hybrid flow. |
| Locale / country | `ui_locales=pt-BR`, `COUNTRYCODE=BR`, `LANGUAGE=pt-BR` (`LOCALE=ptBR`, `SYSTEM_CODE=myvw`) | |
| PKCE | **None** | No `code_challenge*` in either version. |
| App versions | 52.5.0 (versionCode 578), 60.6.4 (versionCode 781) | |

Additional 60.6.4 BuildConfig URLs (not required for the documented Core/Carnet flows):
`APIGEE_BASE_URL` (`https://api.itd.vw.com.br/myvw/api/`),
`DEALER_API_URL` (`https://myvw-international-dealers.itd.vw.com.br/api/`),
`OTTO_BFF_API_URL` (`https://app.vwbrain.vw.com.br`),
`SELLER_API_URL` (`https://appvendedor-api-br.itd.vw.com.br/`),
`SOB_API_URL` (`https://sob-api-global.itd.vw.com.br/api/`).

### 3.2 Authorize, IDKit login and callback

Static functions: `WwIdScreen` `52#37128` / `60#38288`.

1. **Authorize** — WebView opens (the app hard-codes `nonce`/`state`; a scripted client should use
   random values):

   ```http
   GET https://identity.na.vwgroup.io/oidc/v1/authorize
     ?client_id=98a2cbe5-4f0e-4917-991f-78ffa7e07d00@apps_vw-dilab_com
     &scope=openid%20profile%20address%20cars%20phone
     &response_type=code%20id_token%20token
     &nonce=12345678901234567890123456789012
     &redirect_uri=myvw://callback
     &ui_locales=pt-BR
     &state=12345
   ```

2. **Sign-in page** — live probe 2026-12-22: returns `302` to
   `https://identity.na.vwgroup.io/signin-service/v1/signin/<client_id>?relayState=<random>`, which
   serves the legacy VW ID **IDKit HTML** page in `pt-BR`, with no CAPTCHA on the identifier page:
   - title `Bem-vindo – Introduzir e-mail`; `window._IDK.templateModel.template = loginIdentifier`
   - `form#emailPasswordForm`, `method=POST`, action
     `/signin-service/v1/<client_id>/login/identifier`
   - hidden `_csrf` (also `window._IDK.csrf_token`), `relayState`, `hmac`; visible `email`
   - `window._IDK.baseUrl = https://identity.na.vwgroup.io`

3. **Identifier → password** — classic IDKit flow (fixtures mirror this shape; password page HTML
   not captured live with credentials):

   ```http
   POST /signin-service/v1/<client_id>/login/identifier
   Content-Type: application/x-www-form-urlencoded

   _csrf=<...>&relayState=<...>&hmac=<...>&email=<email>
   ```

   The password page exposes `window._IDK` with the password form's `postAction`, `hmac`,
   `relayState`, CSRF token and parameter name. Submit to
   `/signin-service/v1/<client_id>/login/authenticate` with the password page's CSRF field,
   `relayState`, `hmac`, `email`, `password`. Follow HTTPS redirects manually with a cookie jar
   until the `myvw://callback` URL; never auto-follow the custom scheme.

4. **Callback parsing** — `52#37135` / `60#38296`: WebView intercepts `myvw://...` and
   `my.volkswagen.app.scheme://...` and returns `false` so the URL is not loaded.
   - 52.5.0 intercepted the alternate `my.volkswagen.app.scheme` only on Android (`52#37153`); 60.6.4
     intercepts both schemes on all platforms (`60#38314`).
   - Handler replaces `#` with `?`, parses via `URL(...)`, and reads `access_token`, `id_token`,
     `code`, `expires_in`; derives `valid_time_token = now + (expires_in - 10) * 1000`.
   - It then exchanges `code`, requests notification permission, updates Firebase, and fetches the
     user register.
   - No explicit `error`/`error_description` callback handling was found in the app
     (`52#37135`/`60#38296` are silent on error params); behaviour on an IdP error redirect is
     **Unknown**.
   - 60.6.4 additionally reads `hasShownBiometricScreen` and may route to a local
     `UserBiometricsScreen` (`60#38305`); this is local device biometric UI, not a remote endpoint.

5. **Token exchange** — `52#8166` / `60#8698`, Basic auth + form-encoded:

   ```http
   POST https://identity.na.vwgroup.io/oidc/v1/token
   Authorization: Basic base64("<VW_ID_CLIENT_ID>:<VW_ID_CLIENT_SECRET>")
   Content-Type: application/x-www-form-urlencoded

   grant_type=authorization_code&code=<code>&redirect_uri=myvw://callback
   ```

   Expected response fields (app reads `response.data`; sometimes top-level; shape **Inferred**):

   ```json
   {
     "data": {
       "access_token": "<jwt>",
       "id_token": "<jwt>",
       "refresh_token": "<opaque>",
       "expires_in": 3600
     }
   }
   ```

   `token_type` is not read by the app. Refresh stores the same fields and derived
   `valid_time_token`.

6. **Refresh** — `52#8170` / `60#8702`:

   ```http
   POST https://identity.na.vwgroup.io/oidc/v1/token
   Authorization: Basic base64("<VW_ID_CLIENT_ID>:<VW_ID_CLIENT_SECRET>")
   Content-Type: application/x-www-form-urlencoded

   grant_type=refresh_token&refresh_token=<refresh_token>&client_id=<VW_ID_CLIENT_ID>
   ```

7. **401 retry** — the HTTP wrapper catches 401, refreshes tokens, replaces `Authorization: Bearer
   <access_token>` and `idToken: <id_token>`, and retries the original request once; if refresh
   fails it throws the error body.

8. **Logout** — `GET https://identity.na.vwgroup.io/oidc/v1/logout?&state=12345&id_token_hint=<id_token>`;
   when the WebView URL contains `signin-service/v1/logout`, clears local storage/session.
   52.5.0 LogoutScreen `52#39955`/handler `52#39959`; 60.6.4 `60#41134`/`60#41139`.

9. **Logout token revocation (60.6.4 only)** — new call `#8736` / wrappers `#8734`/`#8737`,
   invoked before logout:

   ```http
   POST https://identity.na.vwgroup.io/oidc/v1/revoke
   Authorization: Basic base64("<VW_ID_CLIENT_ID>:<VW_ID_CLIENT_SECRET>")
   Content-Type: application/x-www-form-urlencoded

   token_type_hint=refresh_token&token=<refresh_token>
   ```

   Reads AsyncStorage `refresh_token`; if absent, returns without calling. Response schema not
   checked by the app (**Inferred**).

Stored runtime keys include `access_token`, `id_token`, `refresh_token`, `expires_in`,
`valid_time_token`, session fields (`accessToken`, `idToken`, `authorizationCode`, `countryCode`,
`language`, `language2`, `userEmail`, `isLogged`, `userAgent`, `userId`, `carnetPin`, `vw_id`,
`vin`, `vehicleVersionId`) and Carnet keys `@carnet:user_id`, `@carnet:spin`, `@carnet:pin`.
Logout clears `isLogged`, `access_token`, `id_token`, `authorization_code`, `expires_in`,
`refresh_token`, `valid_time_token`, notification tokens, `vehicle`, `coreConfig`,
`@carnet:user_id`, `@carnet:checkInfo` (60.6.4 also `PASSPORT_QR_CODE_STORAGE_KEY`).

### 3.3 Live unauthenticated IdP probes (2026-12-22)

- `POST /oidc/v1/token` with dummy refresh/code grants and the app's Basic auth returned
  `400 invalid_grant` (not `invalid_client`); a wrong client secret returned `401 invalid_client`.
  The embedded client was accepted by the IdP on that date.
- `GET /oidc/v1/authorize` returned `302` to the legacy IDKit `/signin-service/v1/signin/...` page.
- `/.well-known/openid-configuration` exposes `token_endpoint_auth_methods_supported =
  [client_secret_basic, client_secret_post]` and `response_types_supported` includes
  `code id_token token`.
- **No Play Integrity / attestation gating was observed on the Brazil token endpoint as of
  2026-12-22** (dated observation; could change if the IdP migrates).

### 3.4 Interactive IdP pages: MFA, terms, CAPTCHA

The APK has **no MFA/OTP/CAPTCHA/consent handler code** for VW ID login. It loads the IdP in a
generic WebView and only intercepts the final callback scheme; it does not parse or hardcode
post-password MFA form fields, selectors or APIs.

- E-mail + password legacy IDKit HTML is scriptable via HTTP form scraping or generic HTML form
  handling.
- Any MFA/OTP/e-mail verification/consent/CAPTCHA page is **outside the APK contract**: its HTML,
  selectors and required fields are not known until observed on a real account (**Unknown**). If
  the IdP serves a normal HTML form, a generic form handler can usually submit it; CAPTCHA,
  JavaScript-only widgets or device approval require a human/browser bootstrap or a refresh-token
  fallback.
- A URL containing `mfa` appears in both APKs in `getVwPayToken` (`52#30259` / `60#32497`):
  `https://idp-qa.vw.com.br/realms/kums-mfa-qs/protocol/openid-connect/token` with a
  `client_credentials` grant and hard-coded Basic auth. This is a **VW Pay client-credentials**
  call, **not** VW ID user-login MFA (credentials not reproduced here).

### 3.5 Carro Conectado terms / enrollment endpoints

These are app-level Carro Conectado enrollment terms, **not** the VW ID IdP consent pages. Core
functions are identical in both versions in parentheses below.

| Function | Method + path | Body / notes |
|---|---|---|
| `fetchTerms` (`52#30839` / `60#33051`) | `GET v2/carnet/tsds/securecontent/tos` | No body; response supplies `manifest` and `manifestVersion`. |
| `sendAcceptTerms` (`52#30833` / `60#33045`) | `PUT v2/carnet/tsds/enrollment/tos` | `{"userId":"<tokens.userId>","vehicleId":"<selected vehicleId>","metadata":{"manifestVersion":<value>,"manifest":<value>}}` |
| `sendAcceptOwnerTerms` (`52#30835` / `60#33047`) | `POST v2/carnet/account/enrollment/owner` | `{"firstName":"<string>","lastName":"<string>","vehicleId":"<selected vehicleId>","accepted":true}` |
| `sendAcceptPrivacyTerms` (`52#30837` / `60#33049`) | `POST v2/carnet/account/enrollment/privacy` | `{"firstName":"<string>","lastName":"<string>","accepted":true}` |

`sendAcceptTerms` first calls `getTokens()` for `userId`; owner/privacy call `fetchUserRegister()`
first. Config derivation checks `carnet.status === 1` and `carnet.tosStatus === 'TOS_ACCEPTED'` and
`associationStatus === 'ASSOCIATION_VERIFIED'`.

60.6.4 adds a second terms implementation: `fetchStaticTerms` (`60#39551`) →
`GET v2/core/termofuse/static_term`, plus online-sales term path strings
`/v2/onlinesales/term`, `/v2/onlinesales/term/ge/`, `/v2/onlinesales/term/pps/`. Exact bodies and
response semantics of the online-sales paths were not traced; do not assume they are required for
Carro Conectado.

The exact `manifest` format/signature, whether skipping terms is allowed server-side, and whether
accepting terms changes association state are **Unknown**.

### 3.6 Client hardening

- **Pinning:** `react-native-ssl-public-key-pinning` for `myvw-core-api.itd.vw.com.br`,
  `includeSubdomains: true`, dynamic hash from AsyncStorage key `MYVW_CORE_API_PS_SSL_PUBLIC_HASH`
  (prod; `_SS_`, `_QS_`, `_DS_` variants for staging/QA/dev), plus hard-coded backup pin
  `9F6QXwNOD0G8kto+m4qtHO3UGyD2jV7B5evndK7EHTQ=`.
- Root/jailbreak/emulator checks exist (`RootBeer`, `JailMonkey`, `react-native-device-info`
  `isEmulator`), but no evidence they gate the token endpoint.
- Pinning only affects MITM capture of the official app; a direct HTTP/scripted client is not
  affected.
- No `x-qmauth`, `x-assertion`, Play Integrity, Attestation or device-check request headers were
  found in either APK.

---

## 4. Transport, headers, envelopes and polling

### 4.1 Common request headers

Header builder: `52#20689` / `60#24125`. Both build the same set (**Confirmed**).

| Header | Source / condition |
|---|---|
| `countryCode` | `BR` (tokens.countryCode) |
| `x-country-code` | `BR` (tokens.countryCode) |
| `Authorization` | `Bearer <tokens.accessToken>` |
| `idToken` | `<tokens.idToken>` when present |
| `Content-Type` | `application/json` |
| `x-app-uuid` | `tokens.appUuid` when available |
| `x-user-locale` | `tokens.language2` |
| `x-user-agent` | `tokens.userAgent` when available |
| `x-user-id` | `tokens.userId`, only if truthy **and only when the URL lowercased contains `carnet`** |
| `SPIN` | validated SPIN value, only if truthy **and only when the URL contains `carnet`** |
| `vin` | `tokens.vin` when truthy |
| `params` | query params object when supplied |

No `x-android-package-name`, `x-qmauth`, `x-assertion`, Play Integrity or standard `User-Agent`
header is built. Some vehicle lookups use query params (`vin`, `licensePlate`, `countryCode`).

**SPIN header source and 60.6.4 storage fix:** the 60.6.4 builder reads `tokens.carnetPin`
(`60#24125`); `getTokens` reads AsyncStorage `@carnet:spin` into `carnetPin` (`60#8708`). In
52.5.0 `getTokens` read `@carnet:pin` (`52#8176`), even though the validation success path wrote
`@carnet:spin` (`52#29862` / `60#32100`). Thus 60.6.4 restores a validated SPIN from storage on
subsequent `getTokens()` calls; 52.5.0 did not. Do not assume the stored SPIN persists across all
app starts: both startup generators (`52#5115` / `60#5553`) can delete `@carnet:spin` based on
`@carnet:uuid`, `@carnet:sessionId` and `isFirstAccess`. Logout also clears local storage.

### 4.2 Envelope, errors, retries and timeouts

From the Axios-like wrapper in bytecode (not live-verified unless noted):

- Methods: `get → GET`, `post`/`postWithRace → POST`, `put → PUT`, `del → DELETE`.
- Success requires 2xx, otherwise throws `response.data`. If the body is an object, the wrapper
  adds `responseStatus = <HTTP status>` and returns the body directly (not an Axios response).
- **No single uniform envelope:**
  - `v2/core/configuration/country` returns the config object at top level.
  - `v2/core/vehicles/garage` returns a JSON **array**.
  - Most Carnet calls return `{ "data": ... }`.
  - `onlinestatus` returns `{ "status": ... }`.
  - history returns `eventStatus`/`responseOutcome` (or top-level `responseOutcome`).
- Errors reject with `error.response?.data ?? error`. `ERR_CANCELED` is rethrown without retry.
- **401:** refresh, replace `Authorization`/`idToken`, retry original request once.
- **500/504:** retry after 1000 ms while retry count < 3 (GET wrapper).
- **GET timeouts:** per-attempt array `[0, 30000, 30000, 30000, 60000]` ms; non-GET lacks that
  assignment. Async status helper uses its own 35 s race (§4.3).
- **429 handling was not found** in the app (`Retry-After`, backoff and lockout behaviour are
  **Unknown**).
- No WebSocket, MQTT or SSE endpoint was found. Push is Firebase Cloud Messaging
  (`firebase-messaging`, sender `219226264714`), registration at
  `v2/carnet/push/deviceToken/vehicle/{vehicleId}` and `v2/core/messaging/push`.

### 4.3 Async command/status history flow

- Every remote command and status/VHR refresh returns `{ "data": { "correlationId": "<string>" } }`
  (**Inferred** envelope, **Confirmed** reads `response?.data?.correlationId`).
- Follow-up is `GET v2/carnet/history/vehicle/{vehicleId}/correlationId/{correlationId}`.
- `getStatus` (`52#22176` / `60#25632`) is **one GET**, not a polling loop:
  - missing/falsy `correlationId` throws `CORRELATION_ID_MISSING`;
  - `Promise.race([getStatusAsync(correlationId), awaitMiliseconds(35000)])`; timeout rejects
    `'TIMEOUT'`.
- History outcome (`52#22175` / `60#25631`): reads `response.eventStatus.responseOutcome` or
  `response.responseOutcome`:
  - absent/null → resolves `null`;
  - value `0` or `3` → throws the response object;
  - any other value → resolves the response.
  The business meaning of `0`, `3` and other values is **Unknown**; callers must issue any
  additional poll themselves.

---

## 5. Endpoint map, identity and capabilities

All paths are relative to `https://myvw-core-api.itd.vw.com.br/api/` unless noted. Every path below
was observed in bytecode; no endpoint was invented. Where a path is derived from prior notes and
not re-checked in the latest pass, it is marked accordingly.

### 5.1 Auth endpoints (`https://identity.na.vwgroup.io/oidc/`)

| Method | Path | Notes |
|---|---|---|
| GET | `v1/authorize` | Hybrid OIDC authorize; see §3.2. |
| POST | `v1/token` | `authorization_code` or `refresh_token`, Basic client auth, form-encoded. |
| GET | `v1/logout` | `id_token_hint` + state; WebView logout. |
| POST | `v1/revoke` | 60.6.4 only; revokes refresh token with Basic auth. |

### 5.2 Core config, garage and catalog

| Area | Method + path | Response shape observed | Evidence | Notes |
|---|---|---|---|---|
| Country config | `GET v2/core/configuration/country` | top-level object | `52#35963–#35985`; `60#37762` | Top-level keys read: `vehicle`, `modules`, `user`, `telemetry`, `sobConfig`, `carnet`, `metrics`, `dealer`, `favoriteDealer`. |
| Vehicle list | `GET v2/core/vehicles/garage` | JSON **array** of garage items | `52#37729`, `52#41794`, `52#41795` | Used by garage/home; array is not wrapped in `{data}`. Same path in 60. |
| Active vehicle | `PUT v2/core/vehicles/preferredVehicle` | not inspected | prior contract; path in 52/60 strings | Body `{id}` per prior contract. |
| Model catalog | `GET v2/core/vehicles/model`, `/year`, `/version`, `/color` | arrays/objects; exact full shape unknown | `52#45067`, `52#45079` | Onboarding/vehicle selection. |
| User register | `GET/POST v2/core/user` | not deeply inspected | prior 52.5.0 contract | Used during login; exact shapes unknown. |
| Vehicle CRUD/add/edit | `GET/DELETE v2/core/vehicles`, `/millage`, `/renavam`, `/licensePlate`, `/garage/isStolenFlag`, `/nickname`, `/getUnsyncCarnetCars` | not deeply inspected | prior 52.5.0 contract | Vehicle add/edit/remove paths; not required for polling. |
| Carnet user garage | `GET v2/carnet/garage` | `{ data: { user: { userId } } }` read | `52#37170`, `52#37171`, `52#41818`; `60#41486` | Only `data.user.userId` is parsed in inspected `getCarnetUserId`; `getCarnetUserGarage` stores raw response, rest of shape unknown. |
| Carnet user | `GET v2/carnet/user/{email}` | not parsed in inspected path | `52#29477–#29498`; `60#31345–#31358` | `getCarnetUser`; response fields not read in inspected functions. |
| Carnet vehicle by VIN | `GET v2/carnet/vehicles/vin/{VIN}` | `{ data: { vehicles: [ { vin, vehicleId, ... } ] } }` | `52#37178–#37181` | Matches `v.vin.toUpperCase() === VIN.toUpperCase()`, reads `vehicleId`. |
| Association check | `GET v2/carnet/account/enrollment/hasExistingAssociation/{vehicleId}` | `{ data: { associationExists } }` | `52#37179`, `52#37181` | Same feature also has `.../hasExistingAssociation/vehicle/{id}` (`52#30184`); both paths observed. |
| Enrollment status | `GET v2/carnet/account/enrollment/status` | `{ data: { vehicleEnrollmentStatus: [ { vehicle: { vin, ... }, ... } ] } }` | `52#37182–#37184` | Matches `.vehicle.vin` against current VIN; other fields unknown. |
| Enrollment reg code | `GET/POST v2/carnet/account/enrollment/regCode/vin/{VIN}` | not deeply inspected | prior 52.5.0 contract | 8-digit VW Play Connect pairing code path; not required for polling. |

**`GET v2/core/vehicles/garage` item fields (Confirmed reads):** parsed as JSON array
(`#41794`), e.g. `.filter(item => !item.active)`. Keys read in garage/vehicle UI code:

| Field | Type | Meaning / notes |
|---|---|---|
| `id` | string | Core vehicle id (not the Carnet `vehicleId`). |
| `active` | boolean | Currently selected vehicle. |
| `vin` | string | VIN (uppercased for Carnet matching). |
| `vehicleModel` | string | Commercial model name (e.g. Nivus, T-Cross, Golf, Saveiro, ID.4, Tiguan, Gol). |
| `vehicleVersionName` | string | Trim/version display name. |
| `vehicleVersionYear` | number/string | Model year. |
| `vehicleVersionColor` | string | Color name. |
| `vehicleVersionCode` | string | Version code. |
| `vehicleVersionEdition` | string | Edition label if present. |
| `vehicleVersionId` | number/string | Version identifier. |
| `licensePlate` | string | Plate. |
| `renavam` | string | Brazilian Renavam. |
| `licenseDate` | string | Date string; format not validated by app. |
| `orderProvisionDate` | string | Order/provision date. |
| `millage` | number/string | **Upstream spelling has double `l` (`millage`).** |
| `mediaId` | number/string | Media/image id. |
| `nickname` | string | User nickname. |
| `hasCognitive` | boolean | Enables Watson/assistant UI (`modules.watson && vehicle.hasCognitive`). |
| `isStolenFlag` | boolean/string | Read in garage card component (`52#46250`); also surfaced via Carnet `stolenFlag`. |

Garage items may carry additional fields; these are the ones with observed reads.

**Model/version/color catalog reads (`52#45067`, `52#45079`):**

| Endpoint | Fields directly read | Confidence |
|---|---|---|
| `GET v2/core/vehicles/model` | `.model`, `.modelName`, `.mediaId` | Path/fields confirmed; full envelope unknown/inferred. |
| `GET v2/core/vehicles/year` | `.year` | Path/field confirmed; shape inferred. |
| `GET v2/core/vehicles/version` | `name`, `versionId`, `isElectric`, `hasCarnet`, `orderProvisionDate` | Confirmed reads; object may include more fields. |
| `GET v2/core/vehicles/color` | `color`, `colorCode`, `colorMediaId` | Confirmed reads; full shape inferred. |

`52#45067` default object uses `isElectric: false`, `hasCarnet: false`. There is **no** `fuelType`,
`energyType`, `powertrainType` or fuel enum in these endpoints. `fuelType` strings occur only in
local insurance-form constants; `engineType` occurs only in `config.sobConfig` (service-package
revision lookup, not powertrain gating). `sobConfig.isElectricWithoutDsp` is an electric
fallback/variant marker read alongside `config.vehicle.isElectric`; exact `Dsp` semantics are
unknown.

### 5.3 Carnet status, VHR and telemetry-adjacent endpoints

| Area | Method + path | Response shape observed | Evidence | Notes |
|---|---|---|---|---|
| Vehicle status | `GET v2/carnet/vehiclesStatus/vehicle/{vehicleId}` | `{ data: { ...status fields... } }` merged into `config.carnet.vehicleStatusData` | `52#22185–#22187`; `60#25641–#25642` | `Object.assign` merge; see §6.1. |
| Status refresh | `POST v2/carnet/vehiclesStatus/vehicle/{vehicleId}/refresh` | `{ data: { correlationId } }` | `52#22194–#22195`; `60#25650` | No body; poll history by `correlationId`. |
| Online status | `GET v2/carnet/vehiclesStatus/onlinestatus/vehicle/{vehicleId}` | `{ status: string }`; compared exactly to `"device.connected"` | `52#22188–#22189`; `60#25644` | Sets `carnetOnlineStatus` boolean. Only `device.connected` literal observed. |
| Latest location | `GET v2/carnet/vehiclesStatus/latestLocation/vehicle/{vehicleId}` | `{ data: { eventTimeStamp, ... } }` | `52#29408–#29409`, `52#29419`; `60#31286` | Only `data.eventTimeStamp` is directly read; coordinate key names unobserved. |
| Command history | `GET v2/carnet/history/vehicle/{vehicleId}/correlationId/{correlationId}` | `{ eventStatus: { responseOutcome }, ... }` | `52#22174–#22175`; `60#25630` | `0`/`3` throw; null/absent returns null; other values return response. |
| Vehicle health (VHR) | `GET v2/carnet/vhs/vehicle/{vehicleId}` | `vehicleHealthData`; shape not deeply inspected | `52#22164`; `60#25620` | Health report. |
| VHR refresh | `POST v2/carnet/vhs/vehicle/{vehicleId}/refresh` | expects `data.correlationId` | `52#22166`, `52#22167`; `60#25622` | Same history polling shape. |
| VHR email | `POST v2/carnet/vhs/vehicle/{vehicleId}/email` | not inspected | `52#22165`; `60#25621` | Sends VHR by email. |
| VHR prefs | `GET/PUT v2/carnet/custpref/user/{userId}/vehicle/{vehicleId}/VHR` | not inspected | prior 52.5.0 contract | VHR notification prefs. |
| Trip stats | `GET v2/carnet/remotetripstats/vehicle/{vehicleId}?startDate=...&endDate=...&type=monthly` | not inspected | path in both bundles | Trip statistics. |
| Alerts | `GET/POST/PUT/PATCH/DELETE v2/carnet/alert/vehicle/{vehicleId}[/{id}]` (also `PATCH .../activate`, `.../summary`) | not inspected | path in both bundles | Alert CRUD; body not part of command contract. |
| Event logging | `v2/carnet/event` | not inspected | path string in both | Not traced as remote command contract. |
| Message center | `GET v2/carnet/messagecenter/vehicle/{vehicleId}` | not inspected | prior 52.5.0 contract | Message center. |
| Push token | `POST/DELETE v2/carnet/push/deviceToken/vehicle/{vehicleId}` | not inspected | prior 52.5.0 contract | Register/remove FCM token. |

`vehicleId` in all Carnet paths is `config.carnet.vehicle.vehicleId` (or the vehicle id found in a
Carnet payload), **not** the core garage `id`. VIN is used for enrollment and some core endpoints.

### 5.4 Remote command endpoints

Only four remote-command endpoints exist in 52.5.0 and 60.6.4. See §7 for exact bodies and §8 for
SPIN/pairing.

| Command | Method + path | Body | Capability gate | Evidence |
|---|---|---|---|---|
| Lock / unlock | `PUT v2/carnet/remote/lockunlock/vehicle/{vehicleId}` | `{"lock": true \| false}` | `carnet.privileges.lockAndUnlockALL.capabilityStatus === 'AVAILABLE'` | `52#22196`, `52#24443`; `60#25652`, `60#26178` |
| Honk / flash | `PUT v2/carnet/remote/honkflash/vehicle/{vehicleId}` | `{"horn": true, "lights": true}` (honk+flash) or `{"horn": false, "lights": true}` (flash) | `carnet.privileges.honkAndFlashALL.capabilityStatus === 'AVAILABLE'` | `52#22198`, `52#24499`, `52#24443`; `60#25654`, `60#26234`, `60#26178` |
| Engine start | `POST v2/carnet/remote/engine/start/vehicle/{vehicleId}` | `{timestamp, pairingId, privateKey}` (see §7.3) | `carnet.privileges.remoteStartALL.capabilityStatus === 'AVAILABLE'` | `52#22202`, `52#29457`, `52#24443`; `60#25658`, `60#31325`, `60#26178` |
| Engine stop | `POST v2/carnet/remote/engine/stop/vehicle/{vehicleId}` | No body | `carnet.privileges.remoteStartALL.capabilityStatus === 'AVAILABLE'` | `52#22205`, `52#24443`; `60#25661`, `60#26178` |

**Not found in either APK:** charging start/stop, charging schedule, climate/HVAC/preconditioning,
window/trunk/hood remote commands, and any privilege keys other than `lockAndUnlockALL`,
`honkAndFlashALL` and `remoteStartALL`. `NOTIFY_CLIMATE_STRT_STOP` exists only as a
notification-preference string, not a command API. `hasRemoteStartAvailable` is derived from
`remoteStartALL`.

### 5.5 SPIN endpoints

`useSpin` is `52#29474` / `60#31342`. All paths use the numeric/string **`userId` from
`getTokens().userId`** (stored in `@carnet:user_id`), **not the e-mail address**. Earlier draft
notes that used `{email}` for these calls were wrong.

| Function | Method + path | Body / notes | 52.5.0 / 60.6.4 IDs |
|---|---|---|---|
| `getSpinStatus` | `GET v2/carnet/user/{userId}/spin/status` | No body | `52#29482` / `60#31350` |
| `createSpin` | `POST v2/carnet/user/{userId}/spin` | `{"spin":"<value>"}` | `52#29486` / `60#31354` |
| `updateSpin` | `PUT v2/carnet/user/{userId}/spin` | `{"spin":"<current>","newSpin":"<new>","reenterNewSpin":"<repeat>"}` | `52#29490` / `60#31358` |
| `deleteSpin` | `DELETE v2/carnet/user/{userId}/spin` | No body (`del`) | `52#29494` / `60#31362` |
| `validateSpin` / check | `POST v2/carnet/user/{userId}/check` | `{"spin":"<value>"}` | `52#29498` / `60#31366` |
| `sendSpinOtpTrigger` | `POST v2/carnet/user/{userId}/spin/otp/trigger` | No body | `52#29502` / `60#31370` |
| `sendSpinOtp` | `POST v2/carnet/user/{userId}/spin/otp` | `{"otp":"<code>","spin":"<value>"}` | `52#29506` / `60#31374` |

Paths/bodies are byte-for-byte identical between 52.5.0 and 60.6.4; all use the common Carnet
headers.

### 5.6 Pairing / device key provisioning endpoints

`usePairing` is `52#24554` / `60#26289`; call sites `52#24574`, `52#24557`, `52#24576`,
`52#24577` and `60#26309`, `60#26292`, `60#26311`, `60#26312`.

| Action | Method + path | Body / expected response |
|---|---|---|
| Create pairing request | `POST v2/carnet/pair/vehicle/{vehicleId}/pairingProcess` | `{"mobileAppId":"<tokens.appUuid>","phoneName":"<nickname>","phoneNumber":"<digits-only>","mobileAppPublicKey":"<PEM string>","vin":"<vin>"}`; success response `data.pairingId` saved to `@<VIN>:pairingId`. |
| List pairings | `GET v2/carnet/pair/vehicle/{vehicleId}` | expected `{data:{pairings:[...]}}`; items have `mobileAppId`, `pairingId`, `pairingStatus`; app marks `isThisDevice` if `mobileAppId === appUuid && pairingId === local @<VIN>:pairingId`. |
| Delete one | `DELETE v2/carnet/pair/vehicle/{vehicleId}/pairingRequests/{id}` | No body. |
| Delete all | `DELETE v2/carnet/pair/vehicle/{vehicleId}/pairingRequests/` | Trailing slash; no body. |

`DevicePairingForm` (`52#29676` / `60#31895`, closure `52#29681` / `60#31900`) strips non-digits
from `phoneNumber` and sends `mobileAppPublicKey: String(keypair.publicKey)`. Pairing status UI
mapping (`52#29741` and 60 equivalent): numeric `pairingStatus` `4` → paired, `3` → pending,
`1` → pendingExclude, anything else → pairedFail. The UI text says pairing/exclusion must be
confirmed on the vehicle panel (`"Confirme pareamento no painel do veículo"`). Successfully
registering an externally generated key through this endpoint is **blocked on live
verification** (§11).

### 5.7 Catalog of other verification/data paths

These are observed in bytecode/strings but their exact methods/bodies were not all traced to a
request contract. They are listed to bound the API surface, not to claim a contract.

- 60.6.4 terms/sales: `v2/core/termofuse/static_term`, `/v2/onlinesales/term`,
  `/v2/onlinesales/term/ge/`, `/v2/onlinesales/term/pps/`.
- 60.6.4 Otto/voice/assistant: `/api/v1/data/feedback`, `/api/v1/data/otto/process`,
  `/api/v1/data/text-to-speech`, `/api/v1/users/me/memories`,
  `/api/v1/users/me/preferences/import`.
- 60.6.4 insurance/surveys/loyalty/pay/badges/splash: `v1/core/evaluations`,
  `v1/core/evaluations/topics`, `v1/core/insurance*`, `v1/core/surveys*`,
  `v1/core/vwpay/client/plans/docPersonal/`, `v2/core/loyalty*`, `v2/core/splash/content`,
  `v3/badges`; removed in 60: `v1/badges*`,
  `v2/core/vwservice/questionarioAssistencia/existeArvoreDecisao/`, `titular`, `segurado`.
- None of these is an additional car remote-command endpoint.

---

## 6. Vehicle identity, capability formulas, status and telemetry

### 6.1 Status response → `config.carnet.vehicleStatusData`

`GET v2/carnet/vehiclesStatus/vehicle/{vehicleId}` is expected as `{ data: { ... } }`; the app
`Object.assign`s `data` into `config.carnet.vehicleStatusData` (`52#22186`/`52#22187`). The
`.../refresh` endpoint only triggers a new remote status and returns `data.correlationId`.

| Path in `vehicleStatusData` | Type / values observed | Meaning / UI use | Evidence |
|---|---|---|---|
| `lockStatus` | string: `LOCKED` \| `UNLOCKED` | Lock state (exact compare). | `52#24443`; `60#26178` |
| `exteriorStatus.doorStatus.frontLeft` | string: `OPEN` \| `CLOSED` | Door; UI treats `!== 'CLOSED'` as open. | `52#24443`/`52#27397`; `60#26178` |
| `exteriorStatus.doorStatus.frontRight` | same | | same |
| `exteriorStatus.doorStatus.rearLeft` | same | | same |
| `exteriorStatus.doorStatus.rearRight` | same | | same |
| `exteriorStatus.doorStatus.trunk` | same | | same |
| `exteriorStatus.doorStatus.hood` | same | | same |
| `exteriorStatus.windowStatus.frontLeft` | string: `OPEN` \| `CLOSED` | Window. | `52#27397`/`52#27402`; `60#26178` |
| `exteriorStatus.windowStatus.frontRight` | same | | same |
| `exteriorStatus.windowStatus.rearLeft` | same | | same |
| `exteriorStatus.windowStatus.rearRight` | same | | same |
| `exteriorStatus.windowStatus.sunRoof` | `OPEN` \| `CLOSED` \| `UNSUPPORTED` | `UNSUPPORTED` disables sunroof UI (`hasSunRoof = false`). | `52#27402` |
| `lastParkedLocation.latitude` | numeric/string coordinate | Converted via `Number()`. | `52#27397`/`52#29419` |
| `lastParkedLocation.longitude` | numeric/string coordinate | same. | same |
| `lastParkedLocation.timestamp` | timestamp string | Used as `lastParkedDate`/`lastParkedTimestamp`; sample format ISO-8601 `Z`, not validated. | `52#29419` |
| `location.latitude` | numeric/string coordinate | Current/last reported location. | `52#29419` |
| `location.longitude` | numeric/string coordinate | same. | same |
| `location.timestamp` | timestamp string | Fallback location timestamp. | `52#29419` |
| `timestamp` | timestamp string | Status snapshot time. | `52#29419` |
| `currentMileage` | number/string | Mapped by HomeScreen to `odometer`. | `52#37478`; `60#39598` |
| `fuelConsumption` | number/string | Mapped to `fuelConsumption` (assumed km/l). | `52#37478` |
| `powerStatus.fuelPercentRemaining` | number/string (%) | Mapped to `fuelLevel`. | `52#37478`; `60#39598` |
| `powerStatus.cruiseRange` | number/string (km) | Mapped to `vehicleAutonomy`. | `52#37478`; `60#39598` |

**BEV/PHEV caveat (Confirmed absence):** no `batteryLevel`, state-of-charge, charging
status/plug, charging power, electric range, climate/AC state, engine state, tire pressure, or
`fuelType`/`energyType` status keys were found in either 52.5.0 or 60.6.4.
`powerStatus.fuelPercentRemaining` and `powerStatus.cruiseRange` are the only fuel/range-named
status fields; whether a BEV/PHEV server repurposes them for charge/range is **Unknown** and must
not be assumed.

### 6.2 Telemetry: `country_config.telemetry`

Shape: `telemetry = { status: number, data: object|null }`. `status === 1` means active; `status`
0/null or inactive means no data. Fields from `getTelemetryData` `52#18695`, `TelemetryData`
`52#45604` / `60#45245`, `52#19851`/`52#19856` and HomeScreen `52#37478` / `60#39598`.

| Path in `telemetry.data` | Type / units | Notes | Evidence |
|---|---|---|---|
| `odometer` | number/string, km | `Number()`; header label `newHome.header.kilometer`. | `52#18695`/`52#45604` |
| `fuellevel` | number/string, % | `Number()`; label `percentage`. | `52#18695`/`52#45604` |
| `long_fuel_consumption` | number/string, km/l | `Number()`; label `kilometerPerLiter`. | `52#18695`/`52#45604` |
| `bateryvoltage` | number/string, V | **Upstream misspelling** (`bateryvoltage`). `Number()`; feeds 12 V `batteryStatus` with `batteryVoltageLimit: 10` V. | `52#18695`/`52#45604` |
| `max_timestamp_bateryvoltage` | date string | Timestamp companion for 12 V voltage; sample `YYYY-MM-DD HH:MM` (inferred). | `52#18695`/`52#45604` |
| `max_timestamp_long_fuel_consumption` | date string | Freshness window for telemetry connection (`52#19851`, 7 days). | `52#19851`/`52#45604` |
| `max_timestamp_location` | date string | Location freshness; fallback date for travel data. | `52#45604` |
| `max_timestamp_odometer` | date string | Odometer freshness. | `52#45604` |
| `max_timestamp_fuellevel` | date string | Fuel level freshness. | `52#45604` |
| `max_timestamp_ethanolLevel` | date string | Ethanol level freshness. | `52#45604` |
| `max_timestamp_warningids` | date string | Warnings freshness. | `52#45604` |
| `ethanolLevel` | null/string/number | Flex vehicles; null when unavailable. | `52#45604` |
| `altitude` | string/number | Telemetry altitude. | `52#45604` |
| `device_id` | string | Telemetry device id. | `52#45604` |
| `battery_ok` | string `'true'`/`'false'` | Observed string boolean; no coercion in inspected paths. | `52#18695`/`52#45604` |
| `errors` | string `'true'`/`'false'` | Same. | `52#18695`/`52#45604` |
| `latitude` | string/number | `Number()`. | `52#18695`/`52#45604` |
| `longitude` | string/number | `Number()`. | `52#18695`/`52#45604` |
| `fuelsystem_and_location_online` | object\|null | Nested summary: `event_name1` (`fuelsystem_online`), `event_name2` (`location_online`), `short_distance`, `short_time`, `short_fuel_consumption`, `altitude`, `device_id`, `latitude`, `longitude`, `max_timestamp_location`, `max_timestamp_long_fuel_consumption`. | `52#45604`; sample `52#18695` |
| `last_warnings` | array\|null | Objects: `alerta` (`Amarelo` \| `Vermelho`), `device_id`, `warningids`, `title`, `description`, `timestamp` (`YYYY-MM-DD HH:MM` sample). UI filters `Amarelo`/`Vermelho`. | `52#45604` |

Derived helpers in the app (not raw fields):

- `averageConsumption` from `long_fuel_consumption` + its freshness timestamp (`52#19904`,
  `52#45604`).
- `travelDataDetails` from `fuelsystem_and_location_online`; timestamps fall back to
  `max_timestamp_location` / `max_timestamp_long_fuel_consumption`; duration/distance/consumption
  from `short_time`/`short_distance`/`short_fuel_consumption` (`52#19911`, `52#45604`).
- `batteryStatus` = `{ date: max_timestamp_bateryvoltage, batteryVoltage:
  Number(bateryvoltage), batteryVoltageLimit: 10 }` (12 V starter battery, not traction battery).

**BEV/PHEV caveat (Confirmed absence):** no battery SOC/charging/plug/electric-range fields exist
in `telemetry` in either APK. The only battery field is the 12 V starter battery voltage
(`bateryvoltage`); the app's `BatteryStatus` screen is the 12 V battery screen, not HV traction
battery.

### 6.3 Identity fields in `country_config` and `carnet`

`config.vehicle` keys read: `id`, `vin`, `nickname`, `vehicleModel`, `vehicleVersionName`,
`vehicleVersionYear`, `vehicleVersionColor`, `vehicleVersionCode`, `vehicleVersionEdition`,
`vehicleVersionId`, `licensePlate`, `renavam`, `purchaseDate`, `licenseDate`,
`orderProvisionDate`, `millage`, `mediaId`, `hasCognitive`, `hasCarnet`, `isElectric`,
`hasVwPlay`, `favoriteDealer` (object or null; `localization.region` read by `fetchSobConfig`),
and derived `isPills`, `hasWatson`.

`config.carnet` keys read:

| Field | Notes | Evidence |
|---|---|---|
| `carnet.status` | Numeric; `1` means active/enabled in capability gates. | `52#20956`; `60#24401` |
| `carnet.tosStatus` | String; accepted literal `TOS_ACCEPTED`. | same |
| `carnet.associationStatus` | String; verified literal `ASSOCIATION_VERIFIED`. | same |
| `carnet.vehicle.vin` | VIN associated with Carnet. | same |
| `carnet.vehicle.vehicleId` | **ID used in all Carnet status and remote endpoints**, distinct from `config.vehicle.id` and garage `id`. | `#22185`, `#22196–#22205`, `#29408`, `#37178–#37184` |
| `carnet.vehicle.stolenFlag` | `'Y'` indicates stolen (`=== 'Y'`). | `52#20956`; `60#24401` |
| `carnet.roles` | Array of role strings; contains `"SU"` for primary user. | same |
| `carnet.privileges` | Remote-command capabilities (see §6.4). | `52#24443`; `60#26178` |
| `carnet.subscription` | `{ planId, planName, status }` connectivity plan. | `52#20956`; `60#24401` |
| `carnet.dataSubscription` | `{ planId, status }` data plan. | same |
| `carnet.vehicleStatusData` | Hydrated by merging the status endpoint `data`. | `52#22186`/`52#22187` |

`config.modules` observed key set (`52#31974`): `sob`, `bank`, `serial_revision`, `dealer`,
`telemetry`, `warranty_seal`, `problem_button`, `co2_calculator`, `service_seal`, `pills`,
`pending_documents`, `sob_has_price`, `sob_has_time`, `discovery_vin`, `watson`, `vwplay`,
`carnet`, `carnet_layout`, `signdrive`, `faq`, `stand_alone`, `vw_service`, `offers`, `banners`,
`app_rate_ios`, `app_rate_android`, `manual_car_registration`, `zapay`, `vw_club`. These are
boolean-ish feature flags; missing keys should be falsy.

`config.user` includes `email`, `firstName`, `lastName` in fixtures/observed `fetchUserRegister`.

### 6.4 Capability formulas (52.5.0 `#20956` / 60.6.4 `#24401`)

These flags are computed client-side from `modules`, `vehicle` and `carnet`; they are derived
state, not raw API fields. Missing nested properties evaluate falsy/undefined.

| Flag / gate | Formula / condition | Evidence |
|---|---|---|
| `hasVehicleCarnet` | `Boolean(config.carnet && (vehicle.hasCarnet \|\| vehicle.vin))` | `52#20956`; `60#24401` |
| `hasTosAcceptedCarnet` | `carnet.status === 1 && carnet.tosStatus === 'TOS_ACCEPTED'` | same |
| `hasAssociatedCarnet` | `carnet.status === 1 && carnet.associationStatus === 'ASSOCIATION_VERIFIED'` | same |
| `hasConnectivityPlanCarnet` | `Boolean(carnet.subscription && carnet.subscription.planId)` | same |
| `hasConnectivityPlanCarnetActive` | `Boolean(subscription && subscription.status.toLowerCase() === 'active')` | same |
| `hasConnectivityPlanCarnetPending` | Not-active subscription when subscription/plan present; exact formula **Inferred** from negation layout. | same |
| `hasConnectivityPlanVwClubCarnet` | 52: `planName.toLowerCase() === 'vw club'`; 60: normalized `planName` matches `/vw\s*club\|vw\s*otto/i` | same (`60#24401` regex) |
| `hasConnectivityPlanVwClubCarnetActive` | VW Club plan matches and subscription is active (double negation in code). | same |
| `hasRemoteStartAvailable` | `carnet.privileges.remoteStartALL.capabilityStatus === 'AVAILABLE'` | same |
| `hasConnectedCarnet` | `carnet.status === 1 && Object.entries(carnet.vehicleStatusData).length > 0` | same |
| `hasDataPlanCarnet` | `Boolean(carnet.dataSubscription && carnet.dataSubscription.planId)` | same |
| `hasDataPlanCarnetActive` | `Boolean(dataSubscription && dataSubscription.status.toLowerCase() === 'active')` | same |
| `hasDataPlanCarnetPending` | Not-active data subscription when present; exact formula **Inferred**. | same |
| `hasCarnetStolenFlag` | `carnet.vehicle.stolenFlag === 'Y'` | same |
| `isCarnetPrimaryUser` | `Boolean(carnet.roles.find(role => role === 'SU'))` | same |
| `modules.carnet` | Master gate for Carnet UI/capabilities. | same |
| `modules.vwplay && vehicle.hasVwPlay` | Telemetry/VW Play cards; both must be truthy. | `52#36141` |
| `modules.watson && vehicle.hasCognitive` | Watson/assistant visibility. | `52#35966` |
| `modules.telemetry` / `telemetry.status === 1` | Telemetry feature/active; `status` numeric. | `52#36141`, `52#18695`, `52#19856`, `52#45604` |
| `isTelemetryConnected` | Computed in `telemetryContextProps`; requires telemetry config plus VW Play/Carnet context (`hasVwPlay`, Carnet/VIN) and freshness. | `52#19851`/`52#45604` |
| `isTelemetryConnectedAndUpdated` | `isTelemetryConnected` and `max_timestamp_long_fuel_consumption` within last 7 days (`moment().subtract(7,'days')`, `isSameOrAfter`). | `52#19851` |
| `sunRoof` availability | `exteriorStatus.windowStatus.sunRoof === 'UNSUPPORTED'` means no sunroof. | `52#27402` |
| `hasMobilePairing` | Pairing status `=== 4`; exact enum mapping **Inferred** (`PAIRED`), used in ConnectedCar UI. | `52#24570` |
| `hasVwClub` | Derived from subscription planName in config context. | `52#31974` |
| `isElectric` / `hasCarnet` / `hasVwPlay` | Explicit boolean fields in `config.vehicle`; `isElectric` is read by `CardKnowYourElectricCar` `52#37798`, `fetchHomeCards` `52#36141` (`modules.vwplay && vehicle.isElectric`), CO2 gating `52#31976`; still read in 60 (`60#37936`, `60#34691` paths). | `52#36141`/`52#37798`/`52#31976`; `60#37936` |
| `sobConfig.engineType` | Present/read for service-package revision lookup (`getSlotRevision`), not powertrain/capability gating; value set unknown. | `52#11513` |
| `sobConfig.isElectricWithoutDsp` | Electric fallback/variant marker read alongside `vehicle.isElectric`; exact `Dsp` semantics unknown; absent/null falsy. | `52#36147`, `52#37478`, `52#45606`; `60#37942`/`60#40932` paths |
| 60.6.4 Otto permissions | `permissionConfigDefault`, `hasVehicleAccess`, `availableCarCommands` (hardcoded `LOCK_DOOR`, `UNLOCK_DOOR`, `HONK_AND_FLASH`) are app/voice permission state, not API capability flags. | `60#38595`, `60#40654`, `60#49183`, `60#49317` |

### 6.5 Remote command privileges

`carnet.privileges` observed only has three keys, each with a `capabilityStatus` string
(`AVAILABLE` / `UNAVAILABLE` observed; exact full enum unknown):

| Privilege key | Used for | Evidence |
|---|---|---|
| `lockAndUnlockALL` | Lock/unlock availability | `52#24443`; `60#26178` |
| `honkAndFlashALL` | Honk/flash availability | same |
| `remoteStartALL` | Engine start/stop availability (`hasRemoteStartAvailable`) | `52#20956`, `52#24443`; `60#24401`, `60#26178` |

No other privilege keys were found in the inspected bundles.

### 6.6 Powertrain and BEV/PHEV caveat

- The **only powertrain discriminator directly read by the app** is the boolean
  `config.vehicle.isElectric` (plus `sobConfig.isElectricWithoutDsp` and model/year display
  strings). There is no fuel/powertrain enum: `fuelType` does not appear in vehicle API parsing;
  `engineType` exists only in `sobConfig` for service-package revision.
- Neither APK parses traction battery SOC, charging status/plug, charging power, electric range,
  climate/AC state, engine state, tire pressure, or charging schedules. Only 12 V starter battery
  voltage (`bateryvoltage`) is present.
- **How ID.4/BEV or Tiguan eHybrid/PHEV payloads are represented upstream is Unknown.** Do not
  assume `powerStatus.fuelPercentRemaining` or `cruiseRange` are repurposed for charge/range.
- **`isElectric` semantics for PHEV are Unknown.** Fixtures choose `isElectric: false` for the
  Tiguan eHybrid as a scenario choice, not a finding.
- The integration includes tolerant, **speculative** future-facing EV aliases (e.g. `soc`,
  `batteryLevel`, `charging`, `pluggedIn`, `electricRange`, `chargePower`) and heuristic
  powertrain detection (`isElectric` plus model/version markers), all tri-state and clearly
  marked as unverified. The `_speculative_ev_extension` block in EV fixtures is **entirely
  constructed and non-upstream**; see §10.

---

## 7. Remote command contracts

All four commands return `{ "data": { "correlationId": "<string>" } }` (expected envelope
**Inferred**; `data.correlationId` read is **Confirmed**) and immediately invoke the one-shot
history lookup in §4.3. The app sends the common Carnet headers (§4.1) including `x-user-id` and
`SPIN` when available.

### 7.1 Lock / unlock

```http
PUT https://myvw-core-api.itd.vw.com.br/api/v2/carnet/remote/lockunlock/vehicle/{vehicleId}
Content-Type: application/json

{"lock": true}
```

- `lock: true` = **LOCK_DOOR**; `lock: false` = **UNLOCK_DOOR** (confirmed by `60#49317` and the
  request builders `52#22196` / `60#25652`).
- Capability gate: `carnet.privileges.lockAndUnlockALL.capabilityStatus === 'AVAILABLE'`.
- `onLockUnlock` does not call `validateSpin`; SPIN header is attached globally if available.
  Server-side SPIN enforcement is **Unknown**.
- 52.5.0 and 60.6.4 are identical.

### 7.2 Honk / flash

```http
PUT https://myvw-core-api.itd.vw.com.br/api/v2/carnet/remote/honkflash/vehicle/{vehicleId}
Content-Type: application/json
```

**Exact body fields are `horn` and `lights` (not `honk`/`flash`)** — confirmed in `52#24499` and
`60#26234` (`NewObjectWithBuffer` literals):

| UI action | JSON body |
|---|---|
| Honk (app's `'honk'` action; horn + lights) | `{"horn":true,"lights":true}` |
| Flash only (fallback when action is not `'honk'`) | `{"horn":false,"lights":true}` |

The UI modal's local state object `{flash, honk, selected}` (e.g. `60#26236`) must **not** be sent
to the API. There is no local `validateSpin` inside `onHonkAndFlash` (`52#22198` / `60#25654`);
the caller-provided body is sent unchanged and the global header builder attaches `SPIN` if
present. Whether the server rejects the call without a `SPIN` header is **Unknown**.

60.6.4 caller wrapper `#50771` → `#50772` sends the passed object unmodified to the same path. A
local command executor (`60#49317`) maps `HONK_AND_FLASH` to `{horn: true, lights: true}`.

### 7.3 Engine start

```http
POST https://myvw-core-api.itd.vw.com.br/api/v2/carnet/remote/engine/start/vehicle/{vehicleId}
Content-Type: application/json
```

Body shape confirmed by `52#29457` and `60#31325` (identical bytecode):

```json
{
  "timestamp": {
    "remoteStartButtonSelect": 1730000000,
    "firstSPINDigitEntry": 1730000005,
    "lastSPINDigitEntry": 1730000012
  },
  "pairingId": "string-from-server-or-empty",
  "privateKey": "-----BEGIN PRIVATE KEY-----\n...PEM...\n-----END PRIVATE KEY-----"
}
```

Details:

- `timestamp` is assembled with `Object.assign({remoteStartButtonSelect: <state>},
  {firstSPINDigitEntry, lastSPINDigitEntry})`.
- `remoteStartButtonSelect` is initialized in `TurnOnCar` as
  `Math.round(new Date().getTime() / 1000)` (`52#29448`; same at `60#31316`) — **numeric epoch
  seconds**, not milliseconds or strings.
- `firstSPINDigitEntry` and `lastSPINDigitEntry` initialize to `0` (number) in component state
  (`52#29448` / `60#31316`); when the PIN input reaches length 1 or 4 the app sets the
  corresponding property to `Math.round(Date.now() / 1000)` (`52#29467`/`52#29468`; 60
  equivalents). Therefore all three are numeric epoch seconds (or `0` if not entered).
- `pairingId` and `privateKey` come from `await generateKeyPair()` (`52#24579` / `60#26314`):
  - reads AsyncStorage keys `@<VIN>:privateKey`, `@<VIN>:publicKey`, `@<VIN>:pairingId`;
  - if no keypair exists, generates one with `createECDH('prime256v1')` + `generateKeys()` and
    stores PEM strings under `@<VIN>:privateKey` and `@<VIN>:publicKey`;
  - `toPEM` emits **PKCS#8** for the private key and **SPKI** for the public key (ASN.1
    `pkcs8`/`spki` helpers in the bundle);
  - `pairingId` defaults to empty string if storage is missing/empty; it is populated from the
    pairing request response (§5.6).
- Before building/sending the start request, `TurnOnCar` calls `validateSpin(pin)`:
  `POST v2/carnet/user/{userId}/check` with `{"spin":"<pin>"}` (`52#29448`/`52#29455`;
  `60#31316`/`60#31323`). On success it stores the PIN under `@carnet:spin` and calls context
  `setSpin(pin)` (`52#29862`; `60#32100`); only then does it call `onTurnOn(payload)`.
- Headers are the standard Carnet headers; no separate pairing/certificate HTTP headers were
  found.

**Live blocker:** the payload can be built exactly, but a successful start requires a
server-recognized `pairingId` tied to the private key, and the server/vehicle must accept the
pairing. Whether an externally generated P-256 key and pairing request are accepted, and whether
vehicle-panel confirmation is required, is **Unknown** (§11).

### 7.4 Engine stop

```http
POST https://myvw-core-api.itd.vw.com.br/api/v2/carnet/remote/engine/stop/vehicle/{vehicleId}
```

- **No request body** (`52#22205` / `60#25661`); function signature has no body payload.
- Same correlation-id flow; no local `validateSpin` or key generation in the API function.
- Gated by `carnet.privileges.remoteStartALL.capabilityStatus === 'AVAILABLE'` via
  `hasRemoteStartAvailable`.
- 52.5.0 and 60.6.4 identical.
- Whether the server requires SPIN/pairing for stop, and whether stop succeeds for a car started
  outside the app, is **Unknown**.

### 7.5 60.6.4 local command executor

`60#49309` adds `useCommandExecutor` exposing `executeRemoteCommand`; `executeCommand`
(`60#49314`/`60#49315`) runs `_executeCommand` (`60#49317`). It is not a new HTTP endpoint:

```text
if command === 'LOCK_DOOR'       -> onLockUnlock(true)     # {lock: true}
if command === 'UNLOCK_DOOR'     -> onLockUnlock(false)    # {lock: false}
if command === 'HONK_AND_FLASH'  -> onHonkAndFlash({horn: true, lights: true})
else                             -> throw Error('UNKNOWN_COMMAND')
```

It tracks `{command, isError, isLoading, executed}` and a `linkName: 'SPIN_OK'`; no engine
start/stop commands are mapped. It uses `useRemoteAccess` (`60#49309`). The source of the command
object (Otto/chat) is not required for direct API use.

---

## 8. SPIN flow

### 8.1 SPIN status response and lockout handling

The app reads `response.data` (**Confirmed** field names; exact enum semantics **Unknown**):

```json
{
  "data": {
    "spinStatus": "NONE | SPIN_AVAILABLE | SPIN_NOT_AVAILABLE | LOCKED | DEFINED",
    "remainingTries": 0,
    "spinLockedWaitingTimeInSeconds": 0
  }
}
```

- `52#29857` (`60#32093`): if `data.spinStatus === 'LOCKED'`, reads `data.remainingTries` and
  `data.spinLockedWaitingTimeInSeconds` (missing waiting time defaults to `0`); if
  `data.spinStatus === 'DEFINED'` and `data.remainingTries > 3`, updates `remainingTries`.
- `52#29863` (`60#32101`): on error, parses `response.data.body` as JSON when present, checks
  `error.errorCode === 'SPIN_LOCKED'`, then reads
  `error.securityPinValidationFailure.spinLockedWaitingTimeInSeconds` (default `0`).
- `52#29862` (`60#32100`): after successful `/check` validation:
  `setSpin(pin)` and `AsyncStorage.setItem('@carnet:spin', pin)`.
- `52#29910` (`60#32143`): on a `SPIN_AVAILABLE`/creation success path it also calls
  `setSpin(pin)` and writes `@carnet:spin`; navigation moves to
  `MiniAppCarnet__ConnectedCarPhone` or security/PIN screens as appropriate.
- `spinStatus` UI variants seen: `NONE`, `SPIN_AVAILABLE`, `SPIN_NOT_AVAILABLE`, `DEFINED`,
  `LOCKED`. `SPIN_OK` and `SPIN_TENTATIVE` also appear in route/message contexts in 60.6.4; their
  server semantics are **Unknown**.

### 8.2 When SPIN is validated or sent

- **Engine start:** explicit `POST v2/carnet/user/{userId}/check` before building/sending the
  start payload (§7.3).
- **Honk/flash, lock/unlock, engine stop:** `useRemoteAccess` functions do not call
  `validateSpin`; they rely on the global header builder attaching `SPIN` when a validated spin
  is available in `connectedCar.spin` (52.5.0) / `tokens.carnetPin` (60.6.4). Whether the server
  enforces this per endpoint is **Unknown**.
- Other security/PIN UI flows also call the same `validateSpin` context function; that is UI
  flow, not an API-level guarantee.
- **Storage lifetime:** 60.6.4's `@carnet:spin` read fix (§4.1) lets validated SPIN survive
  subsequent `getTokens()` calls, but startup can delete `@carnet:spin` based on
  `@carnet:uuid`, `@carnet:sessionId` and `isFirstAccess`. Logout clears client storage.

### 8.3 Pairing prerequisites

Pairing endpoints/body are documented in §5.6. The HTTP contract is fully known; successful
pairing for a third-party implementation is **Unknown**: the app/vehicle likely requires a
server/vehicle-side confirmation or existing pairing permission, and acceptance of externally
generated P-256 keys cannot be verified from the APK. Do not claim that sending `pairingProcess`
alone registers a usable remote-start key.

---

## 9. 60.6.4 delta vs 52.5.0

**Bottom line:** 60.6.4 adds assistant/Otto voice and in-car panel features, remote-config
controls, token revocation and a SPIN storage-read fix, but **no new BEV/PHEV charging or climate
endpoints and no new polled vehicle/telemetry/status fields** were found. Core identity,
capability, status, telemetry and remote command shapes are unchanged.

| Change in 60.6.4 | Detail | Evidence |
|---|---|---|
| Token revocation | New `POST /oidc/v1/revoke` on logout (`token_type_hint=refresh_token`). | `60#8736`, `60#41139` |
| Callback scheme interception | Intercepts both `myvw://` and `my.volkswagen.app.scheme` on all platforms (Android-only guard removed). | `60#38314` |
| Biometric screen | Local post-login `UserBiometricsScreen` (`60#46346`), `BiometricProvider` (`60#39363`), `useBiometricAuth` (`60#39377`), `@useBiometric`/`hasShownBiometricScreen`; no remote biometric endpoint. | `60#38296`, `60#38305` |
| SPIN storage fix | `getTokens` reads `@carnet:spin` into `carnetPin` (52.5.0 read `@carnet:pin`). | `60#8708` vs `52#8176` |
| Local command executor | `useCommandExecutor` maps `LOCK_DOOR`/`UNLOCK_DOOR`/`HONK_AND_FLASH` to existing endpoints. | `60#49309`, `60#49317` |
| Config pass-through | `processConfig` passes `carnet`, `telemetry`, `hasConnectedCarnet`, `vehicleModel`, `vehicleVersionYear` into state. | `60#38019` |
| VW Club detection | Plan name normalized and matched against `/vw\s*club\|vw\s*otto/i` (covers Otto plan). | `60#24401` |
| Otto/assistant remote config | `allowedVehicleModels` defaults to `['Tera']` (remote-config override); `isVehicleModelAllowed` checks membership. | `60#38595`, `60#38624` |
| Manufacturing-year gate | `isVehicleManufacturingYearIncompatible`: parses 4-digit year; `BR` returns true when year `< 2020`; `AR` when `< 2016`; other countries false. Used for Otto/assistant eligibility, not Carnet status/commands. | `60#41594`, `60#41597` |
| Jetta/Vento info modal | `isJetta` = `vehicleModel` contains `Jetta` or `Vento`; changes ConnectedCar info modal text. | `60#26178`, `60#29255` |
| In-car panel / voice permissions | `permissionConfigDefault`, `hasVehicleAccess`, `availableCarCommands` (`LOCK_DOOR`, `UNLOCK_DOOR`, `HONK_AND_FLASH`). App-side permissions, not Carnet privileges. | `60#38595`, `60#40654`, `60#49183`, `60#49317` |
| New terms/sales paths | `v2/core/termofuse/static_term`, `/v2/onlinesales/term*` strings. | `60#39551` / strings |
| New non-command paths | Otto/voice/assistant, insurance, surveys, loyalty, pay, badges, splash paths; see §5.7. | 60 strings |
| Incidental identity strings | `vehicleVersionColorId` only in AutoInsurance form; `engineId` only in speech/speaker-verification bridge; not vehicle identity API fields. | 60 bundle strings |
| Unchanged | Status/telemetry fields (same typo `bateryvoltage`, same 7-day freshness), four remote endpoints/gating, capability formulas except VW Club regex. | `60#25641`, `60#45245`, `60#39598`, `60#25652–#25661` |

---

## 10. Fixtures and provenance

Location: `tests/fixtures/vehicle_models/`. All files are synthetic combined capture envelopes
(not a single real HTTP response):

```json
{
  "garage_item": {},
  "country_config": {},
  "carnet_status": {"data": {}},
  "carnet_online": {"status": "device.connected"},
  "carnet_latest_location": {"data": {"eventTimeStamp": "..."}},
  "carnet_refresh": {"data": {"correlationId": "..."}},
  "carnet_history": {"eventStatus": {"responseOutcome": 1}}
}
```

`country_config.carnet.vehicleStatusData` duplicates `carnet_status.data` to represent the app's
`Object.assign` merge; that duplication is a fixture convenience. Legacy fixture uses `null` for
unsupported Carnet payloads.

| Fixture | Coverage intent | Gate/state variations |
|---|---|---|
| `nivus_flex_2025.json` | Nivus ICE/flex, full telemetry + Carnet | All three privileges AVAILABLE; `isElectric:false`; sunroof CLOSED; telemetry active; `ethanolLevel` present. |
| `tcross_tsi_suv_2024.json` | T-Cross TSI SUV | `remoteStartALL` UNAVAILABLE; other commands AVAILABLE; `ethanolLevel:null`; telemetry active. |
| `golf_gti_2023.json` | Golf GTI performance ICE | `sunRoof:"UNSUPPORTED"`; all privileges AVAILABLE; unlocked with trunk open; telemetry active. |
| `saveiro_pickup_2024.json` | Saveiro pickup, sparse connected services | `hasVwPlay:false`, `modules.vwplay:false`, `telemetry:{status:0,data:null}`, no data plan (`planId:null`, `status:"inactive"`), `remoteStartALL` UNAVAILABLE, `hasCognitive:false`. |
| `id4_bev_2025.json` | ID.4 BEV | `isElectric:true`, `sobConfig.isElectricWithoutDsp:true`, `sobConfig.engineType:"ELECTRIC"` (constructed); telemetry inactive; no fuel `powerStatus` fields; evidenced status fields retained; `_speculative_ev_extension` placeholders. |
| `tiguan_ehybrid_phev_2025.json` | Tiguan eHybrid PHEV | `isElectric:false` (chosen; PHEV semantics unknown), `sobConfig.engineType:"1.4 TSI e-Hybrid"` (constructed); shared ICE telemetry/status shape; `_speculative_ev_extension` placeholders. |
| `legacy_sparse_model.json` | Legacy/sparse Gol 2019 | `modules.carnet/vwplay/watson/telemetry:false`, `vehicle.hasCarnet/hasVwPlay/hasCognitive:false`, `carnet:null`, `telemetry:{status:0,data:null}`, all Carnet envelopes `null`. Year 2019 also triggers the 60.6.4 BR manufacturing-year gate. |

**Evidenced vs constructed:**

- **Confirmed keys/paths** are listed in §5–§6: garage item fields, `country_config` top-level,
  vehicle/módules/carnet/telemetry/sobConfig keys, status fields, `online.status` exact
  `device.connected`, `latestLocation.data.eventTimeStamp` (only this key included because other
  coordinate keys are unobserved), `refresh.data.correlationId`, history
  `eventStatus.responseOutcome`.
- **Exact literals** observed: `LOCKED`/`UNLOCKED`, `OPEN`/`CLOSED`, `UNSUPPORTED`, `TOS_ACCEPTED`,
  `ASSOCIATION_VERIFIED`, `AVAILABLE`/`UNAVAILABLE`, `"Y"`, `"SU"`, `"VW Club"`/`"active"`,
  `"Amarelo"`/`"Vermelho"`, `"device.connected"`.
- **Constructed (not evidence of any real vehicle):** all concrete VINs, vehicle ids, Carnet
  `vehicleId`s, plates, Renavam numbers, media/version ids, dates, mileage, coordinates, plan ids,
  correlation ids, warning text and telemetry numbers; all model/year scenarios; module booleans,
  `hasCarnet`/`isElectric`/`hasCognitive`/`hasVwPlay`, privilege statuses per fixture,
  `subscription.status:"inactive"`, `dataSubscription.planId:null`, `telemetry:{status:0,data:null}`;
  `sobConfig.engineType` strings and `isElectricWithoutDsp` values; status numeric values;
  `responseOutcome:1` (non-error scenario; only 0/3 throwing and null are confirmed); timestamp
  values; duplicate `vehicleStatusData`; legacy `carnet:null`.
- **`_speculative_ev_extension`** in `id4_bev_2025.json` and `tiguan_ehybrid_phev_2025.json` is
  **entirely constructed and explicitly non-upstream**. No EV SOC, charging status/plug, electric
  range, charging command or preconditioning endpoint/field exists in either APK. It is separated
  from the evidenced payload deliberately so no consumer mistakes it for upstream data; tests must
  not treat those keys as confirmed API fields.

---

## 11. Implementation vs unverified

The shared client library (`custom_components/ha_meu_vw/vwlib`, vendored into the optional add-on)
implements what can be built from the static contract above; the repository intentionally does not
fabricate endpoints or fake live success.

**Live verification 2026-12-22 (owner account, secrets not recorded):** interactive login
succeeded end-to-end after resolving the live password page (`loginAuthenticate` template,
client-rendered with no HTML form, relative `postAction: "login/authenticate"` while on
`/login/authenticate?relayState=...`; naive `urljoin` produced `/login/login/authenticate` → HTTP
400 `generalErrorBranded`). Token exchange and refresh succeeded; `GET v2/core/vehicles/garage`
returned one vehicle and `get_telemetry` produced status-derived odometer/fuel/range/lock/online
fields (telemetry inactive on that account). A read-only endpoint sweep on the same day captured
the live shapes of status (`doorLockStatus`, `lightStatus`, `clampState`, `instrumentCluserTime`,
`powerStatus`, `fuelConsumption`), `latestLocation` (nested `location`, `headingDirection`, epoch-ms
`eventTimeStamp`), `onlinestatus` (`time`, `statusCode`), embedded `vehicleHealthData` (VHS),
`sobConfig` service/warranty/history, vehicle manufacturing details, privileges/features, and found
that SPIN calls require the Carnet UUID `userId` (not the numeric core userId). Details:
[`LIVE-ENDPOINT-SWEEP.md`](LIVE-ENDPOINT-SWEEP.md). Still unverified live: OTP/MFA/CAPTCHA pages,
remote lock/honk/engine commands and SPIN/pairing acceptance, BEV/PHEV fields and other models,
alert/trip endpoints (server returned 400/403/404 for this account), and Supervisor add-on packaging.

### 11.1 Implemented from static evidence

| Area | What the code implements |
|---|---|
| Auth constants/flow | Embedded public client ID/app secret (override supported), authorize URL, scripted IDKit e-mail/password steps with browser/WebView-like headers (`User-Agent`, `Accept`, `Accept-Language`, `Origin`/`Referer` on form posts), manual HTTPS redirect following with same-host form-action checks, callback parsing for query/fragment and success/error params, Basic-auth code exchange and refresh-token renewal, derived expiry with 10 s leeway, 401 refresh-and-retry, session persistence, config-flow reauth. A credential-free live probe on 2026-12-22 confirmed authorize still redirects to the legacy IDKit identifier page, the identifier POST works, and `/oidc/v1/token` still accepts the APK client credentials (`invalid_grant` for a dummy refresh token; wrong secret returns `invalid_client`). |
| Interactive config flow | Handles scripted IDKit e-mail/password and generic HTML form pages (e.g. OTP/e-mail verification/terms) when ordinary HTML forms are returned. Unsupported CAPTCHA/JavaScript/anti-bot/device-approval pages fail with guidance and can be bypassed by pasting a refresh token (`session_token`) or via **Advanced: browser sign-in** (authorize URL in a real browser, paste the final callback URL; code exchange/refresh token handled locally by `complete_manual_callback`). Failures display a secret-scrubbed diagnostic detail (`AuthError`/`AuthNetworkError` plus HTTP status/error code/VW message) on the form and in warning/debug logs; network/TLS errors are classified as `cannot_connect`. When Carro Conectado terms are not accepted, the flow offers a TOS acceptance step using the `manifest`/`manifestVersion` returned by `GET v2/carnet/tsds/securecontent/tos`. |
| Transport/headers | `countryCode`, `x-country-code`, `Authorization`, `idToken`, `Content-Type`, `vin`, `x-user-locale`; `x-user-id` and `SPIN` on Carnet URLs when available; `@carnet:spin` semantics; 401 refresh retry; GET 500/504 retry; 429 surfaced with `Retry-After` hint and not retried. IdP requests use browser-like headers/Origin/Referer/Sec-Fetch; debug logs omit query strings and redact token-like values; non-2xx responses log a redacted bounded body at warning level and extract `generalErrorBranded`/`errorTitle`/`errorDescription`. Form action resolution collapses relative IDKit `login/...` paths (avoiding `/login/login/authenticate`), strips query/fragment on credential endpoints, and preserves the full current URL/query for empty-action consent/terms forms (all observed causes of HTTP 400 `generalErrorBranded`). Unregistered e-mails redirecting to `/register` are detected and rejected client-side (no password is posted to registration). |
| Vehicle discovery | `country_config` + `v2/core/vehicles/garage`, VIN/model/year/nickname/plate from garage/config, `carnet.vehicle.vehicleId` resolution (including Carnet garage/user and `GET v2/carnet/vehicles/vin/{VIN}` fallbacks for non-active cars), vehicle-scoped capability/telemetry handling so active-car privileges/data do not leak to other vehicles, multi-vehicle discovery and options multi-select filter. |
| Capabilities | Model-agnostic tri-state flags from `modules`, `vehicle`, `carnet`, `privileges`, `telemetry.status`, status/telemetry keys and model/version text; safe unknown/legacy fallback. |
| Status/telemetry mapping | Lock state, doors/windows (including `sunRoof` `UNSUPPORTED` handling), timestamps, location, odometer, fuel level/consumption, 12 V battery (`bateryvoltage` typo handled), warnings, online status and latest-location lookups (best-effort, failures tolerated). `latestLocation` has a dedicated single-GET client method for adaptive on/grace polling; `clampState` (live observed `OFF`) is mapped to the derived car-on signal with `engine_running` fallback and documented `ON` assumption. |
| Adaptive location polling | Coordinator polls full status/telemetry at `poll_interval`, but while car-on signal is active polls only `latestLocation` at configurable `location_poll_interval` (default 30 s, min 15 s) and keeps fast polling for `location_grace_period` (default 120 s) after off is observed. Rate-limit 429/`Retry-After` and exponential backoff preserve cached data/timestamps; manual refresh still forces a full poll. See [`LOCATION-TRACKING.md`](LOCATION-TRACKING.md). |
| Future-facing EV mapping | Tolerant alias mapping for speculative SOC/charging/electric-range keys and heuristic powertrain classification; kept tri-state/unknown and marked speculative — **not** live-verified and not claimed as upstream APK fields. |
| Remote commands | Lock/unlock (`{lock: true\|false}`); honk/flash using the confirmed `{horn, lights}` body (`{horn:true,lights:true}` for honk/honk+flash, `{horn:false,lights:true}` for flash); engine stop (`POST`, no body); engine start validates the configured SPIN, builds the reconstructed payload (numeric epoch-second timestamps, P-256 PKCS#8 private key, `pairingId`) and sends it. SPIN configured in options/entry is validated and sent in the `SPIN` header when available; command results carry `correlationId` when returned. |
| SPIN / pairing / terms API | Client methods cover SPIN status/create/update/delete/check/OTP trigger/OTP, pairingProcess/list/delete-one/delete-all, and Carro Conectado terms fetch/accept plus owner/privacy acceptance; all request shapes mirror the bytecode contract. |
| HA surface | Simple e-mail/password onboarding menu with advanced refresh-token and offline mock entries, interactive verification/terms steps, reauth, options (poll interval, adaptive location interval/grace, multi-select vehicles, commands, SPIN), sensors/binary sensors/lock/device tracker/buttons, services, diagnostics redaction, translations, brand assets, HACS metadata. |
| Add-on | Optional Supervisor MQTT bridge sharing the vendored `vwlib`, with mock mode, ingress UI, discovery and command topics; fixture-tested only. |

### 11.2 Blocked on a live account/vehicle (do not present as confirmed)

| Item | Why it is unverified |
|---|---|
| **Server-side SPIN enforcement** | Unknown whether honk/flash, lock/unlock, engine stop or status/refresh require the `SPIN` header, whether recency of `validateSpin` is enforced, and what a missing/spent SPIN does. |
| **Engine-start acceptance** | Unknown whether the server accepts a client-generated ECDSA P-256 keypair and reconstructed payload; whether `pairingId` must be issued for that exact public key; whether vehicle-panel confirmation is required; live error/outcome codes unknown. |
| **Pairing flow** | Unknown whether `POST .../pairingProcess` requires user interaction in the vehicle/official app, whether a third party can complete it, and exact live responses. |
| **SPIN creation/reset** | Unknown prerequisites for `POST .../spin` vs OTP (`spin/otp/trigger`), OTP delivery/expiry/retry, lockout durations, and additional server states for `SPIN_OK`/`SPIN_TENTATIVE`. |
| **MFA/OTP/terms/CAPTCHA IdP pages** | Not in the APK. Page HTML, selectors, required fields, CAPTCHA/device approval and which accounts see them can only be observed live. |
| **TOS manifest semantics** | Exact `manifest` format/signature, whether skipping is allowed server-side, and whether accepting terms alone changes association status are unknown. |
| **Live response schemas/rate limits** | Full schemas for status/location/`v2/carnet/garage`/`v2/carnet/user/{email}`/catalog endpoints, history outcome meanings (0/3/others), 401/403/429 bodies, `Retry-After`, per-account limits and lockout risk. |
| **`clampState` active value** | Only `OFF` was observed live (car parked/off); the app bytecode does not parse it. Adaptive polling assumes documented `ON`/truthy values mean car on and falls back to unobserved `engine_running` aliases; a live on-cycle capture is still needed to confirm the exact value and update cadence. |
| **Callback error handling** | App has no explicit `error`/`error_description` handling; live IdP error redirect behaviour unknown. |
| **60.6.4 new endpoints** | Otto/voice/insurance/surveys/loyalty/online-sales term paths were enumerated as strings only; exact methods/bodies not traced. |
| **Future EV/PHEV fields** | No SOC/charging/electric-range/climate fields observed in either APK; upstream representation for ID.4/eHybrid unknown. |

### 11.3 Open questions

1. Full live schemas for `vehiclesStatus`, `latestLocation`, `v2/carnet/garage`,
   `v2/carnet/user/{email}` and vehicle add/edit endpoints.
2. Meaning of history `responseOutcome` (`0`, `3`, others) and required client polling cadence.
3. Real 401/403/429 behaviour, rate limits, lockout risk and error bodies.
4. Whether real accounts encounter MFA/OTP/terms/consent/CAPTCHA pages after the e-mail step,
   and their HTML/field names.
5. Whether lock/unlock, honk/flash, stop and start require SPIN/pairing server-side; live
   success/error codes; whether a third-party P-256 pairing can be completed.
6. `latestLocation` coordinate keys/timestamp format; telemetry freshness and field coverage per
   trim/model-year (VW Play Connect vs not).
7. Other `onlinestatus` values; callback `error`/`error_description` behaviour.
8. Risk of IdP migration to Auth0/modern login or attestation; whether FCM registration works for
   a third-party client without Play Integrity.
9. Whether a BEV/PHEV account returns any non-documented battery/charging fields and how
   `powerStatus` is repurposed (if at all).

---

## 12. Sources, legal and operational caveats

### 12.1 Public sources

- VW Brazil "Meu VW": <https://www.vw.com.br/pt/volkswagen/MeuVW.html>
- VW Brazil connectivity/plans: <https://www.vw.com.br/pt/volkswagen/tecnologia/conectividade.html>
- Play Store: <https://play.google.com/store/apps/details?id=br.com.vw.connected.car>
- App Store: <https://apps.apple.com/br/app/meu-volkswagen/id1316723393>
- VW Brazil connected-car terms (Cubic SIM, VW ID):
  <https://www.vw.com.br/idhub/content/dam/onehub_pkw/importers/br/meuvw/termos-e-condicicoes-carro-conectado/CarroConectado_TUCG_v.19.11.2024.pdf>
- Nuvei/VW Brazil payment partnership:
  <https://www.nuvei.com/br/postagens/volkswagen-selects-nuvei-to-launch-payment-solutions-for-connected-vehicles>
- NA/LATAM OIDC discovery: <https://identity.na.vwgroup.io/.well-known/openid-configuration>
  · EU: <https://identity.vwgroup.io/.well-known/openid-configuration>
- `its-me-prash/vwgroup-connect-ha` client catalogue:
  <https://github.com/its-me-prash/vwgroup-connect-ha/blob/main/docs/research/app-atlas/client_id_catalogue.md>
- `robinostlund/homeassistant-volkswagencarnet` issues:
  <https://github.com/robinostlund/homeassistant-volkswagencarnet/issues/989>,
  <https://github.com/robinostlund/homeassistant-volkswagencarnet/issues/1068>
- `robinostlund/volkswagencarnet` 2026 auth fix:
  <https://github.com/robinostlund/volkswagencarnet/pull/333>
- `bbcelly/vw-id7-tracker-app-rebuild` migration guide:
  <https://github.com/bbcelly/vw-id7-tracker-app-rebuild/blob/master/docs/vw-auth-migration.md>
- `TA2k/ioBroker.vw-connect`: <https://github.com/TA2k/ioBroker.vw-connect>
- Heise coverage of 2026 VW API lockdown:
  <https://www.heise.de/en/news/VW-cuts-owners-access-to-their-own-vehicle-data-with-API-change-11312776.html>,
  <https://www.heise.de/en/news/E-car-drivers-frustrated-VW-interface-for-third-party-providers-gone-11326538.html>

### 12.2 Reference OSS licensing

No code from these projects was copied into this integration; protocol facts were extracted
independently from the APK.

| Project | License | Relevance |
|---|---|---|
| `evcc-io/evcc` | MIT | Legacy IDKit form scraping reference only |
| `tillsteinbach/CarConnectivity` | MIT | Multi-brand framework reference only |
| `tillsteinbach/CarConnectivity-connector-volkswagen` | MIT | EU connector — not applicable to Brazil |
| `TA2k/ioBroker.vw-connect` | MIT | EU login flow reference only |
| `robinostlund/volkswagencarnet` | GPL-3.0 | EU client — do not copy code |
| `robinostlund/homeassistant-volkswagencarnet` | GPL-3.0 | EU integration — do not copy code |
| `its-me-prash/vwgroup-connect-ha` | AGPL-3.0 | NA client on `identity.na.vwgroup.io` — reference only |
| `bbcelly/vw-id7-tracker-app-rebuild` | No license file found | All rights reserved by default |

### 12.3 Operational and legal caveats

- **Unofficial, undocumented API** — can change without notice; the 2026 EU API lockdown shows
  how abruptly VW can break third-party clients. This is technical research, not legal advice.
- **ToS / account risk** — third-party use may violate VW's terms and lead to rate limiting,
  session invalidation or account lockout. Keep the official app usable; avoid concurrent
  sessions and refresh-token races (use one session per account).
- **Conservative polling** — default 300 s; do not poll faster than the official app; back off on
  401/403/429 and avoid hammering remote-command endpoints.
- **App credential is rotatable** — the embedded OAuth client ID/secret belongs to the app and can
  change in a newer version; keep overridable so a new APK's value can be supplied without a code
  release.
- **Pinning does not block a direct HTTP client** — it only complicates MITM capture of the app.
- **No user secrets in the repo** — credentials, tokens, cookies, SPINs, pairing keys and session
  files stay in configuration/`/data` (gitignored); never commit `.env`, `session.json`, captured
  traffic or real VINs.
- **Live verification is still required** with a real account and vehicle before relying on
  locks, engine commands or telemetry updates.
