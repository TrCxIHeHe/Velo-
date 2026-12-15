# Stage 1, step 10 report: CI (S-H13)

**Plan step:**
- triggers; a PostgreSQL job and migration jobs;
- blocking ruff;
- Gitleaks: a blocking scan of new commits plus a full-history report;
- pip-audit; Flutter; the compose check;
- actions pinned to commit SHAs.

**Gate:** workflow lint (`actionlint`). **Met:** `actionlint` v1.7.12, which includes shellcheck of the `run:` scripts, reports **0 problems**.

## Verification run locally
The workflow has not run on GitHub yet. Nothing has been pushed.

| Job | Replayed locally | Result |
|---|---|---|
| `backend-unit` | `pytest` (SQLite) | 416 passed, 62 PostgreSQL tests skipped (same as step 7) |
| `backend-postgres` | `pytest -m postgres` against PostgreSQL 16 | 62 passed. The fresh `alembic upgrade 20261212_0003` passed in step 7. |
| `lint` | `python scripts/ci_ruff_ratchet.py` | Passes. Baseline 85 findings. |
| `flutter` | `flutter analyze` and `flutter test` | **No issues found**; 78 passed |
| `compose-check` | `docker compose … config` (prod and dev) plus the ports assertion | Valid; only `caddy` publishes ports |
| `gitleaks` (blocking) | gitleaks v8.30.1 on `f875273..HEAD` with `.gitleaks.toml` | **No leaks found** |
| `gitleaks-history` (report-only) | Full history | 3 findings, explained below |
| `security` (report-only) | `pip-audit -r requirements/prod.txt` | Vulnerable dependencies reported, explained below |

## What was done, and how

### [.github/workflows/ci.yml](../../.github/workflows/ci.yml) (rewritten)
**Triggers:**
- push to `main`, `integration/main`, `Trcxi-TrackB` and `feature/**`;
- every `pull_request`.

`permissions: contents: read`, and superseded runs on the same ref are cancelled.

**Pinning:** every action is pinned to a full commit SHA, resolved with `gh api`:
- `actions/checkout` v7.0.1;
- `actions/setup-python` v7.1.0;
- `actions/upload-artifact` v7.0.2;
- `subosito/flutter-action` v2.24.0.

Container images are pinned by digest: `postgres:16-alpine` and `gitleaks` v8.30.1. Flutter is pinned to 3.44.4 and ruff to 0.16.10.

**Fixes from the plan:**
- The stale `JWT_SECRET` and the known `RIDE_TOKEN_SECRET` are removed. CI needs **no secrets**, because tests generate their own keys.
- `cache-dependency-path: backend/requirements/*.txt` is set.
- `libzbar0` is installed for the QR decoding tests.

**Jobs:**

| Job | What it does | Blocking |
|---|---|---|
| `backend-unit` | SQLite suite with coverage | yes |
| `backend-postgres` | PostgreSQL 16 service. Three steps: (1) `alembic upgrade 20261212_0003` on an empty database and assert that is the head; (2) the migration and invariant tests (upgrade from `20261013_0001` with seeded legacy data, pre-flight aborts, backup sets, downgrades, every constraint); (3) the full `pytest -m postgres` suite (locks, races, rollback, refresh). | yes |
| `lint` | Ruff **ratchet** | yes |
| `flutter` | `flutter analyze`, which must be clean (`avoid_print` is an error), plus `flutter test` | yes |
| `compose-check` | Prod and dev compose files validate; a Python assertion that only `caddy` publishes ports | yes |
| `gitleaks` | Blocking scan of the commits new to the push or PR. PR: `base..head`. Push: `before..sha`. New branch: `origin/<default>..sha`. | yes |
| `gitleaks-history` | Full-history scan with a redacted JSON report uploaded as an artifact | **report-only**, by decision |
| `security` | `pip-audit` of the production requirements, as a markdown artifact | **report-only** |

