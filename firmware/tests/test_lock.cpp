// Host unit tests for the solenoid lock logic (velo_lock.h).
// Build/run: firmware/tests/run_host_tests.sh
#include <cstdio>
#include <cstring>
#include <vector>

#include "../esp32_s3/s3_gateway/velo_backend_result.h"
#include "../esp32_s3/s3_gateway/velo_lock.h"

static int g_failures = 0, g_checks = 0;
#define CHECK(cond)                                                          \
  do {                                                                       \
    g_checks++;                                                              \
    if (!(cond)) {                                                           \
      g_failures++;                                                          \
      std::fprintf(stderr, "  FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
    }                                                                        \
  } while (0)

using namespace velo;
using backend::ScanResult;
using lock::LockController;

static const char* kToken = "rt2_AbCdEfGhIjKlMnOpQr-_09";
static const char* kToken2 = "rt2_zzzzzzzzzzzzzzzzzzzzzz";

// Fake GPIO: records every level written.
static std::vector<bool> g_pin_writes;
static bool g_pin = false;
static void fake_pin(bool energized) {
  g_pin = energized;
  g_pin_writes.push_back(energized);
}
static void reset_pin() {
  g_pin_writes.clear();
  g_pin = true;  // "unknown" until init() writes
}
static bool ever_energized() {
  for (bool w : g_pin_writes) {
    if (w) return true;
  }
  return false;
}

static const ScanResult kAllResults[] = {
    backend::RESULT_SUCCESS,           backend::RESULT_TOKEN_REJECTED,
    backend::RESULT_REQUEST_REJECTED,  backend::RESULT_RATE_LIMITED,
    backend::RESULT_BACKEND_UNAVAILABLE, backend::RESULT_AUTH_FAILED,
    backend::RESULT_NOT_PROVISIONED,   backend::RESULT_CLOCK_NOT_SYNCED,
};

static void test_init_writes_inactive() {
  reset_pin();
  LockController l(true, 3000, fake_pin);
  l.init();
  CHECK(g_pin_writes.size() == 1 && g_pin_writes[0] == false && !g_pin);
  CHECK(!l.energized());
  reset_pin();
  LockController d(false, 3000, fake_pin);
  d.init();
  CHECK(g_pin_writes.size() == 1 && !g_pin);
}

static void test_disabled_never_energizes() {
  reset_pin();
  LockController l(false, 3000, fake_pin);
  l.init();
  uint32_t t = 1000;
  for (ScanResult r : kAllResults) {
    CHECK(!l.on_result(kToken, r, t));
    CHECK(!l.on_result(kToken2, r, t));
    l.update(t += 5000);
  }
  CHECK(!l.energized() && l.pulses() == 0);
  CHECK(!ever_energized());
  CHECK(!l.enabled());
}

static void test_enabled_only_success_unlocks() {
  for (ScanResult r : kAllResults) {
    if (r == backend::RESULT_SUCCESS) continue;
    reset_pin();
    LockController l(true, 3000, fake_pin);
    l.init();
    CHECK(!l.on_result(kToken, r, 1000));
    CHECK(!l.energized() && !ever_energized());
  }
  reset_pin();
  LockController l(true, 3000, fake_pin);
  l.init();
  CHECK(l.on_result(kToken, backend::RESULT_SUCCESS, 1000));
  CHECK(l.energized() && g_pin && l.pulses() == 1);
  CHECK(!l.on_result(nullptr, backend::RESULT_SUCCESS, 1000));
}

static void test_pulse_duration_and_deenergize() {
  reset_pin();
  LockController l(true, 3000, fake_pin);
  l.init();
  CHECK(l.on_result(kToken, backend::RESULT_SUCCESS, 10000));
  CHECK(!l.update(10000));
  CHECK(!l.update(12999) && l.energized() && g_pin);
  CHECK(l.update(13000));  // exactly the configured duration
  CHECK(!l.energized() && !g_pin);
  CHECK(!l.update(20000));  // nothing more to do
  CHECK(g_pin_writes.size() == 3);  // init(off), on, off
  // Other durations.
  for (uint32_t ms : {lock::kMinPulseMs, 500u, lock::kMaxPulseMs}) {
    reset_pin();
    LockController m(true, ms, fake_pin);
    m.init();
    m.on_result(kToken, backend::RESULT_SUCCESS, 0);
    CHECK(!m.update(ms - 1) && m.energized());
    CHECK(m.update(ms) && !g_pin);
  }
}

static void test_pulse_across_millis_wrap() {
  reset_pin();
  LockController l(true, 3000, fake_pin);
  l.init();
  CHECK(l.on_result(kToken, backend::RESULT_SUCCESS, 0xFFFFFC18u));  // 1000 ms before wrap
  CHECK(!l.update(0x00000000u) && l.energized());                    // 1000 ms elapsed
  CHECK(!l.update(0x000007CFu) && l.energized());                    // 2999 ms
  CHECK(l.update(0x000007D0u) && !g_pin);                            // 3000 ms
}

static void test_no_repeat_or_extension() {
  reset_pin();
  LockController l(true, 3000, fake_pin);
  l.init();
  CHECK(l.on_result(kToken, backend::RESULT_SUCCESS, 1000));
  // A second success while energized neither restarts nor extends the pulse.
  CHECK(!l.on_result(kToken2, backend::RESULT_SUCCESS, 2000));
  CHECK(l.update(4000) && !g_pin);
  // The same token never unlocks twice.
  CHECK(!l.on_result(kToken, backend::RESULT_SUCCESS, 50000));
  CHECK(!l.energized());
  // A different, newly confirmed token does.
  CHECK(l.on_result(kToken2, backend::RESULT_SUCCESS, 60000));
  CHECK(l.pulses() == 2);
}

static void test_failed_requests_keep_lock_inactive() {
  // End to end: what the gateway receives -> classify_response -> lock.
  struct {
    int http;
    const char* code;
    const char* body;
    bool unlock;
  } cases[] = {
      {200, "", "{\"success\":true,\"data\":{\"id\":\"x\"}}", true},
      {200, "", "{\"success\": true, \"data\": {}}", true},
      {200, "", "", false},                                   // empty 200 (proxy)
      {200, "", "<html>OK</html>", false},                    // captive portal style page
      {200, "", "{\"success\":false}", false},
      {200, "", nullptr, false},                              // body could not be read
      {-1, "", nullptr, false},                               // connection refused
      {-11, "", nullptr, false},                              // read timeout
      {-1, "", "{\"success\":true}", false},                  // transport error never succeeds
      {201, "", "{\"success\":true}", false},
      {301, "", "{\"success\":true}", false},
      {401, "RIDE_TOKEN_INVALID", "{\"success\":false}", false},
      {401, "DEVICE_AUTH_INVALID", "{\"success\":false}", false},
      {403, "DEVICE_DOCK_MISMATCH", "{\"success\":false}", false},
      {409, "RIDE_TOKEN_REUSED", "{\"success\":false}", false},
      {429, "DEVICE_RATE_LIMITED", "{\"success\":false}", false},
      {503, "HARDWARE_DISABLED", "{\"success\":false}", false},  // backend switch wins
      {500, "", "{\"success\":true}", false},
  };
  for (auto& c : cases) {
    reset_pin();
    LockController l(true, 3000, fake_pin);
    l.init();
    const ScanResult r = backend::classify_response(c.http, c.code, c.body);
    const bool pulsed = l.on_result(kToken, r, 1000);
    if (pulsed != c.unlock) std::fprintf(stderr, "  http %d body %s -> %s\n", c.http,
                                         c.body ? c.body : "(null)", backend::result_name(r));
    CHECK(pulsed == c.unlock);
    CHECK(ever_energized() == c.unlock);
  }
}

int main() {
  struct {
    const char* name;
    void (*fn)();
  } tests[] = {
      {"init_writes_inactive", test_init_writes_inactive},
      {"disabled_never_energizes", test_disabled_never_energizes},
      {"enabled_only_success_unlocks", test_enabled_only_success_unlocks},
      {"pulse_duration_and_deenergize", test_pulse_duration_and_deenergize},
      {"pulse_across_millis_wrap", test_pulse_across_millis_wrap},
      {"no_repeat_or_extension", test_no_repeat_or_extension},
      {"failed_requests_keep_lock_inactive", test_failed_requests_keep_lock_inactive},
  };
  for (auto& t : tests) {
    const int before = g_failures;
    t.fn();
    std::printf("%s %s\n", g_failures == before ? "ok  " : "FAIL", t.name);
  }
  std::printf("lock: %d checks, %d failures\n", g_checks, g_failures);
  return g_failures ? 1 : 0;
}
