# Dock QR scanner: GROW GM861S

**Audience:** firmware developers and whoever installs or tests a dock.
**Code:** `firmware/esp32_s3/s3_gateway/velo_scanner.h` (portable, host-tested) and `s3_gateway.ino`.
**Source:** *GM861S Bar Code Reader Module User Manual* V1.1 (May 2023), Hangzhou Grow Technology. Section numbers (§) refer to that manual.
**Replaces:** [qr-scanner-gm803.md](qr-scanner-gm803.md), which documents the earlier GM803-L module and is kept for history.

The dock reads the rider's ride QR with a GM861S module. The module decodes the QR itself, so only the decoded text reaches the ESP32-S3 and no image leaves the dock. The S3 sends the token to `POST /api/v1/rides/confirm`, signed with its device key ([device-identity-and-auth.md](device-identity-and-auth.md)).

The scanner has no identity of its own. Device authentication and dock binding come entirely from the S3's signature. Only the backend checks whether a ride token is valid (60 s lifetime, single use, correct dock).

## Module
| Property | Value |
|---|---|
| Supply | 3.3 V DC. Up to 70 mA, about 6 mA standby. Start-up takes about 250 ms. Ripple must stay at or below 50 mV peak-to-peak (§1.3.2). |
| Power cycling | Wait at least 2 s after power-off before powering it on again. Never plug or unplug the cable while it is powered (§1.3.1). |
| Interface | TTL-232 UART, 9600 bps, 8 data bits, no parity, 1 stop bit, no flow control (§2.1). These are the factory defaults and the firmware keeps them. |
| Connector | 1.0 mm, 6 pins (§1.4) |
| Output | The decoded text, followed by CR by default (§7.6) |

## Pinout and wiring
| GM861S pin | Signal | Connect to |
|---|---|---|
| 1 | D+ (USB) | **leave unconnected** |
| 2 | D− (USB) | **leave unconnected** |
| 3 | GND | ESP32-S3 GND |
| 4 | RXD (module receives) | ESP32-S3 **GPIO17** (UART TX) |
| 5 | TXD (module sends) | ESP32-S3 **GPIO18** (UART RX) |
| 6 | VCC | stable 3.3 V supply |

USB and RS-232 are not used. TTL levels are 3.3 V, the same as the ESP32-S3, so the two connect directly with no level shifter.

## Commands the firmware uses
All of these are documented in the manual. The host tests check every builder byte for byte against the manual's examples.

| Purpose | Bytes | § |
|---|---|---|
| Heartbeat | `7E 00 0A 01 00 00 00 30 1A` → `03 00 00 01 00 33 31` | 2.1.2 |
| Read zone | `7E 00 07 01 <addrH> <addrL> <count> <crcH> <crcL>` → `02 00 00 <len> <data…> <crc>` | 10.2 |
| Write zone | `7E 00 08 <n> <addrH> <addrL> <data…> <crcH> <crcL>` → `02 00 00 01 00 33 31` | 10.3 |
| Save zone table to flash | `7E 00 09 01 00 00 00 DE C8` → `02 00 00 01 00 33 31` | 10.4 |
| Close setup codes | ASCII text `_SET_CODE_OFF`, then the save command | 1.6 |

- **CRC (§10.1).** CRC-CCITT: polynomial 0x1021, initial value 0, most significant bit first, no final inversion. It covers Types, Lens, Address and Datas, which is every byte after the `7E 00` head. The manual allows `AB CD` in place of a real CRC; the firmware never uses it.
- **No reply.** A command with a bad CRC, an unknown command, or a command whose bytes are more than 400 ms apart gets no reply.
- **Volatile writes.** Zone writes take effect at once but are lost at power-off until saved (§10.3).
- **Whole-table save.** A save always writes the whole zone table (§10.4). The firmware therefore saves once, at the end, and only when something changed.

### `_SET_CODE_OFF` (§1.6, added in manual V1.1)
The manual says:

> If need disable setting code function:
> 1. Send serial command: `_SET_CODE_OFF`
> 2. Then send save serial command to save: `7E 00 09 01 00 00 00 AB CD`

The firmware sends exactly the 13 ASCII bytes `_SET_CODE_OFF`: no frame, no CRC and no line terminator, as the manual prints it. The manual documents no reply, so the firmware waits 1 s and discards anything the module prints.

**The effect is verified, not assumed.** The firmware reads zone `0x0003` back and requires bit 1 ("1: Close setting code", §10.6) to be set. The save that follows uses the real CRC `DE C8`, which is byte-identical in meaning to the manual's `AB CD` example. If bit 1 is still clear, configuration fails closed (see below).

**Why not the GM803 method.** The GM803-L driver set zone `0x0003` **bit 0**. On the GM861S, bit 0 means "output the content of setup codes". Setting it would leave setup codes **enabled** and also echo them to the UART. The GM861S driver never writes zone `0x0003` directly.

## Settings the firmware enforces
| Zone | Bits | Target | Why |
|---|---|---|---|
| `0x0003` | bit 1 | 1: setup codes **closed** (set with `_SET_CODE_OFF`) | **Security.** With setup codes on (the factory default), anyone could show the scanner a configuration barcode and change or disable it. This is done first. Bit 0 is left as the module has it. |
| `0x0000` | bits 1–0 | `10`: continuous mode | Reads whenever a code is in view, with no trigger wiring. Bits 7–2 (LED, buzzer, lighting) are kept. |
| `0x000D` | bits 1–0 | `00`: serial port output | Text goes to the UART, not USB. Encoding bits are kept. |
| `0x0013` | all | `0x9E`: same-code delay on, 30 × 100 ms = 3.0 s | Fewer repeated reads of the same phone |
| `0x0060` | all | `0x01`: pure data, CR tail on, no RF text, prefix, Code ID or suffix | Each line is exactly the QR content followed by CR. With the `<03><len>` protocol wrapper, or any prefix or suffix, ride tokens would never match the filter. |

