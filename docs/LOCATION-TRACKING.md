# Adaptive location polling (on/off) and trip data

The integration normally polls full status/telemetry at `poll_interval`
(default **300 s**). To support a trip visualizer without hammering the VW
status endpoint, it switches to a lighter `latestLocation`-only poll while the
car is on and for a short grace period after it is seen off.

## Car-on signal

Live 2026-12-22 status payloads include `clampState` (observed value `OFF`).
The APK bytecode does not parse that field, so the active value is an
assumption:

- `ON` / `TRUE` / `1` / `ACTIVE` / `RUNNING` / `STARTED` (and engine/ignition
  variants) → car on.
- `OFF` / `FALSE` / `0` / `INACTIVE` / `STOPPED` / `IDLE` → car off.
- Anything else/missing → unknown; the coordinator does **not** accelerate.

When `clampState` is recognized it takes priority. Otherwise the existing
tolerant `engine_running` aliases mapped from status/telemetry are used as a
fallback. Unknown/absent signals remain in the normal slow mode. Only `OFF`
was observed live; `ON` is documented as an assumption until a live on-cycle
is captured.

## Polling schedule

| Mode | Request | Default interval | Options key |
|---|---|---|---|
| Normal (off/unknown) | Full `get_telemetry` (`vehiclesStatus`, telemetry, online, `latestLocation`, cached service/trips) | 300 s | `poll_interval` |
| Fast (on) | `GET v2/carnet/vehiclesStatus/latestLocation/vehicle/{vehicleId}` only | 30 s | `location_poll_interval` |
| Grace (just seen off) | Same `latestLocation` only | 30 s, for 120 s after off is observed | `location_grace_period` |

Full status/telemetry polls **never** run faster than `poll_interval`; the
fast path is a single lightweight GET per tracked vehicle. Because the
car-on signal comes from status, turning the car completely off is noticed at
the next normal full poll; the grace window then continues fast location for
the configured extra time to catch the final parked position. Grace starts
when the full poll first sees off/unknown after having been on.

Multiple vehicles are tracked independently by VIN. The feature can be
disabled entirely with `enable_location_tracking: false` (or the Configure
toggle). Fast interval is clamped to 15–300 s; grace is clamped to 0–900 s.

## Merge rules and cached timestamps

A `latestLocation` response live shape is:

```json
{"data": {"eventTimeStamp": 1797948330000, "source": "vehicleStatus",
          "location": {"latitude": -23.5505, "longitude": -46.6333,
                       "headingDirection": "NORTH"}}}
```

Location-only ticks merge coordinates/heading/source into the cached snapshot
and preserve every other field (doors, locks, odometer, service, trips, etc.).
Timestamps are never invented:

- `location_timestamp` remains the upstream `eventTimeStamp` (converted to
  UTC), not the poll time.
- If a response omits the timestamp, the cached `location_at` is preserved.
- A reading whose timestamp is older than cached `location_at` is ignored.
- Missing coordinates never blank cached coordinates.
- An identical reading returns the same state (no event-loop state churn).
- `captured_at` updates only when the location actually changes.

## Rate limits and backoff

VW's documented API limits are unknown. Safeguards built into the coordinator:

- Only one lightweight `latestLocation` GET per tracked vehicle per fast tick;
  full status polling remains at the normal slow interval.
- HTTP 429 from a location-only tick is caught without making the cached
  entity unavailable; `Retry-After` (seconds or HTTP date) is honored and
  **all** API requests wait through that backoff.
- Other location-only failures use bounded exponential backoff
  (60 s, 120 s, 240 s, … up to 900 s); cached data stays available and the
  normal full-poll schedule remains intact.
- A 429 on a full poll propagates as `UpdateFailed(retry_after=…)` so Home
  Assistant also reschedules with the server hint.
- Manual `ha_meu_vw.refresh` and remote commands still force a full telemetry
  refresh rather than a location-only tick.

Diagnostics (**Settings → Devices & services → Meu VW → Diagnostics**) include
a `coordinator.location_tracking` block with on/grace VINs, failure count,
backoff remaining, and last poll mode (no coordinates/tokens added).

## Consuming the data for a trip visualizer

The device tracker entity (`device_tracker.<vehicle>_..._location`) is updated
on every fast tick. Its attributes include:

- `latitude`, `longitude`
- `location_timestamp` — upstream location time (UTC ISO-8601)
- `heading`, `location_source`
- `vin`

`TrackerEntity` sets `force_update`, so Home Assistant writes a state update
even when the zone state (`home` / `not_home`) does not change, and the
recorder/history should retain the successive coordinate attributes. Two ways
to build a trip visualizer:

1. **Recorder/history (simplest):** query History for the tracker entity over
   the trip window and extract points from each state's attributes
   (`latitude`, `longitude`, `location_timestamp`). Deduplicate by
   `location_timestamp` and drop points without coordinates. The fast path
   runs only while the car is on/grace, so normal off periods remain sparse.
2. **Real-time stream:** subscribe to `state_changed` events for the tracker
   entity (or the HA WebSocket/event bus), read the same attributes from
   `new_state`, and append points to your own store. Use
   `location_timestamp` as the point time, not the event time, to avoid
   duplicates or out-of-order cached readings.

`location_timestamp` is the authoritative time of the fix; coordinates can
repeat when the car is stationary. The integration does not compute trips or
store location history itself; the monthly Carnet trip statistics sensors are
separate aggregate data (`docs/TRIPS-AND-SERVICE.md`) and do not expose GPS
points.
