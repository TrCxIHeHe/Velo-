# Stage 2: HW-H01 to HW-H03 (device identity, dock QR reader, authenticated scans)

**Audience:** the team reviewing and planning the hardware rollout.
**Branch:** `feature/dock-vision`. **Not included:** HW-H04, HW-H05, HW-H06, real payments.

## What is done
| Item | Result | Specification |
|---|---|---|
| HW-H01 | Per-device ECDSA P-256 identity. Keys are generated on the device and only public keys are stored. Signed, replay-protected requests with a device registry bound to docks, and activation, deactivation, revocation and rotation. | [device-identity-and-auth.md](../hardware/device-identity-and-auth.md) |
| HW-H02 | **Superseded (2026-12-21).** The ESP32-CAM and its UART image protocol were replaced by a GROW GM803-L scanner that decodes the QR on the module. The S3 configures it at boot (setup codes off, continuous mode), reads its text with bounded, resynchronizing line framing, accepts only well-formed ride tokens, suppresses repeats and backs off on errors. | [qr-scanner-gm803.md](../hardware/qr-scanner-gm803.md) |
| HW-H03 | `POST /rides/confirm` (used by the dock firmware) and `POST /docks/{id}/scan` (image upload, kept but unused by current hardware): authenticated from headers before any body read. The dock comes from the registry; `Content-Length` is capped before reading; JPEG structure and dimensions are validated; per-device rate limits apply; no side effect happens before validation. | [dock-devices.md](../api/dock-devices.md) |

Capabilities now implemented: `per_dock_auth`, `credential_provisioning`, `dock_identity_binding` and `authenticated_camera_scan`. Still missing: **`firmware_integration_tests`**. So `HARDWARE_ENABLED` is still refused in staging and production, defaults to `false` everywhere, and the 503 gate is unchanged.

## Behaviour changes to know about
- **Dock hardware (2026-12-21):** each dock is an ESP32-S3 plus a GM803-L scanner. The S3 sends the decoded ride token in a signed `POST /rides/confirm`; no image leaves the dock. The ESP32-CAM sketch was reverted to its last committed version and retired. UART protocol v1 (`firmware/common/velo_uart_proto.h`, its copies, its 23 host tests and its spec) was removed. The backend is unchanged.
- `POST /rides/confirm` now requires a device signature. It previously trusted any caller with a ride token and was reachable only with hardware enabled.
- Scan requests must be signed, use `Content-Type: image/jpeg` exactly, and send a `Content-Length`.
- Rejected scan frames are **no longer written to `debug_scans/`**. Only frames that pass authentication and validation are stored. Retention and privacy of those images remain HW-H04.
- `verify_stage1_config.py` accepts the additive head `20261218_0001`. Its checks now read "no real-payment prerequisites" and "hardware prerequisites incomplete".
- The CI migration step expects head `20261218_0001`, and a new job, `firmware-host`, runs the firmware host tests.
- `firmware/esp32_s3/s3_gateway/s3_gateway.ino` no longer contains WiFi credentials or a backend host. They are in a gitignored `config.h`.

