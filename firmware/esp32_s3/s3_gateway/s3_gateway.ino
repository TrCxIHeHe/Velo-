/**
 * Velo — ESP32-S3 Gateway Firmware
 * Board  : ESP32-S3 N8R2
 * Role   : Read the rider's ride QR with a GROW GM861S scanner module
 *          (decoded on the module, text over UART), confirm the ride with a
 *          SIGNED POST /api/v1/rides/confirm over HTTPS, and — only if
 *          hardware unlock mode is enabled — pulse the solenoid after a
 *          confirmed ride.
 *
 *   GM861S --UART--> ESP32-S3 --signed HTTPS--> Velo backend
 *                       |
 *                       +--> solenoid driver (only after backend success,
 *                            only with VELO_HARDWARE_UNLOCK_ENABLED 1)
 *
 * Device identity (HW-H01): an ECDSA P-256 key pair is generated ON this
 *   device (`keygen` on the serial console) and kept in NVS. Only its public
 *   key is ever printed; an admin registers it with the backend. Every
 *   request is signed (VELO-ECDSA-P256-SHA256-V1: method, path, timestamp,
 *   nonce, body SHA-256). docs/hardware/device-identity-and-auth.md
 * Scanner: GM861S, checked over UART at every boot and configured only when a
 *   setting differs (setup codes OFF via _SET_CODE_OFF, continuous mode,
 *   serial output, same-code delay, pure-data CR output), then saved once.
 *   velo_scanner.h, docs/hardware/qr-scanner-gm861s.md
 * Dock binding (HW-H03): the backend authenticates the device and binds it
 *   to its registered dock.
 * Lock: velo_lock.h. Disabled by default (VELO_HARDWARE_UNLOCK_ENABLED 0).
 *
 * Scanner UART (9600 8N1, no flow control):
 *   ESP32-S3 GPIO18 (RX) <- GM861S pin 5 TXD
 *   ESP32-S3 GPIO17 (TX) -> GM861S pin 4 RXD
 *   GM861S pin 6 VCC = stable 3.3 V, pin 3 GND = common ground,
 *   pins 1-2 (USB D+/D-) unconnected.
 *
 * Configuration: copy config.example.h to config.h (gitignored). All files
 * in this folder are compiled into ONE firmware image and flashed together.
 *
 * Serial console (USB, 115200, newline-terminated):
 *   help | status | keygen | pubkey | rotate begin | rotate commit | rotate abort
 *   scanner verify | scanner reconfigure
 *
 * Arduino IDE / arduino-cli (ESP32 core 3.3.x):
 *   Board : ESP32S3 Dev Module, Flash Size 8MB. PSRAM is not used.
 */

#include <HTTPClient.h>
#include <NetworkClientSecure.h>
#include <Preferences.h>
#include <WiFi.h>
#include <time.h>

#include "driver/gpio.h"
#include "esp_random.h"
#include "mbedtls/base64.h"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/ecdsa.h"
#include "mbedtls/ecp.h"
#include "mbedtls/entropy.h"
#include "mbedtls/pk.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/sha256.h"

#if __has_include("config.h")
#include "config.h"
#else
#error "Missing config.h: copy config.example.h to config.h and fill it in (config.h is gitignored)."
#endif

#include "velo_backend_result.h"
#include "velo_device_auth.h"
#include "velo_lock.h"
#include "velo_scanner.h"

#if !VELO_API_USE_HTTPS && !VELO_DEV_ALLOW_PLAIN_HTTP
#error "VELO_API_USE_HTTPS is 0: plain HTTP needs VELO_DEV_ALLOW_PLAIN_HTTP 1 (development builds only)."
#endif

// Hardware unlock defaults, for a config.h made before these settings existed:
// unlock stays OFF unless config.h turns it on explicitly.
#ifndef VELO_HARDWARE_UNLOCK_ENABLED
#define VELO_HARDWARE_UNLOCK_ENABLED 0
#endif
#ifndef VELO_SOLENOID_PIN
#define VELO_SOLENOID_PIN 10
#endif
#ifndef VELO_SOLENOID_PULSE_MS
#define VELO_SOLENOID_PULSE_MS 3000
#endif
#ifndef VELO_SOLENOID_ACTIVE_LEVEL
#define VELO_SOLENOID_ACTIVE_LEVEL HIGH
#endif

#if VELO_HARDWARE_UNLOCK_ENABLED != 0 && VELO_HARDWARE_UNLOCK_ENABLED != 1
#error "VELO_HARDWARE_UNLOCK_ENABLED must be 0 or 1."
#endif
#if VELO_SOLENOID_ACTIVE_LEVEL != HIGH && VELO_SOLENOID_ACTIVE_LEVEL != LOW
#error "VELO_SOLENOID_ACTIVE_LEVEL must be HIGH or LOW."
#endif
static_assert(VELO_SOLENOID_PULSE_MS >= velo::lock::kMinPulseMs &&
                  VELO_SOLENOID_PULSE_MS <= velo::lock::kMaxPulseMs,
              "VELO_SOLENOID_PULSE_MS must be between 100 and 10000 ms");
static_assert(VELO_SOLENOID_PIN != 17 && VELO_SOLENOID_PIN != 18,
              "VELO_SOLENOID_PIN collides with the scanner UART pins");