## Configuration procedure (`velo::scanner::configure`)
At boot, and on the `scanner reconfigure` console command:

1. **Heartbeat.** The reply must be exactly `03 00 00 01 00` with a valid CRC.
2. **Setup codes.** The firmware reads zone `0x0003`. If bit 1 is clear, it sends `_SET_CODE_OFF` and reads the zone back.
3. **Other zones.** For each enforced zone, the firmware reads it. Only if the value differs does it write the zone and read it back.
4. **Save and verify.** If anything changed, the firmware sends **one** save, then reads every setting back again.

| Situation | What happens | Module flash |
|---|---|---|
| Every setting already correct (the normal case after the first boot) | Reads only; status `OK (already configured, nothing written)` | Untouched |
| Some settings differ | Changes them, saves once, verifies; status `OK (settings changed, saved once, verified)` | Written once |
| Any step fails | Scanner marked **NOT CONFIGURED**; all scanner output is discarded and nothing is sent to the backend | Not saved, unless the failure was in the final read-back |

- **Retries.** Automatic retries happen 30 s after the first failure, then the interval doubles up to 5 min. This way a module that keeps failing is not written to every 30 s. `scanner reconfigure` retries at once.
- **Read-only check.** `scanner verify` runs the heartbeat and reads every setting, but writes nothing.
- **Health check.** While running, the firmware sends a heartbeat every 30 s, but only when the UART has been silent for 2 s and no line is in progress. After three missed replies in a row (§2.1.2) the scanner is marked not configured, and the procedure above runs again. It only reads if the settings survived.

**Scanner configuration and ESP32 flashing are separate operations.** The GM861S settings live in the module's own flash and are changed only through these UART commands. Flashing the ESP32-S3 does not touch them, and configuring the scanner needs no extra firmware upload. The GM861S has no firmware image of its own in this project.

## What the S3 does with each line
1. **Read a line.** A line ends at CR, LF or CRLF, or after 200 ms of silence. A line is discarded whole, and reading continues with the next line, if it:
   - is over 128 bytes, or
   - contains a non-printable byte, such as a protocol header or noise.
2. **Check the format.** The line must be `rt2_` followed by exactly 22 characters from `[A-Za-z0-9_-]`, which is the backend's token format. Anything else is ignored on the dock: setup barcodes, URLs, other apps' QR codes, AIM-ID-prefixed text. Because of this check, the token needs no JSON escaping.
3. **Check for repeats** (`TokenGate`). The gate remembers the last 4 tokens:

   | Situation | What happens |
   |---|---|
   | Same token after a final answer (`SUCCESS`, `TOKEN_REJECTED`, `REQUEST_REJECTED`) | Ignored for 10 s |
   | Same token after a temporary failure (network or backend down, clock not synced) | Retried after 3 s |
   | Any token after `AUTH_FAILED`, `RATE_LIMITED` or `NOT_PROVISIONED` | Held off for 15 s |
   | A different token | Never held up by another rider's token, except during a hold-off |

   With 4 tokens remembered, two riders alternating in front of the scanner no longer make each other's tokens look new. Timing is wrap-safe across the `millis()` rollover. The backend stays authoritative, because tokens are single use there.
4. **Send** a signed `POST /api/v1/rides/confirm` with the body `{"ride_token":"…","dock_id":"<VELO_DOCK_ID>"}`.
   - The console shows only the token's last 4 characters, the HTTP status and the machine-readable error code.
   - It never shows the full token, the nonce or the signature.

## Results
| Backend answer | Result | Final? | Lock |
|---|---|---|---|
| 200 with `"success": true` | `SUCCESS` | yes | pulse, if hardware unlock is enabled |
| 200 without the success envelope, or an unreadable body | `BACKEND_UNAVAILABLE` | no | no |
| `RIDE_*`, `VEHICLE_*`, `FARE_*`, `WALLET_*`, other 401/409 | `TOKEN_REJECTED` | yes | no |
| 400, 404, 411, 413, 415, 422 | `REQUEST_REJECTED` | yes | no |
| 429 | `RATE_LIMITED` | no (15 s hold-off) | no |
| Transport or TLS error, 1xx, other 2xx, 3xx, 5xx, `HARDWARE_DISABLED` | `BACKEND_UNAVAILABLE` | no | no |
| `DEVICE_AUTH_TIMESTAMP_INVALID`, or no NTP time yet | `CLOCK_NOT_SYNCED` | no (NTP restarted) | no |
| Other `DEVICE_*` | `AUTH_FAILED` | no (15 s hold-off) | no |
| No device key | `NOT_PROVISIONED` | no (15 s hold-off) | no |

- **Mapping.** `velo_backend_result.h`, tested in `firmware/tests/test_device_auth.cpp` and `test_lock.cpp`.
- **Bounded reads.** The response body is read through a fixed 768-byte buffer, and the rest is discarded; chunked bodies are handled.
- **Error codes.** Only `[A-Z0-9_]` is accepted as an error code.

## Bench checks still required
Host tests and compilation do not prove that the hardware works. The checklist is in [firmware/GM861S-MIGRATION.md § Hardware verification checklist](../../firmware/GM861S-MIGRATION.md#hardware-verification-checklist).