## Tests run (2026-12-18, Windows, Python 3.12, PostgreSQL 16, g++ 15 ucrt64)
| Suite | Result |
|---|---|
| Backend SQLite suite (`pytest`) | **510 passed**, 69 skipped (PostgreSQL-only). The baseline before this work was 426 passed. Re-run on 2026-12-21 after the scanner change: same result. |
| New capability modules | `test_per_dock_auth` 36, `test_credential_provisioning` 17, `test_dock_identity_binding` 7, `test_authenticated_camera_scan` 22 |
| PostgreSQL suite (`pytest -m postgres`) | **69 passed**, including 7 new migration tests (`tests/pg/test_migrations_stage2_devices.py`) |
| Alembic CLI | Fresh database upgraded to `20261218_0001 (head)`, downgraded to `20261212_0003`, upgraded again. Single head. |
| Ruff ratchet | 84 findings (baseline lowered from 85; no new findings) |
| Firmware host tests (2026-12-21) | Scanner: 6 tests, 1,092 checks, 0 failures (frames and CRCs match the GM803 manual's examples byte for byte). Auth/result: 4 tests, 38 checks, 0 failures. Mutation checks confirmed the tests catch a wrong CRC polynomial, a broken repeat window, a missing overlong-line discard, setup codes left on and non-printable input. |
| Live HTTP check | Backend under real uvicorn with PostgreSQL (Redis faked in-process): unsigned 401, signed and registered key 422 `QR_NOT_FOUND` (auth passed), wrong dock 403. |

## Firmware compilation (arduino-cli 1.2.0, ESP32 core 3.3.11, `--warnings all`)
| Sketch / config | Result |
|---|---|
| S3 (scanner firmware, 2026-12-21), `esp32s3:FlashSize=8M,PSRAM=enabled`, local `config.h` | OK. 998,834 B flash (76%), 47,012 B RAM (14%). No warnings. |
| S3 with `config.example.h` | OK (placeholder CA, so requests are refused at runtime) |
| S3 development plain-HTTP build | OK (921,070 B) |
| S3 with HTTPS 0 and no dev flag | Fails with `#error`, as intended |
| Retired CAM sketch (reverted to its last commit) | Still compiles (375,345 B); not used |

## Manual hardware tests still required
Compiling and passing host tests do **not** show that the hardware works. Before `firmware_integration_tests` can be claimed:

1. **Key generation and provisioning.**
   - Run `keygen` on a real S3.
   - Register the public key and confirm that the backend's `key_id` equals the device's. This proves mbedTLS and `cryptography` encode the SPKI identically.
2. **Signature acceptance.** Send a real signed `POST /rides/confirm` against a backend over HTTPS (ISRG Root X1). This proves mbedTLS DER signatures verify on the backend.
3. **NTP.** Check the time sync on the dock's network. Then force a clock-skew failure and observe `CLOCK_NOT_SYNCED` and the resync.
4. **GM803-L scanner.** Run the bench checks in [qr-scanner-gm803.md](../hardware/qr-scanner-gm803.md#bench-checks-still-required):
   - boot configuration;
   - configuration barcodes ignored;
   - the zone bit positions;
   - phone-screen reads at 10–40 cm;
   - fault recovery;
   - 3.3 V stability during WiFi transmit.
5. **Timing.** Confirm a confirm request (WiFi reconnect + TLS + HTTP, 38 s worst case) completes well inside the token's 60 s lifetime on the real network.
6. **Rotation** (`rotate begin` / `commit`) and **revocation** on a live device.
7. **Memory.** Heap headroom during a TLS handshake, and a long-run soak test (at least 24 h) for leaks and fragmentation.

## Known limitations
- The device private key in NVS is **unencrypted** without flash encryption and NVS encryption (eFuse). That is part of HW-H06.
- Redis is required for device requests (nonce and rate-limit store); they fail closed with 503 while it is down.
- Debug scan images (`DEBUG_SAVE_SCANS = True`) are still written by the backend's image endpoint for validated frames, with no retention policy (HW-H04). The scanner firmware sends no images, so this applies only if that endpoint is used.
- `backend/scripts/test_scan.py` sends unsigned requests and now receives 401. `scripts/dev_dock_device.py scan` replaces it for local testing.
- Hardware-in-the-loop CI (`firmware_integration_tests`) does not exist yet.
- The Stage 2 funding decision (HARDWARE rides pay from the REAL fund, which stays at 0 until Stage 3) is still open ([stage1-deferred.md](stage1-deferred.md)).

## Not implemented (confirmed)
- **HW-H04** (image privacy and diagnostic storage controls): not implemented. With on-module decoding, docks no longer send images.
- **HW-H05** (physical lock / solenoid integration): not implemented. `ENABLE_SOLENOID` is still 0 and the lock block is carried over unchanged, now reached only on `SUCCESS` for a token that passed the repeat filter.
- **HW-H06** (controlled hardware rollout): not implemented.
- Razorpay and real payments: not implemented. Wallet and simulated flows are unchanged.