using velo::backend::ScanResult;

#define FIRMWARE_VERSION "s3-gateway/4.0.0 (gm861s, auth-v1)"

// UART to the GM861S scanner
#define SCANNER_UART_RX_PIN   18
#define SCANNER_UART_TX_PIN   17
#define SCANNER_POWERUP_MS            300   // module start-up is about 250 ms (manual §1.2)
#define SCANNER_REPLY_TIMEOUT_MS      500   // the module answers a good command at once
#define SCANNER_SET_CODE_SETTLE_MS   1000   // time allowed for _SET_CODE_OFF (no documented reply)
#define SCANNER_HEALTH_INTERVAL_MS  30000   // heartbeat while idle (manual suggests periodic heartbeats)
#define SCANNER_HEALTH_IDLE_MS       2000   // ...only after this much UART silence
#define SCANNER_HEALTH_MAX_MISSES       3   // manual §2.1.2: act after 3 missed replies

// Network budget: WiFi 8 s + TCP 5 s + TLS 10 s + response 15 s = 38 s worst
// case, well inside a ride token's 60 s lifetime.
#define WIFI_CONNECT_TIMEOUT_MS    20000
#define WIFI_RECONNECT_TIMEOUT_MS   8000
#define HTTP_CONNECT_TIMEOUT_MS     5000
#define HTTP_TIMEOUT_MS            15000
#define TLS_HANDSHAKE_TIMEOUT_S       10
#define RESPONSE_PREFIX_BYTES        768   // response bytes kept for parsing; the rest is discarded

// Device key storage (NVS). The private key never leaves this device.
static const char* NVS_NAMESPACE = "velo-dev";
static const char* NVS_KEY_ACTIVE = "key_a";
static const char* NVS_KEY_PENDING = "key_p";
#define MAX_KEY_DER_BYTES 256

static const time_t MIN_VALID_EPOCH = 1700000000;  // "clock has been set by NTP"

static velo::scanner::LineReader g_lines;
static velo::scanner::TokenGate g_gate;
static bool g_scanner_ok = false;
static velo::scanner::ConfigStatus g_scanner_status = velo::scanner::CONFIG_NO_HEARTBEAT;
static unsigned long g_scanner_last_attempt_ms = 0;
static uint32_t g_scanner_retry_ms = velo::scanner::kConfigRetryMinMs;  // wait before next attempt
static bool g_scanner_failed_before = false;
static unsigned long g_scanner_last_rx_ms = 0;
static unsigned long g_scanner_last_health_ms = 0;
static uint8_t g_scanner_health_misses = 0;
static struct {
  uint32_t lines, not_token, repeats, held_off, sent, during_pulse;
} g_scan_stats = {0, 0, 0, 0, 0, 0};

static Preferences g_prefs;
static bool g_nvs_ready = false;
static mbedtls_entropy_context g_entropy;
static mbedtls_ctr_drbg_context g_drbg;
static bool g_rng_ready = false;
static mbedtls_pk_context g_key;
static bool g_key_loaded = false;
static char g_key_id[velo::auth::kKeyIdHexLen + 1] = "";

#if VELO_API_USE_HTTPS
static const char kRootCaPem[] = VELO_ROOT_CA_PEM;

bool rootCaConfigured(const char* pem) {
  return strstr(pem, "-----BEGIN CERTIFICATE-----") != nullptr &&
         strstr(pem, "PASTE-THE-ROOT-CA-HERE") == nullptr;
}
#endif

static const char kConfirmPath[] = "/api/v1/rides/confirm";
static bool g_tls_config_ok = false;

// ── Solenoid ─────────────────────────────────────────────────────────────────

static const uint8_t kSolenoidInactive = (VELO_SOLENOID_ACTIVE_LEVEL == HIGH) ? LOW : HIGH;

void writeSolenoid(bool energized) {
  digitalWrite(VELO_SOLENOID_PIN, energized ? VELO_SOLENOID_ACTIVE_LEVEL : kSolenoidInactive);
}

static velo::lock::LockController g_lock(VELO_HARDWARE_UNLOCK_ENABLED != 0,
                                         VELO_SOLENOID_PULSE_MS, writeSolenoid);

// Runs first in setup(): the output latch is set to the inactive level before
// the pin becomes an output, so there is no glitch. During reset and before
// this runs the pin is not driven: the driver board's pull resistor must hold
// it off (see firmware/README.md).
void initSolenoidPin() {
  gpio_set_level((gpio_num_t)VELO_SOLENOID_PIN, kSolenoidInactive);
  pinMode(VELO_SOLENOID_PIN, OUTPUT);
  g_lock.init();  // writes the inactive level through writeSolenoid()
}

// ── GM861S scanner link ──────────────────────────────────────────────────────

void drainScanner() {
  while (Serial1.available() > 0) Serial1.read();
}

