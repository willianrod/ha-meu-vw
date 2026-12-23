# Zapay (link-only)

Meu VW exposes Zapay as a third-party vehicle-debt payment facilitator
(IPVA, licensing, traffic fines). In the official app it is a WebView around
`https://vw.usezapay.com.br/`, preceded by a consent modal; the only VW API
call is a write-only `POST v1/core/zapay/transaction/save` whose response is
ignored. There is no VW read endpoint that returns debts.

## Why the integration does not poll Zapay

The Zapay B2B debt query (`POST https://api.b2b.usezapay.com.br/v1/zapi/ecommerce/debts/`)
requires a fresh **reCAPTCHA Enterprise** token on every request (and the B2B
terms provide no public API license). Polling it from Home Assistant would
require bypassing anti-bot protection, so this integration intentionally
**does not fetch debt data or poll Zapay**.

## What is exposed

When the account configuration (`GET v2/core/configuration/country`, `modules`)
contains `zapay`, the integration adds:

| Entity | Type | Details |
|---|---|---|
| `sensor.<vehicle>_zapay` | sensor | State is the Zapay URL (`https://vw.usezapay.com.br/`); attributes `url`, `available: true`, `informational_only: true`, `note`. State stays `unknown` if the module is absent. |
| `button.<vehicle>_open_zapay` | button | Ensures `persistent_notification` is set up and creates a persistent notification with a clickable link to Zapay (local action only; no network request). |

The same values are available on the `vehicle_details` sensor as
`zapay_available` and `zapay_url`, and the button exposes `url` in its
attributes. This is JSON-friendly for a custom Home Assistant dashboard:

```jinja2
{{ states('sensor.my_car_zapay') }}
{{ state_attr('sensor.my_car_zapay', 'url') }}
```

## Limitations

- Nothing is fetched from Zapay; no IPVA, licensing, fine amounts, due dates,
  or payment links are available through this integration.
- No payment, PII submission, or automated debt check is performed.
- If VW or Zapay ever provides an official read API, a future version could add
  opt-in debt sensors behind a 48-hour cache.
