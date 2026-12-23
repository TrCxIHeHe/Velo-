# Dock QR scanner: GROW GM803-L

> **Historical: superseded by the GROW GM861S** ([qr-scanner-gm861s.md](qr-scanner-gm861s.md)). The current firmware does not support the GM803-L. Do not apply this document's zone settings to a GM861S: on the GM861S, zone `0x0003` bit 0 means something different, and setting it would leave setup codes enabled.

**Audience:** firmware developers and whoever installs or tests a dock.
**Code:** `firmware/esp32_s3/s3_gateway/velo_scanner.h` (portable, host-tested) and `s3_gateway.ino`.
**Source:** the GM803 user manual (hubtronics.in/docs/GM803.pdf), sections 1–3 and 10.

The dock reads the rider's ride QR with a GM803-L module, which decodes it on the module. Only the decoded text reaches the ESP32-S3, and no image leaves the dock. The S3 sends the token to `POST /api/v1/rides/confirm`, signed with its device key ([device-identity-and-auth.md](device-identity-and-auth.md)).

The scanner has no identity of its own. Device authentication and dock binding are entirely the S3's signature. Ride-token validity (60 s lifetime, single use, correct dock) is checked only by the backend.

## Module
| Property | Value |
|---|---|
| Supply | 3.3 V, up to 70 mA, about 6 mA standby, about 250 ms start-up |
| Interface | TTL-232 UART, 9600 8N1 (factory default, kept) |
| Reading distance | 7–50 cm (L lens), 640×480 sensor |
| Codes | QR Code, Data Matrix, PDF417 and 1D codes |
| Screens | Reads codes on paper or screen; the manual's window design uses a 5.2-inch phone QR as its reference |
| Output | Decoded text, followed by CR by default |
| Size, temperature | 26 × 20 mm; −20 to +60 °C |

Wiring: module TXD to S3 GPIO18, module RXD to S3 GPIO17, 3.3 V and GND.

## Configuration commands (manual §10)
| Command | Bytes |
|---|---|
| Read zone | `7E 00 07 01 <addrH> <addrL> <count> <crcH> <crcL>` |
| Write zone | `7E 00 08 <n> <addrH> <addrL> <data…> <crcH> <crcL>` |
| Save zones to flash | `7E 00 09 01 00 00 00 DE C8` |
| Heartbeat | `7E 00 0A 01 00 00 00 30 1A` |
| Reply | `02 00 00 <len> <data…> <crcH> <crcL>` (`03 00 …` for heartbeat) |

- **CRC:** CRC-CCITT (polynomial 0x1021, initial value 0, most significant bit first). It covers every byte after the two head bytes.
- **No reply:** a command with a bad CRC, or an unknown one, gets no reply.
- **Inter-byte limit:** the module drops a command whose bytes are more than 400 ms apart.

The host tests check the builders and the CRC byte for byte against every example in the manual.

## Settings the firmware enforces at every boot
| Zone | Bits | Value | Why |
|---|---|---|---|
| `0x0003` | bit 0 | 1 = setup codes **off** | **Security.** With setup codes on (the factory default), anyone could show the scanner a configuration QR and change or disable it. This is set first. |
| `0x0000` | bits 1–0 | `10` = continuous mode | Reads whenever a code is in view, with no trigger wiring |
| `0x000D` | bits 1–0 | `00` = serial output | Text goes to the UART, not USB |
| `0x0013` | all | `0x80 \| 30`: same-code delay on, 3.0 s | Fewer repeated reads of the same phone |

How the firmware applies them:
- **Read-modify-write:** each zone is read, only the bits above are changed, and the result is read back to verify it.
- **Save only on change:** the table is saved to the module's flash only when something changed, so it is not rewritten at every boot.
- **Fail closed:** if any step fails, the S3 marks the scanner not configured and discards everything it outputs. It sends nothing, retries every 30 s, and `scanner reconfigure` retries at once.