class SerialScannerPort : public velo::scanner::Port {
 public:
  // Sends one command frame and waits for the module's reply. Decoded text
  // that happens to arrive meanwhile is ignored by the reply parser.
  bool transact(const uint8_t* cmd, size_t n, velo::scanner::ReplyParser& rp) override {
    drainScanner();
    rp.reset();
    if (Serial1.write(cmd, n) != n) return false;
    Serial1.flush();
    const unsigned long start = millis();
    while (millis() - start < SCANNER_REPLY_TIMEOUT_MS) {
      while (Serial1.available() > 0) {
        const auto ev = rp.feed((uint8_t)Serial1.read(), (uint32_t)millis());
        if (ev == velo::scanner::ReplyParser::REPLY) return true;
        if (ev == velo::scanner::ReplyParser::BAD) return false;
      }
      delay(2);
    }
    return false;
  }

  // _SET_CODE_OFF has no documented reply: send it, give the module time to
  // apply it, and discard anything it prints. configure() verifies the
  // result by reading zone 0x0003 back.
  bool send_raw(const uint8_t* bytes, size_t n) override {
    drainScanner();
    if (Serial1.write(bytes, n) != n) return false;
    Serial1.flush();
    const unsigned long start = millis();
    while (millis() - start < SCANNER_SET_CODE_SETTLE_MS) {
      drainScanner();
      delay(10);
    }
    return true;
  }
};

static SerialScannerPort g_scanner_port;

// Runs velo::scanner::configure(): only reads when every setting is already
// right; otherwise changes what differs, saves once, and verifies. Any
// failure leaves the scanner marked unconfigured, and no token is sent until
// a later attempt succeeds.
bool configureScanner() {
  using namespace velo::scanner;
  g_scanner_last_attempt_ms = millis();
  const ConfigReport r = configure(g_scanner_port);
  g_scanner_status = r.status;
  if (r.sent_set_code_off) Serial.println("[SCANNER] Sent _SET_CODE_OFF (setup codes were enabled)");
  if (r.zone_writes) Serial.printf("[SCANNER] %u zone setting(s) changed\n", r.zone_writes);
  if (r.saved) Serial.println("[SCANNER] Settings saved to the module's flash (one save)");
  drainScanner();
  g_lines.reset();
  g_scanner_health_misses = 0;
  g_scanner_last_health_ms = millis();
  if (config_ok(r.status)) {
    g_scanner_failed_before = false;
    g_scanner_retry_ms = kConfigRetryMinMs;
    Serial.printf("[SCANNER] Configured: %s\n", config_status_name(r.status));
    return true;
  }
  // 30 s after the first failure, then doubling up to 5 min.
  g_scanner_retry_ms = g_scanner_failed_before ? next_retry_delay(g_scanner_retry_ms)
                                               : kConfigRetryMinMs;
  g_scanner_failed_before = true;
  if (r.status == CONFIG_NO_HEARTBEAT || r.status == CONFIG_SAVE_FAILED) {
    Serial.printf("[SCANNER] NOT CONFIGURED: %s\n", config_status_name(r.status));
  } else {
    Serial.printf("[SCANNER] NOT CONFIGURED: %s (zone 0x%04X)\n", config_status_name(r.status),
                  r.addr);
  }
  Serial.printf("[SCANNER] Retrying in %lu s (or type `scanner reconfigure`)\n",
                (unsigned long)(g_scanner_retry_ms / 1000));
  return false;
}

// Read-only check: heartbeat plus every enforced setting. Writes nothing.
void verifyScanner() {
  bool read_ok = true;
  uint16_t addr = 0;
  if (!velo::scanner::heartbeat(g_scanner_port)) {
    Serial.println("[SCANNER] verify: no heartbeat reply");
  } else if (velo::scanner::all_settings_correct(g_scanner_port, &read_ok, &addr)) {
    Serial.println("[SCANNER] verify: all settings correct (nothing written)");
  } else {
    Serial.printf("[SCANNER] verify: zone 0x%04X %s (run `scanner reconfigure`)\n", addr,
                  read_ok ? "differs" : "could not be read");
  }
  drainScanner();
  g_lines.reset();
}

// Periodic heartbeat while the UART is idle; three misses in a row mark the
// scanner unconfigured, which stops token handling and starts the
// reconfiguration path (which only reads if the settings survived).
void scannerHealthCheck() {
  const unsigned long now = millis();
  if (now - g_scanner_last_health_ms < SCANNER_HEALTH_INTERVAL_MS) return;
  if (now - g_scanner_last_rx_ms < SCANNER_HEALTH_IDLE_MS || !g_lines.idle()) return;
  g_scanner_last_health_ms = now;
  if (velo::scanner::heartbeat(g_scanner_port)) {
    g_scanner_health_misses = 0;
  } else if (++g_scanner_health_misses >= SCANNER_HEALTH_MAX_MISSES) {
    Serial.println("[SCANNER] No heartbeat reply 3 times in a row: scanner marked NOT CONFIGURED");
    g_scanner_ok = false;
    g_scanner_status = velo::scanner::CONFIG_NO_HEARTBEAT;
    g_scanner_last_attempt_ms = now - g_scanner_retry_ms;  // retry at once
  }
  drainScanner();
  g_lines.reset();
}

// ── WiFi and time ────────────────────────────────────────────────────────────

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(VELO_WIFI_SSID, VELO_WIFI_PASSWORD);

  Serial.print("[WiFi] Connecting");
  const unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_CONNECT_TIMEOUT_MS) {
    delay(300);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("\n[WiFi] Connected — IP: %s\n", WiFi.localIP().toString().c_str());
  } else {
    Serial.println("\n[WiFi] FAILED — will retry when needed");
  }
}

