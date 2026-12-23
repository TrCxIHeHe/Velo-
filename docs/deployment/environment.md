# Backend environment variables

Every variable maps to a field of `Settings` in `backend/app/config.py`. The template is `backend/.env.example`, which holds placeholders only.

## How configuration is loaded and validated
- **Sources.** Precedence, highest first: process environment variables, then `backend/.env`, then the secrets directory.
- **Secrets directory.** When `SETTINGS_SECRETS_DIR` is set, any setting can be read from a file in that directory named after the setting, case-insensitive. For example, `/run/secrets/database_url` supplies `DATABASE_URL`, with surrounding whitespace stripped. The production compose file uses this with `/run/secrets`. `SETTINGS_SECRETS_DIR` itself must be a real process environment variable; it is not read from `.env`.
- **`ENVIRONMENT`** is one of `development`, `test`, `staging` or `production`. Any other value fails at startup.
- **`staging` and `production` are strict.** The process refuses to start if any secret is missing, weak, a known development value or a default. Startup errors name the variable but never print its value.
- **Secrets are `SecretStr`.** They print as `**********` in `repr`, `str`, `model_dump()` and logs.
- **Startup log.** At startup the backend logs a non-secret summary: environment, stage, payment provider, hardware and simulator flags, JWT key id and CORS origins.
- **Release gates.** Real hardware and real payments are never enabled by configuration alone. See [Release capabilities](#release-capabilities).

## Core
| Variable | Purpose | Default | staging / production rule |
|---|---|---|---|
| `ENVIRONMENT` | Selects validation strictness | `development` | Must be `staging` or `production` |
| `API_V1_PREFIX` | URL prefix for all routes | `/api/v1` | — |
| `DATABASE_URL` (secret) | asyncpg URL to PostgreSQL | local `postgres:postgres` URL | Must not be the default, and must not use the `postgres:postgres` credentials |
| `REDIS_URL` (secret) | Redis for ride-token replay and rate limiting | `redis://localhost:6379/0` | Must not be the default, and must include credentials (`redis://:<password>@host:6379/0`) |
| `CORS_ORIGINS` | Comma-separated exact browser origins | `*` | Exact origins only. `*` is refused. |

## Access tokens (JWT, RS256)
| Variable | Purpose | Default | staging / production rule |
|---|---|---|---|
| `JWT_PRIVATE_KEY` (secret) | PEM private signing key | none | Required (or `_FILE`). RSA, at least 2048 bits, and must match the public key. |
| `JWT_PUBLIC_KEY` | PEM public verification key | none | Required (or `_FILE`) |
| `JWT_PRIVATE_KEY_FILE` / `JWT_PUBLIC_KEY_FILE` | Paths to PEM files, for setups without a secrets directory. **Not used by the production compose file**, which supplies the keys as `/run/secrets/jwt_private_key` and `/run/secrets/jwt_public_key` through `SETTINGS_SECRETS_DIR`. | — | Set the inline value or the file for each key, never both |
| `JWT_KEY_ID` | `kid` header. Tokens with any other `kid` are rejected. | `ephemeral-dev` or `dev` | Required. Change it on every rotation. |
| `JWT_ALGORITHM` | Only `RS256` is accepted | `RS256` | — |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access token lifetime | `15` | — |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh token lifetime | `30` | — |
| `REFRESH_REUSE_GRACE_SECONDS` | Window after a rotation in which a same-device replay is rejected without revoking the family (0–60; 0 disables). A token can still rotate only once. | `10` | — |

In `development` and `test`, leaving both keys unset generates an **ephemeral in-memory key pair**, and tokens die with the process. No key pair exists in the source. The previously committed development key pair is compromised and must never be configured anywhere; see `docs/runbooks/secret-rotation.md`.

## Ride tokens (QR)
| Variable | Purpose | Default | staging / production rule |
|---|---|---|---|
| `RIDE_TOKEN_SECRET` (secret) | HMAC key for legacy ride JWTs | ephemeral random value in development and test | Required. At least 32 bytes, and not a known development value. |
| `RIDE_TOKEN_ALGORITHM` | Only `HS256` is accepted | `HS256` | — |
| `RIDE_TOKEN_TTL_SECONDS` | QR token lifetime | `60` | — |
| `VEHICLE_BATTERY_MIN_THRESHOLD` | Minimum battery (%) for a vehicle to be unlockable | `20` | — |

## Firebase
| Variable | Purpose | Default | staging / production rule |
|---|---|---|---|
| `FIREBASE_PROJECT_ID` | Firebase project | `your-project-id` | Must not be the placeholder |
| `FIREBASE_SERVICE_ACCOUNT_PATH` | Path to the service-account JSON (never commit it) | `./firebase-service-account.json` | The file must exist |
| `FCM_ENABLED` | Send push notifications | `true` | — |

## Wallet and pricing
| Variable | Purpose | Default |
|---|---|---|
| `WALLET_DEFAULT_CURRENCY` | Wallet currency | `INR` |
| `WALLET_MIN_RIDE_BALANCE` | Minimum balance (rupees) to start a ride | `20` |
| `PRICING_STRATEGY` | Fare strategy | `fixed_dock_pair` |

## Release capabilities
A real capability is enabled only when **all** of these hold:
1. Its prerequisites are implemented and tested. They are recorded in code, in `IMPLEMENTED_PREREQUISITES` in `backend/app/core/capabilities.py`. Stage 2 (HW-H01 to HW-H03) implements four of the five hardware prerequisites. `firmware_integration_tests` is still missing, so hardware stays refused in staging and production.
2. `RELEASE_STAGE` has reached the capability's stage.
3. Its approval id is set.

| Variable | Purpose | Default | Rule |
|---|---|---|---|
| `RELEASE_STAGE` | Release stage, 1–3. Never sufficient on its own. | `1` | — |
| `HARDWARE_RELEASE_APPROVAL_ID` | Reference to the signed-off hardware release approval | empty | Needed for hardware, together with stage 2 or later and the prerequisites |
| `REAL_PAYMENT_RELEASE_APPROVAL_ID` | Reference to the signed-off real-payment approval | empty | Needed for real payments, together with stage 3 and the prerequisites |
| `PAYMENTS_PROVIDER` | `disabled`, `simulated` or `razorpay` | `simulated` | `razorpay` is **refused in every environment** in this release |
| `HARDWARE_ENABLED` | Physical dock routes (`POST /rides/confirm`, `POST /docks/{id}/scan`) | `false` | **Refused in staging and production** in this release. Development and test may enable it only to run hardware-path tests. While it is false, those routes return 503 `HARDWARE_DISABLED` before the request body is read. |
| `DOCK_SIMULATOR_ENABLED` | Owner-only simulated unlock at demo docks | `false` | — |
| `DEVICE_AUTH_MAX_SKEW_SECONDS` | Accepted difference between a dock device's signed timestamp and server time. Nonces are remembered for twice this window plus 60 s. | `120` | 10–600 |
| `DEVICE_RATE_LIMIT_PER_MINUTE` | Signed hardware requests allowed per device, per route, per minute (all environments) | `30` | 1–600 |
| `DOCK_SCAN_MAX_IMAGE_BYTES` | Largest scan image, checked from `Content-Length` before the body is read | `204800` | 16 KiB–1 MiB |
| `DEMO_USER_ALLOWLIST` | Comma-separated user UUIDs and/or E.164 phones allowed to use simulation features in production. Ignored elsewhere. | empty | — |
| `SIMULATED_PAYMENT_MAX_ORDER_PAISE` | Largest single simulated top-up | `100000` (₹1,000) | Must be > 0 |
| `SIMULATED_PAYMENT_DAILY_CAP_PAISE` | Rolling 24 h cap on simulated top-ups | `500000` (₹5,000) | Must be ≥ the per-order maximum |
| `SIMULATED_ORDER_TTL_MINUTES` | Lifetime of a pending simulated order | `15` | 1–1440 |

## Razorpay (retained for Stage 3; cannot be enabled in this release)
| Variable | Purpose | Default |
|---|---|---|
| `RAZORPAY_KEY_ID` | Public key id | empty |
| `RAZORPAY_KEY_SECRET` (secret) | API secret | empty |
| `RAZORPAY_WEBHOOK_SECRET` (secret) | Webhook HMAC secret | empty |

Stage 1 production needs none of these, and setting them enables nothing.

## Generating secrets
In production every secret is a file under `/etc/velo` on the host, mounted at `/run/secrets/<name>` and loaded through `SETTINGS_SECRETS_DIR`. The files and their permissions are listed in `docs/deployment/production.md` §4 step 4: each file is mode `0444`, and `/etc/velo` is root-only with mode `0700`. Rotation is in `docs/runbooks/secret-rotation.md`. In production, do not use `JWT_PRIVATE_KEY_FILE` or `JWT_PUBLIC_KEY_FILE`; they are for setups without a secrets directory.

```bash
# JWT key pair (production: run as root inside /etc/velo, exact file names)
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out jwt_private_key
openssl rsa -in jwt_private_key -pubout -out jwt_public_key

# Ride token secret (production: written to /etc/velo/ride_token_secret)
python3 -c 'import secrets; print(secrets.token_urlsafe(48), end="")'
```
