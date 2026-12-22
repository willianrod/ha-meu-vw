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
