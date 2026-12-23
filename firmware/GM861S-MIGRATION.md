# ESP32-S3 + GM861S firmware: what changed, setup and flashing

**Audience:** whoever builds, flashes, provisions or bench-tests a Velo dock, and reviewers of the change.
**Firmware:** `s3-gateway/4.0.0 (gm861s, auth-v1)` in [esp32_s3/s3_gateway](esp32_s3/s3_gateway).
**Status:** compiles for the ESP32-S3, and the host tests pass. **It has not been run on real GM861S hardware yet.** Do not treat it as flash-ready for a live dock until the [hardware verification checklist](#hardware-verification-checklist) passes.

## What changed

### Hardware architecture
| Before | Now |
|---|---|
| ESP32-CAM, then a GROW GM803-L | **GROW GM861S** 2D scanner on UART (GPIO17/18, 9600 8N1) |
| Solenoid code disabled by a hard-coded `ENABLE_SOLENOID 0`, blocking `delay()` pulse | **Configurable hardware unlock** in `config.h`, **off by default**, non-blocking pulse, only after backend success |

The ESP32-CAM is gone from the active architecture. Its old sketch stays in `firmware/esp32_cam/` for history only. The S3 firmware has no camera, JPEG, image-buffer, camera-UART, ACK or PSRAM code.

### Files
| File | Change |
|---|---|
| `esp32_s3/s3_gateway/velo_scanner.h` | Rewritten for the **GM861S V1.1 manual**: setup codes closed with the documented `_SET_CODE_OFF` command, a new portable `configure()` procedure, an extra output-format setting, and a 4-entry repeat cache |
| `esp32_s3/s3_gateway/s3_gateway.ino` | Scanner glue rebuilt on `configure()`. Adds: `scanner verify`, idle heartbeats, lock control, bounded response reads with a success-envelope check, and stricter NVS/crypto error checks. Removes: PSRAM use. |
| `esp32_s3/s3_gateway/velo_lock.h` | **New.** Portable solenoid logic |
| `esp32_s3/s3_gateway/velo_backend_result.h` | Bounded, stricter error-code parsing. A 200 must carry `"success":true`. 1xx/3xx/other 2xx never count as success. |
| `esp32_s3/s3_gateway/config.example.h` | Adds `VELO_HARDWARE_UNLOCK_ENABLED 0`, `VELO_SOLENOID_PIN 10`, `VELO_SOLENOID_PULSE_MS 3000`, `VELO_SOLENOID_ACTIVE_LEVEL HIGH` |
| `tests/test_scanner.cpp` | GM861S frames, `_SET_CODE_OFF`, and configuration against a simulated module |
| `tests/test_lock.cpp` | **New.** Lock behaviour |
| `tests/test_device_auth.cpp` | Envelope, parsing and classification cases added. The contract vector is unchanged. |
| `tests/run_host_tests.sh` | Runs the new lock suite. Links statically on MSYS2/Git Bash. |
| `README.md`, `docs/hardware/qr-scanner-gm861s.md` | New or updated documentation. `qr-scanner-gm803.md` is marked historical. |

**Unchanged:** device signing (VELO-ECDSA-P256-SHA256-V1, byte-for-byte; the shared vector test still passes), NVS key storage, key generation and rotation, HTTPS certificate verification, the development-only plain-HTTP gate, WiFi, NTP, the endpoint and request body. **No backend files were changed.**

### The important correction: setup codes
The GM803-L driver turned setup codes off by setting zone `0x0003` **bit 0**. On the GM861S that bit means "output setup-code content". Bit **1** is "close setup codes" (manual §10.6). Reused unchanged, the old code would have **left setup codes enabled**: anyone could reconfigure the dock by showing it a configuration barcode.

The new driver:
1. reads zone `0x0003`;
2. if bit 1 is clear, sends the manual's documented ASCII command `_SET_CODE_OFF` (§1.6);
3. reads the zone back and requires bit 1 to be set;
4. saves once.

If the read-back fails, the scanner stays **NOT CONFIGURED** and no token is ever sent. A host test guards against the bit-0 regression.

### Other behaviour worth knowing
- **Scanner settings are written only when they differ.**
  - After the first successful boot, later boots only *read* and compare.
  - Nothing is written, and the module's flash is untouched.
  - When something does change, there is exactly one save, followed by a full read-back.
- **Output format is enforced** (zone `0x0060 = 0x01`): pure data, CR tail, no prefix, suffix, Code ID or RF text, so each line is exactly the QR text.
- **Only a backend-confirmed ride unlocks.** That means HTTP 200 *and* `"success":true`. Nothing else triggers a pulse: a QR read, a rejected token, any HTTP/TLS/network/auth error, or a 200 with an unexpected body. The backend's `HARDWARE_ENABLED=false` (503) still blocks unlocks.
- **One pulse per token.** A token never pulses twice, and a running pulse is never extended. While the coil is energized the firmware does nothing else, so no network call can stretch the pulse.
- **Scanner health is checked.** A heartbeat goes out every 30 s while the UART is idle; after 3 misses the scanner is marked not configured until it answers again.

## Scanner configuration and firmware flashing are separate operations

| | ESP32-S3 firmware | GM861S settings |
|---|---|---|
| What it is | One compiled image from the whole `s3_gateway` folder | A zone table in the scanner's own flash |
| How it changes | USB upload from Arduino IDE / `arduino-cli` | UART commands sent **by the running ESP32-S3 firmware** |
| When | When you flash new firmware | Automatically at boot, **only if a setting differs**, or with `scanner reconfigure` |
| Saved | ESP32 flash | Module flash, one save after all changes |

- **No per-file uploads.** You never upload individual headers. `config.example.h` is only a template.
- **No scanner firmware.** There is no separate scanner firmware to flash.
- **No configuration barcodes.** You do not scan configuration barcodes. The firmware turns them off.

## Setup and flashing

### 3.1 Tools
1. Install Arduino IDE 2, or `arduino-cli`.
2. Add the Espressif boards URL `https://espressif.github.io/arduino-esp32/package_esp32_index.json` and install **esp32 by Espressif, 3.3.x**. The firmware was compiled with 3.3.11.
3. No extra libraries are needed: WiFi, HTTPClient, NetworkClientSecure, Preferences and mbedTLS come with the core.

### 3.2 Wire it (power off)
1. GM861S pin 3 GND → S3 GND. Pin 4 RXD → S3 **GPIO17**. Pin 5 TXD → S3 **GPIO18**. Pin 6 VCC → stable **3.3 V**. Leave pins 1–2 (USB D+/D−) unconnected.
2. Leave GPIO10 unconnected for now. Hardware unlock stays off until section 3.7.
3. Power the module only after its cable is fully seated. Never hot-plug it.

### 3.3 Configure
```
cd firmware/esp32_s3/s3_gateway
cp config.example.h config.h          # gitignored; never commit it
```
In `config.h`:
1. **WiFi.** Set `VELO_WIFI_SSID` and `VELO_WIFI_PASSWORD`.
2. **Backend.** Set `VELO_API_HOST` (host name only) and `VELO_API_PORT` (443). Keep `VELO_API_USE_HTTPS 1`.
3. **Root CA.** Paste the backend's **root CA** PEM into `VELO_ROOT_CA_PEM`, one quoted line per PEM line, each ending in `\n`.
   - For Caddy with Let's Encrypt, that is ISRG Root X1 from https://letsencrypt.org/certs/isrgrootx1.pem.
   - Check the chain with `openssl s_client -connect <host>:443 -showcerts`.
   - The firmware refuses every request while the placeholder is still there.
4. **Dock.** Set `VELO_DOCK_ID` to this dock's UUID.
5. **Unlock.** Leave `VELO_HARDWARE_UNLOCK_ENABLED 0` for the first bring-up.

### 3.4 Compile and upload (once, as one image)
Arduino IDE: open `s3_gateway.ino`, choose Board **ESP32S3 Dev Module**, Flash Size **8MB** and the right Port, then click **Upload**.

`arduino-cli`:
```
arduino-cli compile -b "esp32:esp32:esp32s3:FlashSize=8M" firmware/esp32_s3/s3_gateway
arduino-cli upload  -b "esp32:esp32:esp32s3:FlashSize=8M" -p COM5 firmware/esp32_s3/s3_gateway
```
Replace `COM5` with your port. If the upload does not start, hold **BOOT**, tap **RESET**, then release **BOOT**.

### 3.5 First boot
Open the serial monitor at **115200** baud with **Newline** line endings. Expected log on the first boot with a factory-default GM861S:
```
[LOCK] Hardware unlock DISABLED: GPIO10 held inactive, never energized
[UART] Scanner UART up at 9600 baud 8N1 (RX=GPIO18 TX=GPIO17)
[SCANNER] Sent _SET_CODE_OFF (setup codes were enabled)
[SCANNER] 2 zone setting(s) changed          (the number depends on the module's state)
[SCANNER] Settings saved to the module's flash (one save)
[SCANNER] Configured: OK (settings changed, saved once, verified)
[WiFi] Connected — IP: ...
[KEY] NOT PROVISIONED — type `keygen` on this console, then register the key
[VELO-S3] Ready — waiting for ride QR codes (type `help`)
```
Reset the board. The second boot must show `[SCANNER] Configured: OK (already configured, nothing written)` with no `_SET_CODE_OFF`, zone changes or save.

### 3.6 Provision the device key
1. Type `keygen`. Copy the printed **public key** and **key id**. The private key never leaves NVS, and no command prints it.
2. An admin registers and activates the device for this dock. Follow [docs/hardware/device-identity-and-auth.md § Provisioning](../docs/hardware/device-identity-and-auth.md#provisioning-a-dock-production-procedure), and check that the key ids match.
3. Type `status`. Expect all of these:
   - `tls config: root CA set`
   - `wifi: connected`
   - `clock: synced`
   - `nvs: ok`
   - your key id
   - `scanner: configured`
   - `lock: hardware unlock disabled`

### 3.7 Enable hardware unlock (only after 3.5–3.6 and the end-to-end test pass)
1. **Build the driver stage.** Use a logic-level MOSFET or relay/driver module, with a **flyback diode** across the 12 V coil and a pull resistor that holds the driver **off** during reset. See [README § Solenoid](README.md#solenoid-only-if-hardware-unlock-is-used). **Never connect the coil to a GPIO.**
2. **Set the unlock options** in `config.h`: `VELO_HARDWARE_UNLOCK_ENABLED 1`. Set `VELO_SOLENOID_ACTIVE_LEVEL` to match the driver, `HIGH` for a typical N-MOSFET. Set `VELO_SOLENOID_PULSE_MS` (100–10000) as the lock's datasheet allows.
3. **Recompile and upload.** This is a firmware change. The scanner is not affected.
4. **Check the boot log.** Expect `[LOCK] Hardware unlock ENABLED: GPIO10, active HIGH, 3000 ms pulse after a confirmed ride only`.
5. **Check the backend switch.** The backend must also have `HARDWARE_ENABLED=true`, or every confirm returns 503 and nothing unlocks.

## End-to-end test
Use a development or staging backend with `HARDWARE_ENABLED=true` and this device registered and active.

1. In the app, request a ride at this dock and show the ride QR to the scanner. Ride tokens expire after 60 s.
2. Expect:
   ```
   [SCAN] Ride token ...XXXX read — confirming
   [HTTP] 200 - -> SUCCESS (... ms)
   [SCAN] Token ...XXXX result: SUCCESS
   [LOCK] Ride confirmed; hardware unlock DISABLED (no pulse)      (or: solenoid ENERGIZED for 3000 ms)
   ```
3. Show the same QR again:
   - within 10 s: nothing is sent (repeat suppressed);
   - after that: `409 RIDE_TOKEN_REUSED -> TOKEN_REJECTED`, and no pulse.
4. Show any other QR, such as a URL: `[SCAN] Ignored a code that is not a Velo ride token`.

## Troubleshooting
| Symptom | Likely cause and fix |
|---|---|
| `NOT CONFIGURED: no heartbeat reply` | Check the following, then type `scanner reconfigure`: TX and RX are not swapped (module pin 4 → GPIO17, pin 5 → GPIO18); GND is common; 3.3 V is stable; the module baud is still 9600; the cable is fully seated. |
| `NOT CONFIGURED: _SET_CODE_OFF did not close setup codes` | The module did not act on the ASCII command, or did not report it in zone `0x0003`. Confirm the module is a GM861S, and that its manual is V1.1 or later (the command was added in V1.1). Then see the hardware checklist, item 2. The dock stays safely out of service, with no tokens sent, until this is resolved. |
| `NOT CONFIGURED: zone write failed` or `save ... failed` | UART noise or power dips. Check wiring length and supply ripple. Retries back off from 30 s to 5 min. |
| `scanner: configured` but nothing happens on a scan | Run `scanner verify`. Check `status` counters: `discarded` rising means garbled lines (wiring, baud); `not_token` rising means the code read is not a Velo token. |
| `ROOT CA MISSING` / `Refusing request` | Paste the real root CA into `VELO_ROOT_CA_PEM` and reflash |
| `transport error -1` | DNS, TCP or TLS failure. Check the host name, port 443, and that the CA matches the server's chain. The clock must be synced for certificate checks. |
| `CLOCK_NOT_SYNCED` | NTP is blocked. Allow UDP 123, or change `VELO_NTP_SERVER_*` |
| `401 DEVICE_AUTH_INVALID -> AUTH_FAILED` | The key is not registered or active, or the key id differs. Run `pubkey` and compare it with the registry. |
| `403 DEVICE_DOCK_MISMATCH` | `VELO_DOCK_ID` differs from the dock the device is registered to |
| `503 HARDWARE_DISABLED` | The backend has `HARDWARE_ENABLED=false`. That is expected outside hardware tests. |
| `200 without a readable success envelope` | Something between the dock and the backend (a proxy) returned 200 without the API body. No unlock happens. Fix the proxy path. |
| Solenoid clicks at power-up or reset | The driver input floats during reset. Add or correct the pull resistor to the driver's OFF level. |

## Hardware verification checklist
None of these are covered by host tests or compilation. Record the date, module batch and results for each.

1. **Boot and persistence.**
   - First boot: `_SET_CODE_OFF`, the zone changes, one save, and `OK (settings changed...)`.
   - Second boot, and a boot after a 2 s or longer power-off: `OK (already configured, nothing written)`.
   - `scanner verify`: all settings correct.
2. **Setup codes really off.**
   - Before configuring: confirm a GM861S configuration barcode from the manual *does* change something, for example the buzzer.
   - After configuring: confirm it has **no effect**, both immediately and after a power cycle.
   - If `_SET_CODE_OFF` does not set zone `0x0003` bit 1 on your module, the firmware stays NOT CONFIGURED. Record exactly what the module does, for example whether it needs a CR after the text. Change the driver only against a documented manufacturer answer.
3. **Settings behave as documented.**
   - Continuous mode reads without a trigger.
   - Output arrives on the UART, not USB.
   - The same phone QR is not re-read within about 3 s.
   - Each line is exactly the token followed by CR. Use `status` counters, or watch the TX line with a USB-UART adapter.
4. **Phone screens.** Read the app's ride QR at 10–30 cm, at low and high brightness, and in daylight. Record the success rate and the time taken.
5. **Ride confirmed.** `SUCCESS`, and the ride starts in the app.
6. **Rejections.**
   - A non-ride QR is ignored locally.
   - A reused token gets `RIDE_TOKEN_REUSED`.
   - A wrong `VELO_DOCK_ID` gets 403.
   - A deactivated device gets `AUTH_FAILED`.
   - `HARDWARE_ENABLED=false` gets 503 and no pulse.
7. **Fault recovery.**
   - Unplug the scanner (power off first): within about 90 s, 3 missed heartbeats show and the scanner is marked NOT CONFIGURED. Reconnect it, and it recovers with nothing written.
   - Garbage on the UART is discarded without crashing.
   - WiFi loss gets `BACKEND_UNAVAILABLE`, then recovery.
8. **Power.** The 3.3 V rail stays within spec, with ripple at or below 50 mV peak-to-peak, while WiFi transmits during a read. With the solenoid enabled, there are no resets or brown-outs when the coil fires.
9. **Lock output** (with a scope or meter on GPIO10 and on the driver input):
   - Unlock **disabled**: the pin stays inactive through power-up, reset, flashing and a successful ride.
   - Unlock **enabled**:
     - the pin stays inactive through reset and boot, including with `VELO_SOLENOID_ACTIVE_LEVEL LOW`;
     - the pulse comes only after `SUCCESS`, and its length matches `VELO_SOLENOID_PULSE_MS`;
     - there is no pulse on rejected tokens, a backend that is down, a missing CA, or an unprovisioned key;
     - one token gives at most one pulse.
   - The flyback diode is fitted, and the driver and coil temperatures are acceptable after repeated pulses.
10. **Soak.** Run for 24 h with periodic scans. Check that there is no memory growth or reset and that heartbeats stay healthy.

## Remaining blockers before flashing a live dock
- **Real GM861S verification** of the checklist above. Item 2, `_SET_CODE_OFF` and its read-back, comes first.
- **`VELO_ROOT_CA_PEM`** must hold the backend's real root CA. Until then, every request is refused by design.
- **The device must be registered and activated** on the backend, and the backend needs `HARDWARE_ENABLED=true` for real confirmations.
- **Solenoid driver hardware**: driver, flyback diode, pull resistor and a 12 V supply sized for the coil. It must pass checklist item 9 before `VELO_HARDWARE_UNLOCK_ENABLED` is set to 1.
- **Backend and release documents not updated** (outside this firmware-only change): `docs/api/dock-devices.md` and `docs/release/stage2-hw-h01-h03.md` still name the GM803-L.
