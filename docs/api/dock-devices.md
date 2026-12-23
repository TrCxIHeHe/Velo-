# Dock device API (Stage 2: HW-H01, HW-H03)

**Audience:** backend, firmware and admin-tool developers.
**Base:** `/api/v1`. Every response uses the standard envelope (see [common.md](common.md)).
**Request signing:** [device-identity-and-auth.md](../hardware/device-identity-and-auth.md).

The dock firmware (ESP32-S3 with a GM803-L scanner, see [qr-scanner-gm803.md](../hardware/qr-scanner-gm803.md)) decodes the ride QR on the dock and calls **`POST /rides/confirm`**. `POST /docks/{dock_id}/scan` (image upload, decoded by the backend) stays available but no current dock hardware uses it.

Both hardware routes still return **503 `HARDWARE_DISABLED` before the request body is read** whenever `HARDWARE_ENABLED=false`. That is the default, and staging and production refuse to start with it set to true in this release.

## POST /docks/{dock_id}/scan (signed by the dock device)
**Body:** raw JPEG.

**Headers:**
- `Content-Type: image/jpeg`
- `Content-Length` (required)
- the five `X-Velo-*` signing headers

**Processing order.** Nothing is stored, decoded or written to the database until steps 1–8 have passed.
1. Device authentication from headers only.
2. `{dock_id}` must equal the authenticated device's registered dock.
3. Per-device rate limit: `DEVICE_RATE_LIMIT_PER_MINUTE` per one-minute window.
4. `Content-Type` must be `image/jpeg`.
5. `Content-Length` is required and must be ≤ `DOCK_SCAN_MAX_IMAGE_BYTES` (200 KiB). This is checked before reading.
6. The body is read up to the declared length. The stream is cut off if it exceeds that length or ends early.
7. The body's SHA-256 must equal the signed `X-Velo-Content-SHA256`.
8. JPEG structure and dimensions:
   - SOI, a valid segment chain and EOI; only `0x00` padding may follow EOI;
   - one baseline, extended or progressive 8-bit frame header with 1 or 3 components, placed before SOS;
   - 160×120 ≤ size ≤ 1600×1200.
9. Side effects begin: `last_seen_at` is updated, debug images are written, the QR is decoded, the ride is confirmed **at the registry's dock**, and the outcome is audited with `device=<id>`.

**Responses**
| Status | Code | Meaning |
|---|---|---|
| 200 | — | Ride confirmed (`data` = ride) |
| 400 | `REQUEST_BODY_INCOMPLETE` | Body shorter or longer than `Content-Length` |
| 401 | `DEVICE_AUTH_INVALID` | Missing or malformed headers, unknown or revoked key or device, bad signature, body digest mismatch |
| 401 | `DEVICE_AUTH_TIMESTAMP_INVALID` | Clock outside ±`DEVICE_AUTH_MAX_SKEW_SECONDS` |
| 401 | `DEVICE_AUTH_REPLAY` | Nonce already used |
| 403 | `DEVICE_INACTIVE` | Device is `PENDING` or `INACTIVE` |
| 403 | `DEVICE_DOCK_MISMATCH` | URL dock ≠ registered dock |
| 403 | `DEVICE_HTTPS_REQUIRED` | Plain HTTP in staging or production |
| 411 | `REQUEST_LENGTH_REQUIRED` | No valid `Content-Length` (for example chunked) |
| 413 | `DOCK_SCAN_IMAGE_TOO_LARGE` | Declared length > limit |
| 415 | `DOCK_SCAN_INVALID_CONTENT_TYPE` | Not `image/jpeg` |
| 422 | `DOCK_SCAN_IMAGE_TOO_SMALL` | < 1 KiB |
| 422 | `DOCK_SCAN_INVALID_IMAGE` | Not a supported, well-formed JPEG |
| 422 | `DOCK_SCAN_INVALID_DIMENSIONS` | Outside 160×120 – 1600×1200 |
| 422 | `DOCK_SCAN_QR_NOT_FOUND` | Valid image, no QR decoded |
| 401/409 | `RIDE_TOKEN_*`, `RIDE_DOCK_MISMATCH`, `RIDE_DOCK_IS_DEMO`, `VEHICLE_UNAVAILABLE`, … | QR decoded; the ride token was refused (unchanged Stage 1 codes) |
| 429 | `DEVICE_RATE_LIMITED` | With a `Retry-After` header |
| 503 | `HARDWARE_DISABLED` | Hardware gate (before anything else) |
| 503 | `DEVICE_AUTH_UNAVAILABLE` | Redis (nonce or rate-limit store) unavailable; fails closed |

The per-IP slowapi limit (20/min, production only) also still applies.

## POST /rides/confirm (signed by the dock device)
**Body:** JSON `{"ride_token": "...", "dock_id": "<uuid>"}`, at most 4 KiB.

The same authentication, rate limiting (separate bucket), bounded body and digest checks apply. `dock_id` must equal the device's registered dock, otherwise 403 `DEVICE_DOCK_MISMATCH`. A malformed body returns 422 `VALIDATION_ERROR` *after* authentication. Ride outcomes are unchanged from Stage 1.

## Admin device registry (ADMIN role)
All routes are under `/admin/devices`. Without a token they return 401; with a non-admin token they return 403 `AUTH_FORBIDDEN`. Responses contain lifecycle metadata and `key_id`s only, never key material.

| Method and path | Body | Result |
|---|---|---|
| `POST /admin/devices` | `{dock_id, name, hardware_serial?, public_key_pem?}` | 201 device (`PENDING`) |
| `GET /admin/devices?dock_id=` | — | List |
| `GET /admin/devices/{id}` | — | Device with its credentials |
| `POST /admin/devices/{id}/activate` | — | `ACTIVE`; needs ≥ 1 active credential |
| `POST /admin/devices/{id}/deactivate` | — | `INACTIVE` |
| `POST /admin/devices/{id}/revoke` | — | `REVOKED` (terminal); all credentials revoked |
| `POST /admin/devices/{id}/credentials` | `{public_key_pem, expires_at?}` | 201; at most 2 active (rotation) |
| `POST /admin/devices/{id}/credentials/{cid}/revoke` | — | Credential `REVOKED` |

**Device object:** `id`, `dock_id`, `name`, `hardware_serial`, `status`, `created_at`, `updated_at`, `activated_at`, `deactivated_at`, `revoked_at`, `last_seen_at`, `credentials[]`.

**Credential object:** `id`, `key_id`, `algorithm`, `status`, `created_at`, `expires_at`, `revoked_at`, `last_used_at`.

**Errors**
- `DOCK_NOT_FOUND` (404)
- `DEVICE_NOT_FOUND` (404)
- `DEVICE_CREDENTIAL_NOT_FOUND` (404)
- `DEVICE_PUBLIC_KEY_INVALID` (400): not a PEM P-256 public key
- `DEVICE_DOCK_TAKEN` (409): the dock already has a non-revoked device
- `DEVICE_SERIAL_TAKEN` (409)
- `DEVICE_CREDENTIAL_EXISTS` (409): the key is already registered
- `DEVICE_CREDENTIAL_LIMIT` (409)
- `DEVICE_INVALID_STATE` (409): revoked device, activation without a credential, or `expires_at` in the past