bool ensureWiFi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.println("[WiFi] Disconnected — reconnecting...");
  WiFi.reconnect();
  const unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_RECONNECT_TIMEOUT_MS) {
    delay(300);
  }
  return WiFi.status() == WL_CONNECTED;
}

void startNtp() {
  // UTC; request timestamps are unix seconds.
  configTime(0, 0, VELO_NTP_SERVER_1, VELO_NTP_SERVER_2);
}

bool clockSynced() { return time(nullptr) > MIN_VALID_EPOCH; }

// ── Device key (HW-H01) ──────────────────────────────────────────────────────

bool rngInit() {
  mbedtls_entropy_init(&g_entropy);
  mbedtls_ctr_drbg_init(&g_drbg);
  static const char kPers[] = "velo-s3-device-key";
  // Entropy comes from the hardware RNG; it is a true RNG while WiFi (RF) is
  // on, which is why setup() starts WiFi before any key can be generated.
  return mbedtls_ctr_drbg_seed(&g_drbg, mbedtls_entropy_func, &g_entropy,
                               (const unsigned char*)kPers, sizeof(kPers) - 1) == 0;
}

bool computeKeyId(mbedtls_pk_context* pk, char out[velo::auth::kKeyIdHexLen + 1]) {
  uint8_t der[160];
  const int len = mbedtls_pk_write_pubkey_der(pk, der, sizeof(der));  // written at the END
  if (len <= 0) return false;
  uint8_t hash[32];
  if (mbedtls_sha256(der + sizeof(der) - len, (size_t)len, hash, 0) != 0) return false;
  velo::auth::to_hex(hash, sizeof(hash), out);
  return true;
}

bool isP256(mbedtls_pk_context* pk) {
  return mbedtls_pk_get_type(pk) == MBEDTLS_PK_ECKEY &&
         mbedtls_ecp_keypair_get_group_id(mbedtls_pk_ec(*pk)) == MBEDTLS_ECP_DP_SECP256R1;
}

// Reads the raw DER of a key slot into `der`. Returns its length, or 0.
size_t readKeySlot(const char* slot, uint8_t der[MAX_KEY_DER_BYTES]) {
  if (!g_nvs_ready) return 0;
  const size_t n = g_prefs.getBytesLength(slot);
  if (n == 0 || n > MAX_KEY_DER_BYTES) return 0;
  if (g_prefs.getBytes(slot, der, n) != n) {
    mbedtls_platform_zeroize(der, MAX_KEY_DER_BYTES);
    return 0;
  }
  return n;
}

// Loads a key from NVS into an initialized context.
bool loadKeySlot(const char* slot, mbedtls_pk_context* pk) {
  uint8_t der[MAX_KEY_DER_BYTES];
  const size_t n = readKeySlot(slot, der);
  const int rc = n ? mbedtls_pk_parse_key(pk, der, n, nullptr, 0, mbedtls_ctr_drbg_random, &g_drbg)
                   : -1;
  mbedtls_platform_zeroize(der, sizeof(der));
  return rc == 0 && isP256(pk);
}

// Generates a fresh P-256 key and stores it (DER) in the given NVS slot.
bool generateKeyIntoSlot(const char* slot) {
  if (!g_rng_ready || !g_nvs_ready) return false;
  mbedtls_pk_context pk;
  mbedtls_pk_init(&pk);
  uint8_t der[MAX_KEY_DER_BYTES];
  bool ok = mbedtls_pk_setup(&pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) == 0 &&
            mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(pk),
                                mbedtls_ctr_drbg_random, &g_drbg) == 0;
  if (ok) {
    const int len = mbedtls_pk_write_key_der(&pk, der, sizeof(der));  // written at the END
    ok = len > 0 && g_prefs.putBytes(slot, der + sizeof(der) - len, (size_t)len) == (size_t)len;
  }
  mbedtls_platform_zeroize(der, sizeof(der));
  mbedtls_pk_free(&pk);
  return ok;
}

bool reloadActiveKey() {
  if (g_key_loaded) mbedtls_pk_free(&g_key);
  mbedtls_pk_init(&g_key);
  g_key_loaded = g_rng_ready && loadKeySlot(NVS_KEY_ACTIVE, &g_key) && computeKeyId(&g_key, g_key_id);
  if (!g_key_loaded) {
    mbedtls_pk_free(&g_key);
    g_key_id[0] = '\0';
  }
  return g_key_loaded;
}

// Prints ONLY the public key and its key id. There is no command that
// prints or exports the private key.
void printPublicKey(const char* label, const char* slot) {
  mbedtls_pk_context pk;
  mbedtls_pk_init(&pk);
  char key_id[velo::auth::kKeyIdHexLen + 1];
  unsigned char pem[256];
  if (loadKeySlot(slot, &pk) && computeKeyId(&pk, key_id) &&
      mbedtls_pk_write_pubkey_pem(&pk, pem, sizeof(pem)) == 0) {
    Serial.printf("[KEY] %s key id: %s\n", label, key_id);
    Serial.printf("[KEY] %s public key (register this with the backend):\n%s", label, (char*)pem);
  } else {
    Serial.printf("[KEY] no %s key\n", label);
  }
  mbedtls_pk_free(&pk);
}

