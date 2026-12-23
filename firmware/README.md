# Velo dock firmware

**Audience:** whoever builds, flashes or provisions a dock.

Each dock has one ESP32-S3 and one GROW GM861S scanner module. The GM861S decodes the ride QR shown on the rider's phone and sends the text to the S3 over UART. The S3 checks the text, then confirms the ride with a signed HTTPS request. If hardware unlock mode is enabled, it pulses the solenoid, but only after the backend confirms the ride.

```
GM861S --UART 9600 8N1--> ESP32-S3 --signed HTTPS POST /api/v1/rides/confirm--> Velo backend
                             |
                             +--> solenoid driver (only after backend success; off by default)
```

| Part | Hardware | Role |
|---|---|---|
| [esp32_s3/s3_gateway](esp32_s3/s3_gateway) | ESP32-S3 N8R2 (8 MB flash) | Configures the scanner, filters what it reads, sends the signed confirm request, drives the lock output |
| GM861S | GROW GM861S 2D barcode module | Decodes QR codes on the module; 3.3 V TTL UART at 9600 8N1 |
| Solenoid | 12 V solenoid lock with an external driver | Opened for a fixed pulse after a confirmed ride, only when `VELO_HARDWARE_UNLOCK_ENABLED` is 1 |

**What changed, and step-by-step setup and flashing:** [GM861S-MIGRATION.md](GM861S-MIGRATION.md).

Specifications:
- Scanner: [docs/hardware/qr-scanner-gm861s.md](../docs/hardware/qr-scanner-gm861s.md)
- Device identity and signing: [docs/hardware/device-identity-and-auth.md](../docs/hardware/device-identity-and-auth.md)
- Device API: [docs/api/dock-devices.md](../docs/api/dock-devices.md)

**Retired, kept for history only:**
- [esp32_cam/cam_firmware](esp32_cam/cam_firmware): the ESP32-CAM sketch.
- [docs/hardware/qr-scanner-gm803.md](../docs/hardware/qr-scanner-gm803.md): the GM803-L scanner.

Neither is used by the current firmware.

## Layout
```
esp32_s3/s3_gateway/   ONE Arduino sketch, compiled and flashed as ONE image:
  s3_gateway.ino         main firmware (WiFi, NTP, keys, signing, HTTPS, console, loop)
  velo_scanner.h         GM861S driver: frames/CRC, configuration, line reader, token filter, repeat gate
  velo_device_auth.h     VELO-ECDSA-P256-SHA256-V1 canonical request
  velo_backend_result.h  response classification
  velo_lock.h            solenoid pulse logic
  config.example.h       template (never compiled itself)
  config.h               your local copy (gitignored; never commit it)
esp32_cam/             retired ESP32-CAM sketch (unused)
tests/                 host unit tests, shared contract vector, run_host_tests.sh
```

## Wiring

### GM861S to ESP32-S3
| GM861S pin | Signal | ESP32-S3 |
|---|---|---|
| 1 | USB D+ | not connected |
| 2 | USB D− | not connected |
| 3 | GND | GND |
| 4 | RXD | GPIO17 (UART TX) |
| 5 | TXD | GPIO18 (UART RX) |
| 6 | VCC | stable 3.3 V |

- **Power.** The module draws up to 70 mA and needs ripple at or below 50 mV peak-to-peak.
  - Check that the board's 3.3 V regulator stays stable while WiFi transmits. Use a separate 3.3 V regulator if it does not.
  - Wait 2 s or more between power-off and power-on.
  - Never hot-plug the module cable.
- **Placement.** Mount the scanner where a rider can hold a phone in front of the window, out of direct sunlight. The camera has an 80° field of view (manual §1.5), so keep that cone clear.

### Solenoid (only if hardware unlock is used)
| From | To |
|---|---|
| ESP32-S3 `VELO_SOLENOID_PIN` (default GPIO10) | Driver input: logic-level N-MOSFET gate through about 100 Ω, or a relay or driver module input |
| Driver output | Solenoid coil, switched on the low side |
| 12 V supply + | Solenoid coil, other end |
| 12 V supply − | Driver ground and ESP32-S3 GND (common ground) |
| Flyback diode (for example 1N4007 or SS34) | Across the coil, cathode to +12 V |
| Pull-down resistor, about 10–100 kΩ (pull-up for an active-LOW driver) | Driver input to its OFF level, so the coil stays off while the S3 is in reset or unpowered |

- **Never connect the coil to a GPIO.** A GPIO cannot supply a coil's current, and the coil's inductive kick would destroy the pin.
- **Leave the pin free when unlock is off.** With hardware unlock disabled, the pin is still driven to its inactive level at boot, but nothing needs to be connected to it.

