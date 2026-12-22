# Security policy

## Reporting a vulnerability

Please do not open a public issue for credential/token leaks, remote-command
abuse or other security problems. Contact the maintainer privately through
GitHub (`@willianrod`) or use GitHub's private vulnerability reporting on
[willianrod/ha-meu-vw](https://github.com/willianrod/ha-meu-vw/security).

Include the affected version, steps to reproduce, and whether any real
account/vehicle data was exposed. Do not include real passwords, refresh
tokens or VINs in the report.

## What lives where

- This repository contains **no** real credentials, tokens, VINs or APK
  binaries. The OAuth client id / app-embedded client credential used by the
  Meu VW Android app are public constants documented in
  `docs/API-RESEARCH.md`; they are not user secrets and can be overridden via
  the integration's `client_secret` option.
- User credentials and session tokens are stored in Home Assistant's config
  entry storage and are redacted from diagnostics. The optional add-on stores
  its session in `/data/session.json` with mode `0600`.
- Remote commands (lock/unlock, honk/flash, engine start/stop) are disabled
  when `enable_commands` is off and only exposed for capabilities the API
  reports as supported. Treat the SPIN as sensitive: it is redacted from
  diagnostics and never logged.

## Repository data audit

The repository is audited before/after changes so no personal or
account-derived secrets are published:

- No `.env`, `session.json`, `options.json`, cookies, HAR captures, APK/APKS
  binaries, DEX/Hermes bundles, decompiled dumps, SQLite databases or session
  notes are tracked. `.gitignore` blocks these artifacts, and git history is
  scanned for them.
- All test fixtures use synthetic VINs, plates, e-mails (`@example.test`),
  identifiers and placeholder tokens; see `tests/fixtures/README.md`.
- CI workflows do not reference repository secrets; they only run lint/tests,
  hassfest and the HACS action with the default GitHub token.
## App-embedded OAuth client credential

`custom_components/ha_meu_vw/vwlib/auth.py` keeps the OAuth client credential
that is embedded in the public Meu VW Android APK (`br.com.vw.connected.car`)
as `EMBEDDED_CLIENT_SECRET`. It is kept, deliberately, so a user only has to
enter their Meu VW e-mail and password during onboarding. This is a **public
app credential already distributed inside the Android app bundle**, not a
user secret; the literal is not repeated in documentation. It can be
overridden with the `client_secret` option if VW rotates it.

This repository contains no user passwords, access/refresh/ID tokens, session
cookies, SPINs, real VINs, real account e-mails, APK binaries or decompiled
dumps. User credentials/tokens/SPINs are stored only in Home Assistant config
entries (or add-on `/data/session.json`, mode `0600`) and are redacted from
diagnostics/logs.