// ── Signed HTTPS request (HW-H01 / HW-H03) ───────────────────────────────────

// Keeps the first `cap - 1` bytes of a response body (NUL-terminated) and
// silently discards the rest, so a large or hostile body cannot exhaust RAM.
// Used with HTTPClient::writeToStream, which also decodes chunked bodies.
class BoundedSink : public Stream {
 public:
  BoundedSink(char* buf, size_t cap) : buf_(buf), cap_(cap) { buf_[0] = '\0'; }
  size_t write(uint8_t b) override {
    if (len_ + 1 < cap_) {
      buf_[len_++] = (char)b;
      buf_[len_] = '\0';
    }
    return 1;  // accepted (kept or discarded)
  }
  size_t write(const uint8_t* p, size_t n) override {
    for (size_t i = 0; i < n; i++) write(p[i]);
    return n;
  }
  int available() override { return 0; }
  int read() override { return -1; }
  int peek() override { return -1; }

 private:
  char* buf_;
  size_t cap_;
  size_t len_ = 0;
};

// POSTs `body` to `path` with the five X-Velo-* signing headers. Logs only
// the status and machine-readable error code: never the body, token, nonce or
// signature. Only a 200 carrying the success envelope is RESULT_SUCCESS.
ScanResult postSigned(const char* path, const char* content_type, const uint8_t* body,
                      size_t len) {
  using namespace velo::backend;

  if (!g_key_loaded) {
    Serial.println("[AUTH] Device not provisioned — run `keygen` and register the key");
    return RESULT_NOT_PROVISIONED;
  }
  if (!g_tls_config_ok) {
    Serial.println("[HTTP] Refusing request: VELO_ROOT_CA_PEM is not configured");
    return RESULT_BACKEND_UNAVAILABLE;
  }
  if (!ensureWiFi()) {
    Serial.println("[HTTP] No WiFi — cannot confirm");
    return RESULT_BACKEND_UNAVAILABLE;
  }
  if (!clockSynced()) {
    Serial.println("[TIME] Clock not synced yet — cannot sign a timestamp");
    startNtp();
    return RESULT_CLOCK_NOT_SYNCED;
  }

  // Body digest, timestamp, nonce -> canonical request -> ECDSA signature.
  uint8_t digest_raw[32];
  char digest[velo::auth::kSha256HexLen + 1];
  if (mbedtls_sha256(body, len, digest_raw, 0) != 0) {
    Serial.println("[AUTH] Body hash failed");
    return RESULT_AUTH_FAILED;
  }
  velo::auth::to_hex(digest_raw, sizeof(digest_raw), digest);

  char timestamp[16];
  snprintf(timestamp, sizeof(timestamp), "%lu", (unsigned long)time(nullptr));

  uint8_t nonce_raw[velo::auth::kNonceBytes];
  esp_fill_random(nonce_raw, sizeof(nonce_raw));
  char nonce[2 * velo::auth::kNonceBytes + 1];
  velo::auth::to_hex(nonce_raw, sizeof(nonce_raw), nonce);

  char canonical[384];
  const size_t canonical_len = velo::auth::build_canonical(
      canonical, sizeof(canonical), "POST", path, "", timestamp, nonce, g_key_id,
      digest);
  uint8_t hash[32];
  uint8_t sig[MBEDTLS_ECDSA_MAX_LEN];
  size_t sig_len = 0;
  char sig_b64[128];
  size_t sig_b64_len = 0;
  if (canonical_len == 0 ||
      mbedtls_sha256((const unsigned char*)canonical, canonical_len, hash, 0) != 0 ||
      mbedtls_pk_sign(&g_key, MBEDTLS_MD_SHA256, hash, sizeof(hash), sig, sizeof(sig), &sig_len,
                      mbedtls_ctr_drbg_random, &g_drbg) != 0 ||
      mbedtls_base64_encode((unsigned char*)sig_b64, sizeof(sig_b64) - 1, &sig_b64_len, sig,
                            sig_len) != 0) {
    Serial.println("[AUTH] Signing failed");
    return RESULT_AUTH_FAILED;
  }
  sig_b64[sig_b64_len] = '\0';

  const unsigned long start = millis();
  HTTPClient http;
#if VELO_API_USE_HTTPS
  NetworkClientSecure transport;
  transport.setCACert(kRootCaPem);  // server certificate is always verified
  transport.setHandshakeTimeout(TLS_HANDSHAKE_TIMEOUT_S);
  const bool begun = http.begin(transport, VELO_API_HOST, VELO_API_PORT, path, true);
#else
  NetworkClient transport;
  Serial.println("[SECURITY] WARNING: PLAIN HTTP request (VELO_DEV_ALLOW_PLAIN_HTTP development build)");
  const bool begun = http.begin(transport, VELO_API_HOST, VELO_API_PORT, path, false);
#endif
  if (!begun) {
    Serial.println("[HTTP] begin() failed");
    return RESULT_BACKEND_UNAVAILABLE;
  }
  http.setReuse(false);
  http.setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS);
  http.setTimeout(HTTP_TIMEOUT_MS);
  http.addHeader("Content-Type", content_type);
  http.addHeader(velo::auth::kHeaderKeyId, g_key_id);
  http.addHeader(velo::auth::kHeaderTimestamp, timestamp);
  http.addHeader(velo::auth::kHeaderNonce, nonce);
  http.addHeader(velo::auth::kHeaderContentSha256, digest);
  http.addHeader(velo::auth::kHeaderSignature, sig_b64);

  const int code = http.POST(const_cast<uint8_t*>(body), len);

  // Bounded read of the response (success or error envelope).
  static char response[RESPONSE_PREFIX_BYTES];
  BoundedSink sink(response, sizeof(response));
  bool body_read = false;
  if (code > 0) body_read = http.writeToStream(&sink) >= 0;
  http.end();

  char error_code[48] = "";
  if (code > 0 && code != 200) extract_error_code(response, error_code, sizeof(error_code));
  // A 200 whose body could not be read completely is not trusted either.
  ScanResult result = classify_response(code, error_code, body_read ? response : nullptr);
  mbedtls_platform_zeroize(response, sizeof(response));

  // Status and machine code only: never the body, token, nonce or signature.
  if (code == 200 && result != RESULT_SUCCESS) {
    Serial.printf("[HTTP] 200 without a readable success envelope -> %s (%lu ms)\n",
                  result_name(result), millis() - start);
  } else if (code > 0) {
    Serial.printf("[HTTP] %d %s -> %s (%lu ms)\n", code, error_code[0] ? error_code : "-",
                  result_name(result), millis() - start);
  } else {
    Serial.printf("[HTTP] transport error %d (%s) -> %s (%lu ms)\n", code,
                  HTTPClient::errorToString(code).c_str(), result_name(result),
                  millis() - start);
  }
  if (result == RESULT_CLOCK_NOT_SYNCED) startNtp();
  return result;
}