## Configuration (`config.h`)
```
cd firmware/esp32_s3/s3_gateway
cp config.example.h config.h        # gitignored; never commit it
```
| Setting | Meaning |
|---|---|
| `VELO_WIFI_SSID`, `VELO_WIFI_PASSWORD` | WiFi credentials |
| `VELO_API_HOST`, `VELO_API_PORT` | Backend host name (no scheme or path), normally port 443 |
| `VELO_API_USE_HTTPS` | `1`. The server certificate is verified against `VELO_ROOT_CA_PEM`; there is no insecure fallback. |
| `VELO_ROOT_CA_PEM` | Root CA of the backend's certificate chain. With Caddy and Let's Encrypt this is ISRG Root X1. **Requests are refused while it is the placeholder.** |
| `VELO_DOCK_ID` | The dock this gateway is mounted on. It is sent in the confirm request, and the backend checks it against the device registry. |
| `VELO_NTP_SERVER_1/2` | Time sources. Requests carry signed timestamps. |
| `VELO_HARDWARE_UNLOCK_ENABLED` | `0` by default: the lock output is never energized. Set it to `1` to pulse the solenoid after a backend-confirmed ride. |
| `VELO_SOLENOID_PIN` | Lock output GPIO, default `10`. It must not be 17 or 18. |
| `VELO_SOLENOID_PULSE_MS` | Pulse length, default `3000`. Allowed range is 100–10000; other values fail the build. |
| `VELO_SOLENOID_ACTIVE_LEVEL` | `HIGH` (default) or `LOW`: the level that energizes your driver |
| `VELO_DEV_ALLOW_PLAIN_HTTP` | **Development only.** With `VELO_API_USE_HTTPS 0`, it allows plain HTTP to a LAN backend and prints a warning on every request. Without this flag, HTTPS 0 is a compile error. Staging and production backends refuse plain-HTTP device requests anyway. |

- **Older `config.h` files.** A `config.h` made before the unlock settings existed still builds. Unlock then defaults to **off**.
- **Scanner.** The scanner needs no settings in `config.h`; the firmware configures it over UART.
- **Signing key.** The device's signing key is **not** in `config.h`. It is generated on the device.

## Build and flash
All the files in `esp32_s3/s3_gateway/`, `s3_gateway.ino`, the four `velo_*.h` headers and `config.h`, build **one** firmware image. Compile and upload the sketch folder once. Nothing is uploaded per header, and the scanner does not get a firmware upload of its own.

```
arduino-cli compile -b "esp32:esp32:esp32s3:FlashSize=8M" firmware/esp32_s3/s3_gateway
arduino-cli upload  -b "esp32:esp32:esp32s3:FlashSize=8M" -p <PORT> firmware/esp32_s3/s3_gateway
```

- **Toolchain.** Use Arduino IDE 2 or `arduino-cli` with the ESP32 core **3.3.x**.
- **IDE settings.** In Arduino IDE, choose **ESP32S3 Dev Module** with **Flash Size 8MB**.
- **PSRAM.** The firmware does not use PSRAM, so the PSRAM setting does not matter.

Full procedure: [GM861S-MIGRATION.md § Setup and flashing](GM861S-MIGRATION.md#setup-and-flashing).

## Serial console
USB serial at 115200 baud, newline-terminated.

| Command | What it does |
|---|---|
| `help` | Lists the commands |
| `status` | Shows firmware, dock, backend, TLS, WiFi, clock, NVS, key id, scanner state, lock mode and scan counters |
| `keygen` | Generates the device key, once. Prints the **public** key and key id only. |
| `pubkey` | Prints the public key(s) again |
| `rotate begin` / `rotate commit` / `rotate abort` | Key rotation ([device-identity-and-auth.md](../docs/hardware/device-identity-and-auth.md)) |
| `scanner verify` | Heartbeat plus a read-back of every scanner setting. **Writes nothing.** |
| `scanner reconfigure` | Runs the scanner configuration procedure now. It writes and saves only what differs. |

No command prints the private key. No command pulses the solenoid without a backend confirmation.

## Host tests (no hardware)
```
bash firmware/tests/run_host_tests.sh      # needs g++ (C++17); CI job: firmware-host
```
Three suites:
- **`test_scanner`**:
  - GM861S frames and CRCs, byte for byte against the manual, and `_SET_CODE_OFF`;
  - the configuration procedure against a simulated module: one save, no writes when settings are already correct, fail-closed paths, persistence across power cycles;
  - line reading, the token filter, and the repeat cache.
- **`test_device_auth`**: the canonical-request contract vector shared with the backend, error-code parsing, the success envelope, and result classification.
- **`test_lock`**:
  - unlock disabled and enabled;
  - success only, pulse length, millis() wrap, no extension, no reuse of a token;
  - an end-to-end response → classification → lock table.

These tests cover the portable logic only. They are not hardware validation. See [GM861S-MIGRATION.md § Hardware verification checklist](GM861S-MIGRATION.md#hardware-verification-checklist).
