# Service plan, dealer, warranty seals and trip statistics

This page documents the read-only service/SOB enrichment and monthly trip
statistics added to `vwlib` and the Home Assistant sensors. None of these
features performs writes.

## Service (SOB) enrichment

The client reads `sobConfig`, `dealer`/`favoriteDealer` and `recall` from the
already-fetched country configuration, then enriches them with three
daily-cached GETs (24 h TTL by default; failures log a warning and never fail
the telemetry poll):

| Data | Request | Cache key |
|---|---|---|
| Next maintenance plan | `GET https://sob-api-global.itd.vw.com.br/api/v1/service-package/maintenance/detailed/{modelCodeId}/{dealerRegion}/{revisionNumber}` | model code, dealer region, revision |
| Dealer complementary offers | `GET https://sob-api-global.itd.vw.com.br/api/v1/service-package/offers/{modelCodeId}/{dealerCode}` | model code, dealer code |
| Dealer details | `GET https://myvw-international-dealers.itd.vw.com.br/api/v1/dealers/byCode/{partnerID}` | partner/dealer code |

SOB and dealer requests keep the OAuth `Authorization: Bearer`, `idToken`,
`countryCode`/`x-country-code` and `Content-Type` headers (with 401 refresh
and retry), but do not send the `vin`, locale or user-id headers. The dealer
API is only queried by dealer code; location-based dealer lookup is not used.

Derivation rules:

- `modelCodeId`: `sobConfig.modelCodeId` (or `modelCodeid`); skipped if
  missing/zero.
- `dealerRegion`: `dealer.localization.region`, falling back to
  `favoriteDealer.localization.region`.
- Next revision number: parsed from Portuguese/English ordinals in
  `sobConfig.nextService.title` (e.g. `Terceira revisão` → `3`), otherwise
  `len(sobConfig.automaticVehicleHistorical) + 1` when the list is present,
  otherwise `sobConfig.revisionPlannedDetail.revisionCount`. If none can be
  derived the plan is left unknown (`plan_available: false`); no arbitrary
  revision is guessed.

Normalized `state.service` additions:

- `plan`: `description`, `revision`, `old_plan`, `series_review`, `duration`,
  `price`, `discount`, `discount_price`, `complementary_items`,
  `replaced_items`, `checked_items` (snake_case fields; `http://` image URLs
  normalized to `https://`).
- `offers`: list of normalized dealer complementary services (`provider_id`,
  `name`, `value`, `promotional_value`, `promotional_end`, `author`,
  `all_car`, `is_big_car`, `special_offer`, `free_offer`). Zero-valued live
  offers are preserved.
- `dealer`: merged config + `byCode` public business info (`partner_id`,
  `name`, `full_name`, `phone`, `email`, `is_integrated`,
  `establishment_type`, `contact`, `services` booleans, `localization`
  city/state/country/region/district/street/zip, `opening_hours`). Coordinates
  and dealer document/economic-group fields are not exposed.
- `seals`: `has_warranty_seal`, `has_certificate_service`,
  `vehicle_before_2020`, `has_automatic_revisions`, warranty detail,
  `seal_ok`, `certificate_ok`, `revalidate_status`/`revalidate`,
  `revision_plan`; `seal_ok`/`certificate_ok`/`revalidate_status` are also
  copied top-level for convenience.
- `scheduled`: normalized `sobConfig.schedule` when present (`scheduled`,
  `date_start`, `date_end`, `dealer_code`, `dealer_name`, `status_id`,
  `appointment_type`, `service_types`). Personal fields (document, name,
  e-mail, plate, VIN) are never copied.
- `recalls`: normalized `recall.serviceList` items (`campaign_id`,
  `description`, `details`, `show_customer`, plus tolerated scalar unknown
  fields as snake_case), with `recall_count`, `has_recall` and
  `recall_scheduled` (scheduled service type `3`) at the service level and on
  the `recalls` sensor attributes.
- `next_service` mapping in addition to the existing flat `next_service_*`
  keys and `history`.

Home Assistant sensors:

- `sensor.next_service` and `sensor.warranty` keep their existing state/keys
  and now expose all enriched `state.service` attributes.
- `sensor.service_plan`: state = plan description (e.g. `3ª Revisão ...`);
  attributes include `plan`, `offers`, `dealer`, `seals`, `scheduled`,
  recalls, `next_service` and the other `state.service` keys.
