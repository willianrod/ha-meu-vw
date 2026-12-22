# Live endpoint sweep — 2026-12-22

**Scope:** read-only sweep of the Meu VW Brazil API against the owner's account
(Nivus Highline 2025, Carro Conectado active). All responses were captured from
the real account and stored **outside git** under
`/tmp/opencode/vw-live-endpoints/raw/` (mode `700/600`; the raw files contain
personal data: VIN, plate, location, profile and SIM identifiers — do not copy
them into the repository).

No personal data, tokens, VINs, plates or SIM identifiers are reproduced here.
Only one non-GET request was made: `POST .../vehiclesStatus/.../refresh`
(the app's pull-to-refresh) plus its history lookup. Remote commands, terms
acceptance, alert creation, SPIN create/update/delete and pairing creation were
**not** called.

## 1. Endpoint results

### Core / catalog / content

| Endpoint | Status | Observed shape / notes |
|---|---|---|
| `GET v2/core/configuration/country` | 200 | Top-level keys: `bank`, `vehicle`, `dealer`, `recall`, `telemetry`, `revision`, `sobConfig`, `modules` (40 entries), `carnet`, `user`, `otto`, `banners`, `metrics`. Rich source of service, warranty, health, manufacturing and connectivity data (see §2). |
| `GET v2/core/vehicles/garage` | 200 | JSON array (1 vehicle) with `id`, `userAppId`, `vehicleId` (core), `vehicleModel`, `vehicleVersionId/Code/Year/Name/Color(Id/Code)`, `vin`, `licensePlate`, `licenseDate`, `purchaseDate`, `millage`, `millageLastUpdate`, `active`, `purchasingResponsible`, `mediaId` (URL), `hasCognitive`, `hasVwPlay`, `isElectric`, `lastVehicleServiceMileage`, `needMileageUpdate`, `hasCo2Calculator`, `hasPill`, `isStolenFlag`, `hasCarnet`, `carnetVehicleId`, `hasOtto`, `hasSmartManual`, `vwServiceEndDate`, `connectStatus`. |
| `GET v2/core/vehicles/garage/isStolenFlag` | 200 | `[]` |
| `GET v2/core/vehicles/getUnsyncCarnetCars` | 200 | `[]` |
| `GET v2/core/vehicles?vin=<VIN>` | 200 | Vehicle lookup: `model`, `version`, `color`, `colorCode`, `year`, `mediaId`, `vehicleVersionId`, `licensePlate`, `licenseDate`, `discovered`, `purchaseDate`, `hasCognitive`, `isElectric`, `hasCarnet`, `vin`, `modelCode`, `carnetVehicleId`, `userRole`, `nickname`, `profileStatus`, `associationStatus`, `tosStatus`, `spinStatus`, `relationships` (Carnet enrollment + sale record). |
| `GET v2/core/vehicles/model` | 200 | Catalog array (31 models) with `vehicleId`, `model`, `backgroundColor`, `teaser`, `hasCognitive`. |
| `GET v2/core/user` | 200 | Account profile + `userVehicle` (same as active garage item). |
| `GET v2/core/cognitive/assistantVersion?nameVehicle=Nivus` | 200 | `{nameVehicle, versionCognitive: "v2"}` |
| `GET v2/core/cognitive/carrousel` | 200 | Manual-assistant onboarding cards (no vehicle data). |
| `GET v2/core/contacts` | 200 | Support contacts (VW Service 24h, VW Bank, WhatsApp, EV line, FAQ). |
| `GET v2/core/vwpay/plans` | 200 | VW Pro plan: **R$ 24,90/month**, 12-month free period, features: health diagnosis; real-time location + trip data; alarm/anti-theft alert; curfew/perimeter/speed/valet alerts; honk/flash; lock/unlock; window/door status. |
| `GET v2/core/messaging/push/unread/count` | 200 | `{unRead: <n>}` |
| `GET v2/core/splash/content` | 200 | Splash video/date range config. |
| `GET v2/core/termofuse`, `v2/core/termofuse/static_term` | 200 | VW ID / privacy terms metadata and URLs. |
| `GET v2/core/faq?systemCode=myvw` | 200 | FAQ categories/questions (large static payload). |
| `GET v2/core/vehicles/year`, `/version`, `/color`, `v2/core/country*`, `v2/core/messaging/banner`, `v2/core/pills`, `v2/core/usersManual`, `v2/core/vwpay/subscriptions` | 400 | Missing required query params/user context (`userAppId is null` for banner; `Bad Request` for the rest). Not vehicle data endpoints for the integration. |
| `GET v2/core/vehicles/nickname`, `/millage`, `/licensePlate`, `/renavam` | 405 | GET not allowed (these are add/edit endpoints). |
| `GET v2/core/loyalty`, `/loyalty/benefits` | 404 / 403 | Not enrolled in loyalty program. |

### Carnet / Carro Conectado

| Endpoint | Status | Observed shape / notes |
|---|---|---|
| `GET v2/carnet/garage` | 200 | `{data:{profileStatus, spinStatus, user:{userId, idpSSOId, email, firstName, lastName, preferredLanguage, localeCode, phones, emails, vwId, mdmId, updatedAt}, vehicles:[{vin, vehicleId, brand, modelName, modelYear, modelCode, tspProvider, representativeImgURLPartial/Complete, country, stolenFlag, carnetEnabled, preferred, carnetUserRole, paintColorCode, relationships:[CARNET_ENROLLMENT, SALE_RECORD]}]}}`. The Carnet `userId` here/config is a **UUID**, different from the numeric core `user.userId`. |
| `GET v2/carnet/user/{email}` | 200 | Same profile + active `userVehicle` (core user shape: numeric `id`/`userId`). |
| `GET v2/carnet/vehicles/vin/{VIN}` | 200 | `{data:{vehicles:[{vin, vehicleId, brand, modelName, modelCode, modelYear, engineTypeCode, stolenFlag, tspProvider, lastOtarDate}]}}`. |
| `GET v2/carnet/vehiclesStatus/vehicle/{vehicleId}` | 200 | `{data:{currentMileage, nextMaintenanceMilestone, timestamp, exteriorStatus:{doorStatus, doorLockStatus, windowStatus, lightStatus}, powerStatus:{cruiseRange, fuelPercentRemaining, cruiseRangeUnits, cruiseRangeFirst, cruiseRangeSecond}, location:{latitude, longitude, timestamp}, lastParkedLocation, instrumentCluserTime, clampState, platform, lockStatus, fuelConsumption}}`. |
| `POST v2/carnet/vehiclesStatus/vehicle/{vehicleId}/refresh` | 200 | `{data:{result:-1, correlationId:"<uuid>"}}` (no body). |
| `GET v2/carnet/history/vehicle/{vehicleId}/correlationId/{cid}` | 408 | Body: `|ERROR|BR|...|API HTTP Error 404 NOT_FOUND: Not Found` (backend async status lookup failed/timed out; app treats non-final outcome as pending). |
| `GET v2/carnet/vehiclesStatus/onlinestatus/vehicle/{vehicleId}` | 200 | `{vid, status:"device.connected", time:<ISO timestamp>, statusCode:0}`. Only `device.connected` seen. |
| `GET v2/carnet/vehiclesStatus/latestLocation/vehicle/{vehicleId}` | 200 | `{data:{eventTimeStamp: <epoch ms>, source:"vehicleStatus", location:{latitude, longitude, headingDirection:"NORTH"}}}`. |
| `GET v2/carnet/vhs/vehicle/{vehicleId}` | 200 | `{data:{odoReadCount, odoUOM, vehicleId, vhrTimeStamp (epoch ms), overallPriorityCode, overAllPriorityDescription, applicableCategories:[{categoryCode, categoryDesc, categoryPriorityCode, diagnosticMessages}], vhrMaintEvents:[{distance, daysCount, eventStatusCode, eventStatusDesc, eventType, eventTypeDesc, uom, uomDesc}], priorityCodeLegend}}`. Same data is embedded as `config.carnet.vehicleHealthData`. |
| `GET v2/carnet/tsds/securecontent/tos` | 200 | `{manifestVersion:"1.0", manifest:[{tosVersion, id, name, absolute, tosUrl}]}` for primary/additional/privacy terms. |
| `GET v2/carnet/account/enrollment/status` | 200 | Profile/SPIN status + `customer` + `vehicleEnrollmentStatus` (vehicle details, `rolesAndRights.privileges` short codes, TOS status). |
| `GET v2/carnet/account/enrollment/hasExistingAssociation/vehicle/{vehicleId}` | 200 | `{vehicleId, associationExists:true}` (the path without `/vehicle/` is 404). |
| `GET v2/carnet/user/{carnetUserId}/spin/status` | 200* | `{data:{spinStatus:"DEFINED", remainingTries:6, userId:"<carnet UUID>", securityLevel:"HG_3", mostRecentSpinSucess:{vehicleId}}}`. **Requires the Carnet UUID userId**; the numeric core `userId` returned 403 `USER_NOT_AUTHORIZED`. |
| `GET v2/carnet/pair/vehicle/{vehicleId}` | 403 | `USER_NOT_AUTHORIZED` from `MobileDevicePairingService` (privilege `devicePairingALL: NOT_AVAILABLE`). |
| `GET v2/carnet/messagecenter/vehicle/{vehicleId}` | 403 | `USER_NOT_AUTHORIZED` from `MessageCenterService` (`messageCenterALL: NOT_APPLICABLE`). |
| `GET v2/carnet/alert/vehicle/{vehicleId}/summary` | 400 | `400 BAD_REQUEST` (path confirmed in bytecode; backend returned bad request for this vehicle/account). |
| `GET v2/carnet/alert/vehicle/{vehicleId}` | 404 | `404 NOT_FOUND` (the app only calls `/summary` + per-id/activate/create/update/remove). |
| `GET v2/carnet/custpref/user/{carnetUserId}/vehicle/{vehicleId}/VHR` | 403 | `USER_NOT_AUTHORIZED` from `CustomerPreferencesDataService` (also 403 with numeric userId). |
| `GET v2/carnet/remotetripstats/vehicle/{vehicleId}?startDate=...&endDate=...&type=monthly` | 400 | `TripsStatsService` `BAD_REQUEST` / `Unknown Error Situation` across ISO/BR/slash/month date formats; `/summary` variant returned 500. `config.carnet.featureData` says `TripStats: AVAILABLE` — server behavior for this account/vehicle unverified/blocked. |
| `GET v2/carnet/event` | 405 | GET not allowed. |
| `GET v2/carnet/account/enrollment/user/{id}` | 404 | Path not found. |

## 2. Hidden / unexposed data found

The live responses contain several useful fields that the integration did not
display before this sweep:

- **Per-door lock states**: `exteriorStatus.doorLockStatus` is a map
  (`frontLeft`, `frontRight`, `rearLeft`, `rearRight` → `LOCKED`/`UNLOCKED`),
  separate from the aggregate `lockStatus`. Door/window maps also include
  unsupported keys (`convertibleTop`, `sunRoof`, `rearSunRoof` → `UNSUPPORTED`)
  which are now skipped instead of being shown.
- **Light status**: `exteriorStatus.lightStatus` (e.g. `parking: OFF`).
- **Clamp/ignition state**: `clampState` (`OFF` in the observed snapshot).
- **Instrument cluster time**: `instrumentCluserTime` (upstream spelling) —
  naive local Brazil time; parsed as `-03:00`.
- **Range/fuel/consumption in status**: `powerStatus.fuelPercentRemaining`,
  `powerStatus.cruiseRange`, `fuelConsumption`, `currentMileage` are present
  even when the separate VW Play Connect telemetry block is inactive. (Status
  fields were already mapped before; the sweep confirmed them live.)
- **Location details**: `latestLocation` carries nested
  `location.headingDirection`, `source` and an **epoch-millisecond**
  `eventTimeStamp`; the previous mapper only looked at top-level coordinates
  and ISO strings.
- **Connectivity metadata**: `onlinestatus.time` and `statusCode`; config
  `carnet.statusDesc` (`Connect car connected`), `telemetry.statusDesc`
  (`Connect car unavailable` in this snapshot), `hasVwPlay: false`,
  `connectStatus: false`.
- **Vehicle health report (VHS)**: overall priority/description (`D` /
  `ALL_GOOD`), category list (`COMFORT`, `DRVR_ASSIST_SYS`, `ENG_TRANS_PWTR`,
  `TIRES_BRAKES`), diagnostic messages (empty in snapshot), maintenance events
  (`INSPECTION`, `OIL` with distance/days/status) and priority legend. Already
  embedded in `configuration/country` as `carnet.vehicleHealthData`.
- **Service / warranty / history**: `sobConfig.nextService` (km, date, title,
  type), `warrantyDetail` (status, until, months, type), automatic/manual
  service history (`title`, `date`, `odometer`, `revalidated`, `expired`),
  `firstServiceOdometer`, `lastVehicleServiceMileage`, `vwServiceEndDate`,
  `nextMaintenanceMilestone`.
- **Recalls**: `config.recall.serviceList` (empty in the observed snapshot).
- **Manufacturing / static details**: `carnet.vehicle` has `modelName`,
  `modelCode`, `modelYear`, `engineTypeCode`, `engineCode`,
  `engineDescription`, `fuelType`/`fuelDescription`, `transmissionDescription`,
  `driveTypeDescription`, `manufacturerName`, `factoryModelCode`,
  `productionDate`, `platform`, `tspProvider`, `navigationAvailable`,
  `lastOtarDate`, `paintColorCode`, `ocuSim` (`market`, `ocuState`,
  `defaultMno`, `ocuSimProfile.simState`/`mnoProvider`; the SIM identifiers
  IMEI/ICCID/IMSI/MSISDN are deliberately **not** mapped or stored in HA).
- **Feature / privilege flags**: `carnet.privileges` exposes **58** entries;
  `AVAILABLE` in this snapshot: `lockAndUnlockALL`, `honkAndFlashALL`,
  `vehicleHealthALL`, `vehicleStatusALL`,
  `guardianSettingsCurfewSettings`, `guardianSettingsBoundarySettings`,
  `guardianSettingsSpeedSettings`, `guardianSettingsValetSettings`,
  `intrusionDetectionServiceALL`. `NOT_AVAILABLE`: `remoteStartALL`,
  `devicePairingALL`, `wifiSettingsALL`, all EV charging/climate services, POI
  destination/trips settings. `NOT_APPLICABLE`: `messageCenterALL`,
  `tripsStatisticsALL`, etc. `featureData` separately says `TripStats:
  AVAILABLE`.
- **Unreleased / gated app features**: bytecode plus `vwpay/plans` show
  Guardian alerts (curfew, perimeter/boundary, speed, valet), intrusion/anti-
  theft alerts, vehicle health report and trip stats; the app strings advertise
  them, but for this account/vehicle the alert/trip endpoints returned
  400/403/404 while the privileges advertise them. Treat these as
  server/subscription-gated, not usable yet. No remote climate, charging,
  window, trunk/hood or frunk commands exist in either APK.

## 3. What Home Assistant now exposes

Added to the shared `vwlib` model and the HACS integration entities (also
synced into the optional add-on's vendored `vwlib`):

| HA entity / attribute | Source |
|---|---|
| `sensor.next_service` (km) + attributes `next_service_date/title/type`, `warranty_*`, `last_service_odometer_km`, `first_service_odometer_km`, `service_end_date`, `history`, `next_maintenance_milestone_km` | `config.sobConfig`, `config.vehicle`, status `nextMaintenanceMilestone` |
| `sensor.warranty` + service attributes | `config.sobConfig.warrantyDetail` |
| `sensor.vehicle_health` (`ALL_GOOD` etc.) + `priority`, `checked_at`, `categories`, `maintenance`, `priority_legend` | `config.carnet.vehicleHealthData` (same as `/vhs`) |
| `sensor.recalls` (count) + `recalls` list | `config.recall.serviceList` |
| `sensor.vehicle_details` (model code) + safe static/manufacturing/connectivity/OCU/privileges/trip-stats attributes | `config.vehicle` + `config.carnet` |
| `sensor.clamp_state` | status `clampState` |
| `sensor.instrument_cluster_time` | status `instrumentCluserTime` |
| `sensor.heading` | `/latestLocation` `headingDirection` |
| `binary_sensor` per door lock (e.g. front left door lock; on = locked) | status `exteriorStatus.doorLockStatus` |
| `binary_sensor` per light (e.g. parking light) | status `exteriorStatus.lightStatus` |
| `lock` attributes `door_locks`, `clamp_state` | status |
| `device_tracker` attributes `heading`, `location_source` | `/latestLocation` |
| `binary_sensor.online` attributes `last_checked`, `status_code` | `/onlinestatus` |

Also fixed: `_resolve_user_id()` now prefers the **Carnet UUID** userId from
`config.carnet.userId` / `v2/carnet/garage` instead of the numeric core user id,
so SPIN validation/status calls hit the correct user path and header. No live
lock/unlock command was retried in this sweep; the owner's earlier HTTP 400
`BAD_REQUEST` on lock/unlock remains under investigation (possible subscription
/SPIN/server-side gate; setting a SPIN in integration options now targets the
correct user id if SPIN validation is involved).

## 4. Raw artifacts

- `/tmp/opencode/vw-live-endpoints/probe.py` — read-only sweep driver (raw
  requests, keeps responses intact for non-2xx).
- `/tmp/opencode/vw-live-endpoints/probe_variants.py` — userId/header/date-format
  variants.
- `/tmp/opencode/vw-live-endpoints/raw/*.json` — 58 raw responses (0600).
- `/tmp/opencode/vw-live-endpoints/raw_variants/*.json` — variant probes.
- `/tmp/opencode/vw-live-endpoints/probe.stdout` — console summary.

These files are **outside the repository** and must not be committed. Tests
use synthetic fixtures only.
