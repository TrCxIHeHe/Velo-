# Stage 1 baseline (before implementation)

Recorded 2026-12-12, before any Stage 1 change.

| Item | Value |
|---|---|
| Branch | `feature/dock-vision` |
| HEAD | `f8752739c7a1b6db984e398bbd5ed2bf15944e32` |
| Working tree | One pre-existing uncommitted change: `firmware/esp32_s3/s3_gateway/s3_gateway.ino` (3 lines changed). It is out of scope and left untouched. |
| Alembic head | `20261013_0001` |

## Backend tests (SQLite, `ENVIRONMENT=test`)
`venv/Scripts/python -m pytest -q` reported **210 passed, 0 failed** in 93.5 s.

## Backend lint
`ruff check app tests` was run with ruff 0.16.10. No project ruff config exists, and `--isolated` gives the same result. CI installs ruff unpinned, so it uses the same default rules.

The run reported **120 findings**, 65 of them auto-fixable:

| Rule | Count |
|---|---|
| I001 unsorted-imports | 37 |
| RUF059 unused-unpacked-variable | 26 |
| F401 unused-import | 15 |
| F821 undefined-name | 10 (all are SQLAlchemy string-annotation relationship names in `app/models/*`, not runtime errors) |
| DTZ001 datetime without tzinfo | 7 |
| UP045 Optional annotation | 6 |
| C408 unnecessary collection call | 6 |
| RUF100 unused noqa | 4 |
| BLE001 blind except | 2 |
| B017, DTZ005, UP035, B008, PYI041, RUF046, RUF022 | 1 each |

In CI, lint is currently non-blocking (`continue-on-error: true`).

## Flutter (`scooter/`, Flutter 3.44.4)
- `flutter analyze` reported **10 issues**:
  - 8 × `avoid_print` (`auth_providers.dart:42,46,49,55,59,63`; `main.dart:9,13`);
  - 1 × `prefer_initializing_formals` (`test/ride_tracking_screen_test.dart:29`);
  - 1 × `unused_import` warning (`test/widget_test.dart:1`).
- `flutter test` reported **52 passed, 0 failed**.

## PostgreSQL
The local Docker engine is not running, so the PostgreSQL integration tests cannot run locally until Docker Desktop is started.