- `sensor.service_dealer`: state = dealer name; attributes include `dealer`
  and its details.
- `sensor.recalls`: state = recall count; attributes include normalized
  `recalls`, `recall_count`, `has_recall`, `recall_scheduled`.

No write actions are implemented: booking create/cancel, manual service
history add/delete, seal divergence claim, revalidation intention creation,
VW Service 24h assistance and dealer-by-location are intentionally excluded.

## Monthly trip statistics

Trips come from the Carnet trip statistics endpoints with epoch-millisecond
query bounds and `type=monthly`:

1. `GET v2/carnet/remotetripstats/vehicle/{vehicleId}/summary?startDate=<ms>&endDate=<ms>&type=monthly`
2. Fallback on 400/404/500 or missing expected data:
   `GET v2/carnet/remotetripstats/vehicle/{vehicleId}?startDate=<ms>&endDate=<ms>&type=monthly`

Bounds are computed in America/Sao_Paulo (`-03:00` fixed offset): start of the
current month 00:00 BRT, end = current UTC time. `Client.get_trip_stats(vin,
month="YYYY-MM")` can request a previous month (full month bounds). Requests
include the normal Carnet headers (`vin`, `x-user-id` when known, locale,
SPIN when validated).

Gating and caching:

- Fetches only when `carnet.featureData` has `featureCode: TripStats` with
  `capability: AVAILABLE` and `subscription: AVAILABLE` and
  `enable_trips` is enabled.
- Enabled by default; disable in **Configure → Enable trip statistics
  (monthly)** (`enable_trips: false`) or with `ClientConfig(enable_trips=False)`.
- Responses are cached for 1 hour per vehicle/month using the injected clock;
  failures are cached briefly and only log a warning. Trip failures never fail
  the vehicle telemetry poll.

Normalized `state.trips` (JSON-serializable):

- `available`, `month`, `start`, `end`
- `summary`: `distance_km`, `trip_count`, `avg_fuel_economy_kmpl`,
  `avg_speed_kmh`
- `last_trip`: `start`, `end`, `distance_km`, `fuel_economy_kmpl`,
  `avg_speed_kmh`, `stops` (or `null` when there are no trips)
- `comparison`: variation percentages, `saving`, `previous_period_start`/`end`
  (or `null` when the full fallback endpoint was used)
- `recent_trips`: up to 10 most recent sanitized trips

Privacy: `tripSummary.locations` (GPS coordinate arrays) and trip IDs are
never stored, logged or serialized. Only whitelisted aggregate/trip fields are
kept. No per-coordinate device tracker entities are created.

Home Assistant sensors (all remain `unknown` when trips are unavailable):

- `sensor.trip_distance_month` (km; attributes include the full sanitized
  `trips` dict)
- `sensor.trip_count_month`
- `sensor.trip_avg_fuel_economy` (km/L, fuel vehicles)
- `sensor.trip_avg_speed` (km/h)
- `sensor.last_trip_distance` (km)
- `sensor.last_trip_fuel_economy` (km/L, fuel vehicles)
- `sensor.last_trip_avg_speed` (km/h)
- `sensor.last_trip_stops`
- `sensor.last_trip_start` / `sensor.last_trip_end` (timestamps)

Telemetry metadata is exposed on `sensor.vehicle_details`:
`telemetry_status` (status description even when `-1`),
`telemetry_status_code`, `telemetry_last_update` (ISO, naive Brazil time
interpreted as `-03:00`) and `telemetry_fresh` (true only when status is `1`
and `max_timestamp_long_fuel_consumption` is within 7 days). The flex-fuel
`ethanolLevel` telemetry field maps to `state.ethanol_level_percent` and
`sensor.ethanol_level` when active telemetry reports it.

## Limitations

- SOB schedule/recall shapes are static-only when absent from the live account;
  normalization is deliberately tolerant.
- The maintenance endpoint is only called for a derived revision; if inputs
  are missing the plan stays unknown.
- Live telemetry on the research account was inactive (`telemetry.status=-1`);
  active telemetry field mapping remains based on static shapes/fixtures.
- Trip statistics are monthly aggregates and are read-only; no refresh/start
  trip endpoints exist in the app.
