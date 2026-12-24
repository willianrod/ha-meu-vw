# Vehicle status image

The integration exposes a native Home Assistant `image` entity
(`image.<vehicle>_vehicle_status`) that renders the same layered top-down car
the official Meu VW app uses on its connected-car card, driven by the live
status payload.

## What it shows

| Status | Visual |
|---|---|
| Doors closed | Closed doors with mirrors/body panels (`*_c` layers) |
| Door open (`frontLeft`, `frontRight`, `rearLeft`, `rearRight` → `OPEN`) | Red swung-out door layer for that door |
| Window open while door closed (`windowStatus.*` → `OPEN`) | Closed door + red window highlight (`*_c` + `*_c_ow` layers) |
| Trunk / boot lid open (`doorStatus.trunk` → `OPEN`) | Red trunk-lid layer |
| Bonnet / hood open (`doorStatus.hood` → `OPEN`) | Red bonnet layer |
| Model | Bundled layers for Nivus, T-Cross, Taos, Tera, Virtus and Jetta/Vento; unknown models fall back to Nivus |

The entity updates only when a rendered opening changes (doors, windows, trunk,
bonnet or model), so Home Assistant caches it between polls. Asset manifest and
WebP reads run in Home Assistant's executor (during setup, first image access
and coordinator updates), never synchronously on the event loop. Entity
attributes expose the full opening/lock summary:

- `doors_locked`
- `doors_open` (map, including `trunk` and `hood`)
- `windows_open` (map)
- `door_locks` (map of per-door lock states)
- `open_doors`, `open_windows` (sorted lists)
- `trunk_open`, `hood_open`, `any_open`
- `image_model` (asset set used)

The entity state is `image_last_updated` (the vehicle `status_at` timestamp
when available, otherwise poll time).

## How it is built

`vwlib/car_image.py` is a pure-Python SVG composer. It selects the layer set
from `VehicleState`, reads compact WebP layers from
`custom_components/ha_meu_vw/car_assets/<model>/`, and embeds only the selected
layers as `data:image/webp;base64,...` inside one self-contained SVG served by
Home Assistant's `image` entity proxy. There is no Pillow/PIL runtime
dependency and no network request.

Layer grammar (matching the app's `CarImage` component from APK 52.5.0 /
60.6.4):

```text
base
+ front_left_c | front_left | front_left_c + front_left_c_ow
+ front_right_c | front_right | front_right_c + front_right_c_ow
+ rear_left_c | rear_left | rear_left_c + rear_left_c_ow
+ rear_right_c | rear_right | rear_right_c + rear_right_c_ow
+ trunk (if trunk OPEN)
+ bonnet (if hood OPEN)
```

The base car image has door cut-outs; `_c` layers are the closed doors (with
mirrors), the plain door layer is the open/red door, and `_c_ow` is the red
open-window highlight.

## Assets & attribution

Asset layers were extracted from the official Meu VW Android APK
(`br.com.vw.connected.car`, 60.6.4) for interoperability with the owner's
vehicle and resized/encoded to WebP. The vehicle artwork remains the property
of Volkswagen / Volkswagen do Brasil and is **not** covered by the repository's
MIT license; the MIT license applies to the integration code. See
[`custom_components/ha_meu_vw/car_assets/ATTRIBUTION.md`](../custom_components/ha_meu_vw/car_assets/ATTRIBUTION.md).

Tests cover model detection, layer selection (closed, door open, window open,
trunk/hood, fallback), SVG output, bundled asset completeness and the HA
`image` platform end-to-end with the mock vehicle.