### Ruff ratchet ([scripts/ci_ruff_ratchet.py](../../backend/scripts/ci_ruff_ratchet.py) and [ruff-baseline.json](../../backend/ruff-baseline.json))
- The plan says lint becomes blocking "only after the baseline issues are fixed (no mass reformatting)". Rather than leave lint non-blocking until then, CI **blocks any rule whose count rises** above the committed per-rule baseline.
- `--update` lowers the baseline when findings are fixed, so the count can only go down.
- Ruff is pinned in `requirements/dev.txt` (`ruff==0.16.10`), so counts are reproducible.
- **Baseline: 85 findings, down from 120 at step 0.** Each Stage 1 step removed some.

### Gitleaks ([.gitleaks.toml](../../.gitleaks.toml))
- Uses the default rule set in full. There is **no `.gitleaksignore`, no fingerprint suppression and no history rewrite.**
- **One narrow content allowlist.** Commit `44f661c` (steps 0–2) wrote a commented example into `backend/.env.example` whose PEM body is the literal text `<placeholder>`. The `private-key` rule matched it, so the blocking scan would otherwise fail on an already-committed, non-secret line.
  - The allowlist matches only that exact placeholder pattern, only in that file. It cannot match a real key.
  - The placeholder itself is rewritten so it no longer looks like a PEM.

### Flutter
To make `flutter analyze` blocking, the 2 remaining baseline issues are fixed. Both are in test files:
- `test/widget_test.dart`: an unused import;
- `test/ride_tracking_screen_test.dart`: an initializing formal.

## Findings to act on (report-only jobs)
1. **Full-history gitleaks, 3 findings:**
   - `private-key` in `backend/app/config.py` (history): the pre-Stage-1 development key. It is **expected**: documented as compromised in `docs/runbooks/secret-rotation.md`, and must not be configured anywhere. Recorded in the release checklist.
   - `gcp-api-key` in `scooter/android/app/google-services.json` and in `scooter/lib/firebase_options.dart`: Firebase **client** API keys. Firebase ships these to every client by design, so they aren't secret, but they should be **restricted** in Google Cloud (Android package and SHA-1 restriction, and an API allowlist). Added to the checklist and the deferred list.
2. **pip-audit:** advisories against packages in `requirements/prod.txt`. Each is fixed in a newer release, except `ecdsa`, where pip-audit lists no fixed version.

   | Package | Version | Advisories | Pulled in by |
   |---|---|---|---|
   | `pillow` | 10.4.0 | 53 | direct dependency |
   | `pyasn1` | 0.4.8 | 8 | via `python-jose` |
   | `starlette` | 0.47.3 | 6 | via `fastapi` |
   | `orjson` | 3.11.9 | 3 | direct dependency |
   | `python-jose` | 3.4.0 | 1 | direct dependency |
   | `ecdsa` | 0.19.2 | 1 | via `python-jose` |

   Upgrading `fastapi`/`starlette` and replacing `python-jose` are framework changes. They are listed as Medium items in `stage1-deferred.md` rather than done inside this hardening release. The job stays report-only, as decided.

## Deviations
1. **`Trcxi-TrackB` is added to the push triggers.** It is the repository's integration and PR base branch, so CI also runs after merges there.
2. **Lint blocks via a ratchet, not a full clean.** This is the plan's intent ("blocking only after the baseline issues are fixed") applied safely: new findings block today, and the remaining 85 can be fixed incrementally.
3. **The `.gitleaks.toml` content allowlist** described above. It is a content pattern for one placeholder, not a fingerprint suppression.
4. **Gitleaks runs from its container image (pinned digest), not `gitleaks-action`.** The action needs a paid license for organisation repositories.

## Not verified
- **A real GitHub Actions run.** Nothing has been pushed. Watch the first run in particular for:
  - the Flutter SDK download;
  - the `libzbar0` install;
  - the push-range logic of the gitleaks job on a branch's first push.