// One decoded line from the scanner. Only a well-formed ride token that the
// gate lets through is sent; the log shows its last 4 characters only.
void handleScannedLine(const char* line, size_t len) {
  using velo::scanner::TokenGate;
  g_scan_stats.lines++;
  if (!velo::scanner::is_ride_token(line, len)) {
    g_scan_stats.not_token++;
    Serial.println("[SCAN] Ignored a code that is not a Velo ride token");
    return;
  }
  const uint32_t now = (uint32_t)millis();
  const TokenGate::Verdict verdict = g_gate.check(line, now);
  if (verdict == TokenGate::REPEAT) {
    g_scan_stats.repeats++;
    return;
  }
  if (verdict == TokenGate::HOLD_OFF) {
    g_scan_stats.held_off++;
    Serial.println("[SCAN] Holding off after an auth or rate-limit error");
    return;
  }

  const char* tail = line + len - 4;
  Serial.printf("[SCAN] Ride token ...%s read — confirming\n", tail);
  // The token matched [A-Za-z0-9_-] only, so it needs no JSON escaping.
  char body[160];
  const int body_len = snprintf(body, sizeof(body), "{\"ride_token\":\"%.*s\",\"dock_id\":\"%s\"}",
                                (int)len, line, VELO_DOCK_ID);
  if (body_len <= 0 || (size_t)body_len >= sizeof(body)) {
    Serial.println("[SCAN] Request body too long (check VELO_DOCK_ID)");
    return;
  }
  g_scan_stats.sent++;
  const ScanResult result =
      postSigned(kConfirmPath, "application/json", (const uint8_t*)body, (size_t)body_len);
  mbedtls_platform_zeroize(body, sizeof(body));
  g_gate.record(line, result, (uint32_t)millis());
  Serial.printf("[SCAN] Token ...%s result: %s\n", tail, velo::backend::result_name(result));

  if (result != velo::backend::RESULT_SUCCESS) return;  // never unlock on anything else
  if (!g_lock.enabled()) {
    Serial.println("[LOCK] Ride confirmed; hardware unlock DISABLED (no pulse)");
  } else if (g_lock.on_result(line, result, (uint32_t)millis())) {
    Serial.printf("[LOCK] Ride confirmed; solenoid ENERGIZED for %lu ms\n",
                  (unsigned long)g_lock.pulse_ms());
  } else {
    Serial.println("[LOCK] Ride confirmed; no new pulse (pulse running or token already used)");
  }
}

// ── Serial console ───────────────────────────────────────────────────────────

