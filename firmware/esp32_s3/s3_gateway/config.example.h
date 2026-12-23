/**
 * config.example.h — template for the S3 gateway's per-device configuration.
 *
 *   cp config.example.h config.h      (config.h is gitignored; never commit it)
 *
 * The device's signing key is NOT configured here: it is generated on the
 * device (serial console `keygen`) and kept in NVS. The GM861S scanner is
 * not configured here either: the firmware configures it over UART.
 * This template is never compiled or flashed itself: config.h, copied from
 * it, is compiled into the single firmware image. See firmware/README.md.
 */
#pragma once

// ── WiFi ─────────────────────────────────────────────────────────────────────
#define VELO_WIFI_SSID "your-ssid"
#define VELO_WIFI_PASSWORD "your-password"

// ── Backend ──────────────────────────────────────────────────────────────────
// Host name only: no scheme, no path. Production is HTTPS on 443.
#define VELO_API_HOST "api.example.com"
#define VELO_API_PORT 443
#define VELO_API_USE_HTTPS 1

// PEM of the ROOT CA that issued VELO_API_HOST's certificate chain. The
// gateway verifies the server against it (there is no insecure fallback).
// Caddy + Let's Encrypt: ISRG Root X1, https://letsencrypt.org/certs/isrgrootx1.pem
// (check the chain with: openssl s_client -connect <host>:443 -showcerts).
// Uploads are refused at runtime while this is still the placeholder.
#define VELO_ROOT_CA_PEM \
  "-----BEGIN CERTIFICATE-----\n" \
  "PASTE-THE-ROOT-CA-HERE\n" \
  "-----END CERTIFICATE-----\n"

// ── Identity ─────────────────────────────────────────────────────────────────
// The dock this gateway is mounted on. Used to build the request URL only:
// the backend resolves the dock from the device's registered key and
// refuses (403 DEVICE_DOCK_MISMATCH) if this disagrees with the registry.
#define VELO_DOCK_ID "00000000-0000-0000-0000-000000000000"

// ── Time (request timestamps must be within the backend's skew window) ──────
#define VELO_NTP_SERVER_1 "pool.ntp.org"
#define VELO_NTP_SERVER_2 "time.google.com"

// ── Hardware unlock (solenoid) ───────────────────────────────────────────────
// 0 (default): the solenoid output is held inactive and NEVER energized; a
// confirmed ride is only logged. 1: a pulse is sent ONLY after the backend
// confirms the ride (200 + success envelope). Nothing else unlocks: not a QR
// read, not a rejected token, not any network/TLS/auth error. The backend's
// own HARDWARE_ENABLED switch still applies (503 HARDWARE_DISABLED = no pulse).
// The pin must drive an external driver (logic-level MOSFET / relay module)
// with a flyback diode across the 12 V coil, and a pull resistor that holds
// the driver OFF while the S3 is in reset. Never connect the coil to a GPIO.
#define VELO_HARDWARE_UNLOCK_ENABLED 0
#define VELO_SOLENOID_PIN 10            // GPIO driving the driver input
#define VELO_SOLENOID_PULSE_MS 3000     // 100..10000 ms, then de-energized automatically
#define VELO_SOLENOID_ACTIVE_LEVEL HIGH // HIGH or LOW: the level that energizes the coil

// ── DEVELOPMENT ONLY ─────────────────────────────────────────────────────────
// Plain HTTP to a LAN backend needs BOTH VELO_API_USE_HTTPS 0 and this flag.
// The firmware prints a warning on every request when it is on. Staging and
// production backends refuse plain-HTTP device requests regardless
// (403 DEVICE_HTTPS_REQUIRED). Never ship a build with this set to 1.
#define VELO_DEV_ALLOW_PLAIN_HTTP 0
