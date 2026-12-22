# Contributing

Thanks for helping improve **ha-meu-vw**, a Home Assistant custom integration
for the Brazilian **Meu VW** app (`br.com.vw.connected.car`).

## Ground rules

- **No secrets, no APK binaries, no decompiled dumps** in the repository. Keep
  `.apk`, `.dex`, `.hasm`, `.bundle`, decompiled sources and account tokens in
  `/tmp` or another local directory outside the checkout. `.gitignore` already
  blocks the common extensions; do not force-add them.
- **No fabricated API endpoints or payloads.** If a behaviour is inferred from
  reverse engineering rather than confirmed live, say so in comments, tests and
  `docs/API-RESEARCH.md`, and mark the test fixture as constructed.
- **One change at a time**, with tests and a clear commit message
  (`feat: ...`, `fix: ...`, `docs: ...`, `test: ...`).
- Do not commit a `session.json` or real VIN/e-mail/token in fixtures; use
  synthetic values.

## Development setup

Python 3.13+ is required (Home Assistant 2026.2+ requires Python >= 3.13.2).

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements_test.txt

# For the Home Assistant runtime tests (config flow, entities, services):
pip install pytest-homeassistant-custom-component

# Unit + fixture tests (no Home Assistant required; HA tests skip automatically):
pytest

# Home Assistant runtime tests (config flow, entities, services, diagnostics):
pytest tests/test_ha_integration.py tests/test_interactive_auth.py
```

`tests/test_vehicle_fixtures.py` drives the client against the synthetic
vehicle shapes in `tests/fixtures/vehicle_models/` (ICE/flex, SUV/TSI, GTI,
pickup, BEV, PHEV and legacy/sparse model); `tests/test_commands.py` covers
remote commands, SPIN, pairing and terms request shapes; `tests/addon/` covers
the optional Supervisor add-on.

Lint and type-check:

```bash
ruff check .
ruff format --check .
mypy custom_components/ha_meu_vw/vwlib
```

### Supervisor add-on tests

The optional add-on vendors a copy of `custom_components/ha_meu_vw/vwlib`
inside `addon/app/vwlib` so the Supervisor build stays self-contained. After
editing the shared library, re-sync it:

```bash
./scripts/sync_vwlib.sh
pytest tests/addon
```

The add-on tests use `requests`, `paho-mqtt` and `pytest` only.

### Mock / debug runs

```bash
PYTHONPATH=addon/app python -m ha_meu_vw_addon --mock --once
```

The HACS integration also has a mock mode in the config flow (no credentials,
no network) for trying it in Home Assistant.

## Validation (HACS / hassfest)

CI runs `.github/workflows/tests.yml`, `.github/workflows/hassfest.yml` and
`.github/workflows/validate.yml`. To run the same official validators locally
(Docker required):

```bash
docker run --rm -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest
docker run --rm -e INPUT_GITHUB_TOKEN="$(gh auth token)" \
  -e INPUT_REPOSITORY="willianrod/ha-meu-vw" \
  -e INPUT_CATEGORY="integration" ghcr.io/hacs/action:main
```

HACS validation inspects the public GitHub repository (description, topics,
issues, license, release, `hacs.json`, manifest, brand assets), not just files
in the working tree. Keep `manifest.json` keys sorted (`domain`, `name`, then
alphabetical) and `version` in sync with the release tag.

## Reverse engineering / fixtures

`docs/API-RESEARCH.md` records the observed API contract and provenance
(APK versions, endpoints, confirmed vs. inferred). When adding support for a
new model or flow:

1. Cite the APK/version or live observation in `docs/API-RESEARCH.md`.
2. Add a synthetic fixture under `tests/fixtures/` (or `tests/addon/fixtures/`).
3. Add unit tests for parsing and capability derivation + an integration test
   if entities/services change.
4. Keep unknown models on the tri-state fallback path: missing capabilities
   must never crash setup or hide baseline telemetry.

## Home Assistant integration checklist

When adding an entity or service:

- Update `custom_components/ha_meu_vw/translations/en.json` and `pt-BR.json`
  (and `services.yaml`/`icons.json` for services).
- Add translations for every config-flow error/abort reason you return.
- Make entity availability honest: show `unknown`/`unavailable` instead of a
  fake `0` when the vehicle/API omits a field.
- Redact new secrets in `diagnostics.py`.
- Run `pytest` and the local hassfest validator before opening a PR.
