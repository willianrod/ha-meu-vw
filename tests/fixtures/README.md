# Test fixtures

All fixtures in this directory are **synthetic**. They use reserved example
domains/e-mails (`driver@example.test`), sequential fake VINs
(`9BWZZZ37...`), fictional plates/Renavam values and placeholder tokens such as
`stored-access` / `synthetic-password`. None came from a real Meu VW account,
vehicle, broker or browser session.

- `api_*.json` — minimal Meu VW API response envelopes for client tests.
- `auth_*.html` — synthetic VW ID IDKit / interactive form HTML pages (no live
  account pages).
- `vehicle_models/` — combined capture envelopes for distinct model shapes
  (see `vehicle_models/README.md`); EV fields are marked speculative.
- `sample_telemetry.json` — canonical mock telemetry payload (includes
  synthetic service plan/dealer/recalls/trips; no real dealer contact data).
- `sob_maintenance_detailed.json`, `sob_service_offers.json`,
  `dealer_by_code.json` — synthetic SOB/dealer response shapes based on the
  research report (fictional dealer, placeholder contact/address).
- `tripstats_summary.json`, `tripstats_full.json` — synthetic monthly trip
  statistics (summary + full fallback) with fake locations that tests verify
  are stripped before normalization.

Never replace these with real account data, tokens, cookies, VINs or APK
dumps; keep raw research artifacts outside the repository.