**To check on the bench:** the manual's zone table is badly laid out in the PDF. These bit positions come from the manual's text and match the GROW GM6x family. The read-back proves a value was stored, not what it does. The bench checks below confirm the behaviour.

## What the S3 does with each line
1. **Read a line.** A line ends at CR or LF, or after 200 ms of silence. A line over 128 bytes, or one containing non-printable bytes, is discarded whole, and reading carries on with the next line.
2. **Check the format.** The text must match `rt2_` followed by exactly 22 characters from `[A-Za-z0-9_-]`, the backend's token format. Anything else, such as a URL or another app's QR, is ignored on the dock. Because of this check, the token needs no JSON escaping.
3. **Check for repeats** (`TokenGate`):

   | Situation | What happens |
   |---|---|
   | Same token after a final answer (`SUCCESS`, `TOKEN_REJECTED`, `REQUEST_REJECTED`) | Ignored for 10 s |
   | Same token after a temporary failure (network or backend down, clock not synced) | Retried after 3 s |
   | Any token after `AUTH_FAILED`, `RATE_LIMITED` or `NOT_PROVISIONED` | Held off for 15 s |
   | A different token | Never held up by an earlier rider's token, except during a hold-off |

4. **Send** a signed `POST /api/v1/rides/confirm` with the body `{"ride_token": "...", "dock_id": "<VELO_DOCK_ID>"}`.
   - The console shows only the token's last 4 characters, the HTTP status and the error code.
   - It never shows the full token, the nonce or the signature.

## Results
| Backend answer | Result | Final? |
|---|---|---|
| 200 | `SUCCESS` | yes |
| `RIDE_*`, `VEHICLE_*`, `FARE_*`, `WALLET_*`, other 401/409 | `TOKEN_REJECTED` | yes |
| 400, 411, 413, 415, 422 | `REQUEST_REJECTED` | yes |
| 429 | `RATE_LIMITED` | no (15 s hold-off) |
| Transport error, 5xx, `HARDWARE_DISABLED` | `BACKEND_UNAVAILABLE` | no |
| `DEVICE_AUTH_TIMESTAMP_INVALID`, or no NTP time yet | `CLOCK_NOT_SYNCED` | no (NTP restarted) |
| Other `DEVICE_*` | `AUTH_FAILED` | no (15 s hold-off) |
| No device key | `NOT_PROVISIONED` | no (15 s hold-off) |

Mapping: `velo_backend_result.h`, tested in `firmware/tests/test_device_auth.cpp`.

## Bench checks still required
Host tests and compilation do not show that the hardware works. On a real S3 and GM803-L, against a development backend with `HARDWARE_ENABLED=true`, check each of the following:

1. **Boot.** The log shows `[SCANNER] Configured`. On first boot it also shows the zone changes and `Settings saved`. A second boot changes nothing.
2. **Setup codes off.** A GM803 configuration barcode from the manual has no effect. Check this right after boot and after a power cycle.
3. **Bit positions.** Continuous mode, serial output and the same-code delay behave as described.
4. **Phone screens.** The app's ride QR is read at 10–40 cm, at low and high screen brightness and in daylight. Record the success rate and the time taken.
5. **Ride confirmed.** The result is `SUCCESS` and the ride starts.
6. **Rejections.**
   - A non-ride QR is ignored locally.
   - A reused token returns `RIDE_TOKEN_REUSED`, then is suppressed.
   - A wrong `VELO_DOCK_ID` returns 403.
   - A deactivated device returns `AUTH_FAILED`.
7. **Fault recovery.**
   - Unplug the scanner: the boot log shows `NOT CONFIGURED`, and the S3 recovers after it is reconnected.
   - Garbage on the UART is discarded without crashing.
8. **Power.** The 3.3 V supply stays stable while WiFi transmits during a read.
9. **Soak.** Run for 24 h with no memory growth.
