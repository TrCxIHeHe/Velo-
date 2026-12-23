# Dock device identity and request authentication (HW-H01)

**Audience:** backend and firmware engineers, and the operators who provision docks.
**Status:** Stage 2, implemented. Physical hardware stays disabled (`HARDWARE_ENABLED=false`); see [Limitations](#limitations).

## Summary
- Each dock's ESP32-S3 gateway is a **registered device** bound to exactly one dock.
- The device holds an **ECDSA P-256 private key generated on the device itself**. The key is stored in NVS and never leaves the chip.
- The backend stores **public keys only**. The database holds no secret, so a database leak cannot be used to impersonate a dock.
- Every hardware request is **signed**. The signature covers the method, path, query, timestamp, a single-use nonce, the key id and the SHA-256 of the body.
- The backend resolves **which dock** is acting from the device registry. A dock id sent by the firmware, in the URL or the body, is only checked against the registry. It is never proof of identity.

## Why this design
| Option | Decision |
|---|---|
| Shared API key for all docks | Rejected. One leaked device compromises every dock. |
| Per-device HMAC secret | Rejected. The server must keep every secret usable, so the database (or a key-encryption key) becomes a secret store. |
| **Per-device ECDSA P-256 (chosen)** | The server holds public keys only. mbedTLS 3.6 in the ESP32-S3 Arduino core (3.3.11) supports P-256 with deterministic RFC 6979 signatures and hardware SHA. The backend already ships `cryptography`. |
| Mutual TLS client certificates | Deferred. It needs a private CA and certificate lifecycle tooling, and Caddy terminates TLS in front of the backend. |

## Data model
Migration `20261218_0001` (additive) creates two tables. Models are in `backend/app/models/device.py`.

**`dock_devices`**: `id`, `dock_id` (FK `docks`, RESTRICT), `name`, `hardware_serial` (optional, unique, informational only), `status`, and the timestamps `created_at`, `updated_at`, `activated_at`, `deactivated_at`, `revoked_at`, `last_seen_at`.
- `status` is one of `PENDING | ACTIVE | INACTIVE | REVOKED`.
- Partial unique index `uq_dock_devices_one_live_per_dock`: at most one non-revoked device per dock.

**`device_credentials`**: `id`, `device_id` (FK, RESTRICT), `key_id` (unique), `public_key_pem`, `algorithm` (`ECDSA_P256_SHA256`), `status` (`ACTIVE | REVOKED`), `created_at`, `expires_at` (optional), `revoked_at`, `last_used_at`.
- `key_id` is the lowercase hex SHA-256 of the DER SubjectPublicKeyInfo. Both sides compute it the same way.
- A CHECK keeps `status` and `revoked_at` consistent.

Lifecycle:

```
device:      PENDING ──activate──▶ ACTIVE ◀──activate── INACTIVE
                │                    │ ──deactivate──▶      │
                └────────── revoke ──┴──────────────────────┴──▶ REVOKED (terminal)
credential:  ACTIVE ──revoke──▶ REVOKED (terminal)      at most 2 ACTIVE per device
```

Activation requires at least one ACTIVE credential. Revoking a device revokes all of its credentials and frees the dock for replacement hardware.

## Provisioning a dock (production procedure)
1. Flash the S3 with a `config.h` for this dock (see [firmware/README.md](../../firmware/README.md)).
2. On the S3's USB serial console (115200), type `keygen`. The device prints its **key id** and **public key PEM**. It never prints the private key, and no command exports it.
3. An admin registers the device:
   ```http
   POST /api/v1/admin/devices
   Authorization: Bearer <admin JWT>
   {"dock_id": "<dock uuid>", "name": "dock-12-gw", "hardware_serial": "<eFuse MAC>", "public_key_pem": "<PEM from step 2>"}
   ```
   The response contains `credentials[0].key_id`. **Check that it equals the key id the device printed.** A mismatch means the key was mis-copied.
4. `POST /api/v1/admin/devices/{id}/activate`. The device is now accepted.
5. On the console, `status` should show the key id, `clock: synced`, and `tls config: root CA set`.

There is no shared or default credential. A device without a key sends nothing and logs `NOT_PROVISIONED` for every ride QR it reads.

### Development-only provisioning
`backend/scripts/dev_dock_device.py` exists so the endpoint can be exercised without hardware:
- `keygen` writes a local PEM key file (mode 0600, under the gitignored `backend/.device-keys/`).
- `register` inserts an ACTIVE device directly into the **local** database. It refuses unless `ENVIRONMENT` is `development` or `test`.
- `scan` sends a signed scan exactly as the firmware does. Plain HTTP is allowed to localhost only.

Limitation: the key file is an unencrypted private key on a developer's disk. It is a test credential and must never be registered for a production dock.

## Request signing contract (`VELO-ECDSA-P256-SHA256-V1`)
### Headers
| Header | Format |
|---|---|
| `X-Velo-Key-Id` | 64 lowercase hex |
| `X-Velo-Timestamp` | Unix seconds, decimal |
| `X-Velo-Nonce` | 32 lowercase hex (16 random bytes); never reused |
| `X-Velo-Content-SHA256` | 64 lowercase hex: SHA-256 of the exact body bytes (of the empty string when there is no body) |
| `X-Velo-Signature` | Standard base64 of the DER-encoded ECDSA signature |

### Canonical request
Eight ASCII fields joined by a single `\n`, with no trailing newline:

```
VELO-ECDSA-P256-SHA256-V1
POST                                   method, uppercased
/api/v1/rides/confirm                  raw path exactly as sent, no query
                                       raw query without '?', empty line if none
1766000000                             X-Velo-Timestamp
00112233445566778899aabbccddeeff       X-Velo-Nonce
<key id>                               X-Velo-Key-Id
<body sha256>                          X-Velo-Content-SHA256
```

The signature is ECDSA P-256 over SHA-256(canonical request).

Both implementations are tested against one shared vector, [firmware/tests/vectors/canonical_request_v1.txt](../../firmware/tests/vectors/canonical_request_v1.txt):
- backend: `tests/capabilities/test_per_dock_auth.py`
- firmware: `firmware/tests/test_device_auth.cpp`

Change the contract only by adding a new scheme version.

### Verification order (backend: `app/devices/auth.py`)
The checks run **before any body byte is read**:
1. **HTTPS.** In staging and production, a request whose scheme (from Caddy's `X-Forwarded-Proto`, trusted only from Caddy's fixed address) is not `https` gets 403 `DEVICE_HTTPS_REQUIRED`.
2. **Header syntax.** Any malformed header gets 401 `DEVICE_AUTH_INVALID`.
3. **Timestamp.** It must be within `DEVICE_AUTH_MAX_SKEW_SECONDS` (default 120) of server time, else 401 `DEVICE_AUTH_TIMESTAMP_INVALID`.
4. **Signature.** The credential is looked up by key id and the signature verified against its public key. Unknown key or bad signature: 401 `DEVICE_AUTH_INVALID`.
5. **Status.**
   - Revoked or expired credential, or revoked device: 401 `DEVICE_AUTH_INVALID`, the same answer as an unknown key.
   - `PENDING` or `INACTIVE` device: 403 `DEVICE_INACTIVE`.
6. **Nonce.** Redis `SET NX` of `velo:device_nonce:<key id>:<nonce>`, kept for 2 × skew + 60 s, which outlives any timestamp that could still be accepted.
   - Nonce already seen: 401 `DEVICE_AUTH_REPLAY`.
   - Redis unavailable: 503 `DEVICE_AUTH_UNAVAILABLE` (fail closed).
7. Then the route enforces its rate limit, reads the size-bounded body, and checks the body's SHA-256 against the signed digest. A mismatch gets 401 `DEVICE_AUTH_INVALID`.

Status checks run **after** signature verification. Someone without the device's key therefore learns nothing about a key's status, and authentication failures share one generic code and message. Specific reasons are logged server-side without signatures, nonces or bodies. Only a 16-character key-id prefix is logged.

Unauthenticated requests cause **no database writes** (no audit rows) and no disk writes.

## Credential rotation (no downtime)
1. Device console: `rotate begin`. This generates a pending key in NVS and prints its public key. The device keeps signing with the current key.
2. Admin: `POST /api/v1/admin/devices/{id}/credentials {"public_key_pem": "...", "expires_at": null}`. The device now has two ACTIVE credentials. A third is refused with 409 `DEVICE_CREDENTIAL_LIMIT`.
3. Device console: `rotate commit`. The device now signs with the new key.
4. Admin: `POST /api/v1/admin/devices/{id}/credentials/{old credential id}/revoke`.

`rotate abort` discards a pending key. Optional `expires_at` gives a credential a hard end date.

## Revocation and deactivation
| Situation | Action | Effect |
|---|---|---|
| Dock under maintenance | `POST …/deactivate`; later `…/activate` | 403 `DEVICE_INACTIVE` while inactive |
| One key suspected leaked | Rotate (above), then revoke the old credential | Old key gets 401 immediately |
| Device lost, stolen or replaced | `POST …/revoke` | Terminal. Every credential is revoked and the dock can be registered with new hardware. |

Every lifecycle change is written to `audit_logs` with the admin's user id. The actions are `DEVICE_REGISTERED`, `DEVICE_CREDENTIAL_ADDED`, `DEVICE_ACTIVATED`, `DEVICE_DEACTIVATED`, `DEVICE_REVOKED` and `DEVICE_CREDENTIAL_REVOKED`.

## Configuration
| Variable | Default | Purpose |
|---|---|---|
| `DEVICE_AUTH_MAX_SKEW_SECONDS` | `120` (10–600) | Accepted clock difference |
| `DEVICE_RATE_LIMIT_PER_MINUTE` | `30` (1–600) | Per device, per route, in all environments |
| `DOCK_SCAN_MAX_IMAGE_BYTES` | `204800` | Scan body cap, checked from `Content-Length` before reading |

There are no device secrets to configure on the server.

## Limitations
- **The private key in NVS is not encrypted** unless ESP32-S3 flash encryption and NVS encryption are enabled. Without them, someone with physical access can read the key from flash. Enabling them (eFuse, one-way) is part of the controlled hardware rollout (HW-H06, not implemented). Until then, treat physical access to a gateway as a possible key compromise and revoke.
- **Key generation randomness** comes from the ESP32 hardware RNG with WiFi running. The firmware starts WiFi before any key can be generated. This has not been measured on hardware.
- **Not yet verified on hardware:**
  - that mbedTLS's DER public-key encoding produces the same key id as the backend (provisioning step 3 checks this explicitly);
  - that mbedTLS's DER signatures verify on the backend;
  - NTP behaviour on the dock's network.
- **Redis is required.** Nonce and rate-limit state live in Redis, and device requests fail closed while it is down.
- `HARDWARE_ENABLED` remains refused in staging and production. The `firmware_integration_tests` prerequisite (hardware-in-the-loop tests in CI) is still missing.