void printStatus() {
  Serial.printf("[STATUS] firmware      : %s\n", FIRMWARE_VERSION);
  Serial.printf("[STATUS] dock          : %s\n", VELO_DOCK_ID);
  Serial.printf("[STATUS] backend       : %s://%s:%d%s\n", VELO_API_USE_HTTPS ? "https" : "http",
                VELO_API_HOST, VELO_API_PORT, kConfirmPath);
  Serial.printf("[STATUS] tls config    : %s\n",
                VELO_API_USE_HTTPS ? (g_tls_config_ok ? "root CA set" : "ROOT CA MISSING")
                                   : "PLAIN HTTP (development)");
  Serial.printf("[STATUS] wifi          : %s\n", WiFi.status() == WL_CONNECTED ? "connected" : "down");
  Serial.printf("[STATUS] clock         : %s\n", clockSynced() ? "synced" : "NOT synced");
  Serial.printf("[STATUS] nvs           : %s\n", g_nvs_ready ? "ok" : "FAILED");
  Serial.printf("[STATUS] device key id : %s\n", g_key_loaded ? g_key_id : "NONE (run keygen)");
  Serial.printf("[STATUS] pending key   : %s\n",
                g_nvs_ready && g_prefs.getBytesLength(NVS_KEY_PENDING) ? "yes (rotate commit/abort)"
                                                                       : "no");
  Serial.printf("[STATUS] scanner       : %s — %s\n",
                g_scanner_ok ? "configured" : "NOT CONFIGURED (tokens are not sent)",
                velo::scanner::config_status_name(g_scanner_status));
  Serial.printf("[STATUS] lock          : %s, GPIO%d active %s, pulse %lu ms, pulses %lu%s\n",
                g_lock.enabled() ? "HARDWARE UNLOCK ENABLED" : "hardware unlock disabled",
                VELO_SOLENOID_PIN, VELO_SOLENOID_ACTIVE_LEVEL == HIGH ? "HIGH" : "LOW",
                (unsigned long)g_lock.pulse_ms(), (unsigned long)g_lock.pulses(),
                g_lock.energized() ? " (ENERGIZED)" : "");
  Serial.printf("[STATUS] scans lines=%lu not_token=%lu repeats=%lu held_off=%lu sent=%lu "
                "discarded=%lu during_pulse=%lu\n",
                (unsigned long)g_scan_stats.lines, (unsigned long)g_scan_stats.not_token,
                (unsigned long)g_scan_stats.repeats, (unsigned long)g_scan_stats.held_off,
                (unsigned long)g_scan_stats.sent, (unsigned long)g_lines.discarded(),
                (unsigned long)g_scan_stats.during_pulse);
}

void handleCommand(const char* cmd) {
  if (strcmp(cmd, "help") == 0) {
    Serial.println("[CONSOLE] help | status | keygen | pubkey | rotate begin | rotate commit | "
                   "rotate abort | scanner verify | scanner reconfigure");
  } else if (strcmp(cmd, "status") == 0) {
    printStatus();
  } else if (strcmp(cmd, "scanner verify") == 0) {
    verifyScanner();
  } else if (strcmp(cmd, "scanner reconfigure") == 0) {
    g_scanner_ok = configureScanner();
  } else if (strcmp(cmd, "keygen") == 0) {
    if (!g_nvs_ready) {
      Serial.println("[KEY] NVS is not available — cannot store a key");
    } else if (g_prefs.getBytesLength(NVS_KEY_ACTIVE)) {
      Serial.println("[KEY] A device key already exists. Use `rotate begin` to replace it.");
    } else if (generateKeyIntoSlot(NVS_KEY_ACTIVE) && reloadActiveKey()) {
      Serial.println("[KEY] Device key generated (private key stays in NVS).");
      printPublicKey("active", NVS_KEY_ACTIVE);
    } else {
      Serial.println("[KEY] Key generation FAILED");
    }
  } else if (strcmp(cmd, "pubkey") == 0) {
    printPublicKey("active", NVS_KEY_ACTIVE);
    if (g_nvs_ready && g_prefs.getBytesLength(NVS_KEY_PENDING)) {
      printPublicKey("pending", NVS_KEY_PENDING);
    }
  } else if (strcmp(cmd, "rotate begin") == 0) {
    if (!g_key_loaded) {
      Serial.println("[KEY] No active key. Use `keygen`.");
    } else if (generateKeyIntoSlot(NVS_KEY_PENDING)) {
      Serial.println("[KEY] Pending key generated. Register it, then `rotate commit`.");
      printPublicKey("pending", NVS_KEY_PENDING);
    } else {
      Serial.println("[KEY] Pending key generation FAILED");
    }
  } else if (strcmp(cmd, "rotate commit") == 0) {
    mbedtls_pk_context pending;
    mbedtls_pk_init(&pending);
    const bool valid = loadKeySlot(NVS_KEY_PENDING, &pending);
    mbedtls_pk_free(&pending);
    uint8_t der[MAX_KEY_DER_BYTES];
    const size_t n = valid ? readKeySlot(NVS_KEY_PENDING, der) : 0;
    if (n == 0) {
      mbedtls_platform_zeroize(der, sizeof(der));
      Serial.println("[KEY] No valid pending key. Use `rotate begin`.");
      return;
    }
    const bool stored = g_prefs.putBytes(NVS_KEY_ACTIVE, der, n) == n;
    mbedtls_platform_zeroize(der, sizeof(der));
    if (stored && reloadActiveKey()) {
      if (!g_prefs.remove(NVS_KEY_PENDING)) {
        Serial.println("[KEY] Warning: could not delete the pending slot (`rotate abort` retries)");
      }
      Serial.printf("[KEY] Rotation committed. Now signing with key id %s.\n", g_key_id);
      Serial.println("[KEY] Ask an admin to revoke the previous credential.");
    } else {
      Serial.println("[KEY] Rotation commit FAILED; previous key kept if still loadable.");
      reloadActiveKey();
    }
  } else if (strcmp(cmd, "rotate abort") == 0) {
    if (!g_nvs_ready) {
      Serial.println("[KEY] NVS is not available");
    } else if (!g_prefs.getBytesLength(NVS_KEY_PENDING)) {
      Serial.println("[KEY] No pending key.");
    } else if (g_prefs.remove(NVS_KEY_PENDING)) {
      Serial.println("[KEY] Pending key discarded.");
    } else {
      Serial.println("[KEY] Could not discard the pending key");
    }
  } else if (cmd[0]) {
    Serial.printf("[CONSOLE] Unknown command '%s' (try `help`)\n", cmd);
  }
}

