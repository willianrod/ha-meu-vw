# Vehicle model fixtures

Synthetic combined capture envelopes derived from APK 52.5.0/60.6.4 reverse
engineering (`docs/API-RESEARCH.md`). Each file bundles:
`garage_item`, `country_config`, `carnet_status`, `carnet_online`,
`carnet_latest_location`, `carnet_refresh`, `carnet_history`.

Field names and capability gates are evidenced in the APK; VINs, plates,
ids, dates, values and model/year scenarios are synthetic. The
`_speculative_ev_extension` block in the ID.4 and Tiguan fixtures is
**constructed and not upstream** — neither APK parses traction-battery SOC,
charging or electric-range fields. It exists only to exercise the integration's
tolerant future-EV field mapping; tests must not treat those keys as confirmed
API fields.