void pollConsole() {
  static char line[64];
  static size_t used = 0;
  while (Serial.available() > 0) {
    const char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      line[used] = '\0';
      while (used > 0 && line[used - 1] == ' ') line[--used] = '\0';
      handleCommand(line);
      used = 0;
    } else if (used < sizeof(line) - 1) {
      line[used++] = c;
    }
  }
}

// ── Setup / loop ─────────────────────────────────────────────────────────────

void setup() {
  initSolenoidPin();  // first: the lock output is inactive before anything else runs

  Serial.begin(115200);
  delay(500);

  Serial.printf("\n[VELO-S3] Gateway booting — %s\n", FIRMWARE_VERSION);
#if VELO_HARDWARE_UNLOCK_ENABLED
  Serial.printf("[LOCK] Hardware unlock ENABLED: GPIO%d, active %s, %d ms pulse after a "
                "confirmed ride only\n",
                VELO_SOLENOID_PIN, VELO_SOLENOID_ACTIVE_LEVEL == HIGH ? "HIGH" : "LOW",
                VELO_SOLENOID_PULSE_MS);
#else
  Serial.printf("[LOCK] Hardware unlock DISABLED: GPIO%d held inactive, never energized\n",
                VELO_SOLENOID_PIN);
#endif

  Serial1.begin(velo::scanner::kBaud, SERIAL_8N1, SCANNER_UART_RX_PIN, SCANNER_UART_TX_PIN);
  Serial.printf("[UART] Scanner UART up at %lu baud 8N1 (RX=GPIO%d TX=GPIO%d)\n",
                (unsigned long)velo::scanner::kBaud, SCANNER_UART_RX_PIN, SCANNER_UART_TX_PIN);
  delay(SCANNER_POWERUP_MS);
  g_scanner_ok = configureScanner();

#if VELO_API_USE_HTTPS
  g_tls_config_ok = rootCaConfigured(kRootCaPem);
  if (!g_tls_config_ok) {
    Serial.println("[SECURITY] VELO_ROOT_CA_PEM is not set: requests are REFUSED until it is.");
  }
#else
  g_tls_config_ok = true;
  Serial.println("[SECURITY] *** PLAIN HTTP DEVELOPMENT BUILD — never deploy this firmware ***");
#endif

  // WiFi first: the hardware RNG is a true RNG only while RF is enabled.
  connectWiFi();
  startNtp();

  g_nvs_ready = g_prefs.begin(NVS_NAMESPACE, false);
  if (!g_nvs_ready) Serial.println("[KEY] FATAL: NVS could not be opened — cannot load or store keys");
  g_rng_ready = rngInit();
  if (!g_rng_ready) Serial.println("[KEY] FATAL: RNG init failed — cannot sign");
  if (reloadActiveKey()) {
    Serial.printf("[KEY] Device key id: %s\n", g_key_id);
  } else {
    Serial.println("[KEY] NOT PROVISIONED — type `keygen` on this console, then register the key");
  }

  Serial.printf("[VELO-S3] Backend: %s://%s:%d%s\n", VELO_API_USE_HTTPS ? "https" : "http",
                VELO_API_HOST, VELO_API_PORT, kConfirmPath);
  Serial.println("[VELO-S3] Ready — waiting for ride QR codes (type `help`)");
}

void loop() {
  // While the coil is energized nothing else runs (no blocking network call
  // can stretch the pulse); scanner output is discarded until it ends.
  if (g_lock.energized()) {
    if (Serial1.available() > 0) {
      g_scan_stats.during_pulse++;
      drainScanner();
    }
    if (g_lock.update((uint32_t)millis())) {
      Serial.println("[LOCK] Solenoid de-energized");
      g_lines.reset();
    }
    delay(1);
    return;
  }

  pollConsole();

  if (!g_scanner_ok) {
    // Never act on scanner output while its settings are unverified (setup
    // codes may still be enabled). Drain it and retry with back-off.
    drainScanner();
    if (millis() - g_scanner_last_attempt_ms >= g_scanner_retry_ms) {
      g_scanner_ok = configureScanner();
    }
    delay(5);
    return;
  }

  bool got_byte = false;
  while (Serial1.available() > 0) {
    got_byte = true;
    g_scanner_last_rx_ms = millis();
    if (g_lines.feed((uint8_t)Serial1.read(), (uint32_t)millis())) {
      handleScannedLine(g_lines.line(), g_lines.length());
      if (g_lock.energized()) return;  // stop reading at once; the pulse branch takes over
    }
  }
  if (!got_byte) {
    if (g_lines.poll((uint32_t)millis())) handleScannedLine(g_lines.line(), g_lines.length());
    else scannerHealthCheck();
    delay(2);
  }
}
