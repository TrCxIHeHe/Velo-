// Host unit tests for the S3's pure auth/result logic (HW-H01, HW-H03).
// Build/run: firmware/tests/run_host_tests.sh <path-to-firmware/tests>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <map>
#include <string>

#include "../esp32_s3/s3_gateway/velo_backend_result.h"
#include "../esp32_s3/s3_gateway/velo_device_auth.h"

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

static std::string g_vector_path;

static void test_canonical_request_matches_shared_vector() {
  std::ifstream in(g_vector_path);
  CHECK(in.good());
  std::map<std::string, std::string> f;
  std::string line;
  while (std::getline(in, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.empty() || line[0] == '#') continue;
    const auto eq = line.find('=');
    f[line.substr(0, eq)] = line.substr(eq + 1);
  }
  std::string expected;
  for (size_t i = 0; i < f["expected"].size(); i++) {
    if (f["expected"][i] == '\\' && i + 1 < f["expected"].size() && f["expected"][i + 1] == 'n') {
      expected += '\n';
      i++;
    } else {
      expected += f["expected"][i];
    }
  }
  char out[512];
  const size_t n = auth::build_canonical(out, sizeof out, f["method"].c_str(), f["path"].c_str(),
                                         f["query"].c_str(), f["timestamp"].c_str(),
                                         f["nonce"].c_str(), f["key_id"].c_str(),
                                         f["content_sha256"].c_str());
  CHECK(n == expected.size());
  CHECK(expected == out);
  // Too small a buffer is refused, never overflowed.
  char small[40];
  CHECK(auth::build_canonical(small, sizeof small, "POST", f["path"].c_str(), "", "1", "n", "k",
                              "d") == 0);
}

static void test_hex() {
  const uint8_t in[] = {0x00, 0x0F, 0xA5, 0xFF};
  char out[9];
  auth::to_hex(in, 4, out);
  CHECK(std::strcmp(out, "000fa5ff") == 0);
}

static void test_extract_error_code() {
  char code[48];
  backend::extract_error_code(
      "{\"success\":false,\"error\":{\"code\":\"DEVICE_AUTH_INVALID\",\"message\":\"x\"}}", code,
      sizeof code);
  CHECK(std::strcmp(code, "DEVICE_AUTH_INVALID") == 0);
  backend::extract_error_code("{\"success\":true,\"data\":{}}", code, sizeof code);
  CHECK(code[0] == '\0');
  backend::extract_error_code("{\"code\":\"ABCDEFGHIJKLMNOP\"}", code, 5);
  CHECK(std::strcmp(code, "ABCD") == 0);  // truncated, terminated
  backend::extract_error_code("{\"code\":", code, sizeof code);
  CHECK(code[0] == '\0');
  // Whitespace around the colon is accepted.
  backend::extract_error_code(
      "{ \"success\" : false, \"error\" : { \"code\" : \"RIDE_TOKEN_REUSED\" } }", code,
      sizeof code);
  CHECK(std::strcmp(code, "RIDE_TOKEN_REUSED") == 0);
  // The code inside "error" wins over an earlier "code" key elsewhere.
  backend::extract_error_code(
      "{\"data\":{\"code\":\"NOT_THIS\"},\"error\":{\"code\":\"DEVICE_INACTIVE\"}}", code,
      sizeof code);
  CHECK(std::strcmp(code, "DEVICE_INACTIVE") == 0);
  // A non-string value is not mistaken for the next string.
  backend::extract_error_code("{\"error\":{\"code\":123,\"message\":\"RIDE_X\"}}", code,
                              sizeof code);
  CHECK(code[0] == '\0');
  // Anything outside [A-Z0-9_] is refused (nothing odd reaches the log).
  backend::extract_error_code("{\"error\":{\"code\":\"bad code\\n\"}}", code, sizeof code);
  CHECK(code[0] == '\0');
  backend::extract_error_code("{\"error\":{\"code\":\"\"}}", code, sizeof code);
  CHECK(code[0] == '\0');
  // Unterminated value (body cut at the read limit).
  backend::extract_error_code("{\"error\":{\"code\":\"DEVICE_AU", code, sizeof code);
  CHECK(code[0] == '\0');
  backend::extract_error_code(nullptr, code, sizeof code);
  CHECK(code[0] == '\0');
}

static void test_success_envelope() {
  CHECK(backend::is_success_envelope("{\"success\":true,\"data\":{}}"));
  CHECK(backend::is_success_envelope("{ \"success\" : true }"));
  CHECK(!backend::is_success_envelope("{\"success\":false,\"error\":{}}"));
  CHECK(!backend::is_success_envelope("{\"success\":\"true\"}"));
  CHECK(!backend::is_success_envelope("{\"data\":{}}"));
  CHECK(!backend::is_success_envelope(""));
  CHECK(!backend::is_success_envelope(nullptr));
  CHECK(!backend::is_success_envelope("<html>success true</html>"));
  using namespace velo::backend;
  CHECK(classify_response(200, "", "{\"success\":true,\"data\":{}}") == RESULT_SUCCESS);
  CHECK(classify_response(200, "", "") == RESULT_BACKEND_UNAVAILABLE);
  CHECK(classify_response(200, "", nullptr) == RESULT_BACKEND_UNAVAILABLE);
  CHECK(classify_response(409, "RIDE_TOKEN_REUSED", "{}") == RESULT_TOKEN_REJECTED);
  CHECK(classify_response(-1, "", "{\"success\":true}") == RESULT_BACKEND_UNAVAILABLE);
}

static void test_classification() {
  using namespace velo::backend;
  struct {
    int http;
    const char* code;
    ScanResult want;
  } cases[] = {
      {200, "", RESULT_SUCCESS},
      {-1, "", RESULT_BACKEND_UNAVAILABLE},
      {503, "HARDWARE_DISABLED", RESULT_BACKEND_UNAVAILABLE},
      {503, "DEVICE_AUTH_UNAVAILABLE", RESULT_BACKEND_UNAVAILABLE},
      {429, "DEVICE_RATE_LIMITED", RESULT_RATE_LIMITED},
      {401, "DEVICE_AUTH_TIMESTAMP_INVALID", RESULT_CLOCK_NOT_SYNCED},
      {401, "DEVICE_AUTH_INVALID", RESULT_AUTH_FAILED},
      {401, "DEVICE_AUTH_REPLAY", RESULT_AUTH_FAILED},
      {403, "DEVICE_INACTIVE", RESULT_AUTH_FAILED},
      {403, "DEVICE_DOCK_MISMATCH", RESULT_AUTH_FAILED},
      {401, "RIDE_TOKEN_INVALID", RESULT_TOKEN_REJECTED},
      {401, "RIDE_TOKEN_EXPIRED", RESULT_TOKEN_REJECTED},
      {409, "RIDE_TOKEN_REUSED", RESULT_TOKEN_REJECTED},
      {409, "RIDE_DOCK_MISMATCH", RESULT_TOKEN_REJECTED},
      {409, "VEHICLE_UNAVAILABLE", RESULT_TOKEN_REJECTED},
      {409, "WALLET_INSUFFICIENT_FUNDS", RESULT_TOKEN_REJECTED},
      {409, "", RESULT_TOKEN_REJECTED},
      {422, "VALIDATION_ERROR", RESULT_REQUEST_REJECTED},
      {413, "REQUEST_BODY_TOO_LARGE", RESULT_REQUEST_REJECTED},
      {411, "REQUEST_LENGTH_REQUIRED", RESULT_REQUEST_REJECTED},
      {400, "REQUEST_BODY_INCOMPLETE", RESULT_REQUEST_REJECTED},
      {404, "", RESULT_REQUEST_REJECTED},
      {-11, "", RESULT_BACKEND_UNAVAILABLE},  // read timeout
      {0, "", RESULT_BACKEND_UNAVAILABLE},
      {100, "", RESULT_BACKEND_UNAVAILABLE},
      {201, "", RESULT_BACKEND_UNAVAILABLE},  // only 200 confirms
      {204, "", RESULT_BACKEND_UNAVAILABLE},
      {301, "", RESULT_BACKEND_UNAVAILABLE},  // redirects are not followed
      {302, "", RESULT_BACKEND_UNAVAILABLE},
      {502, "", RESULT_BACKEND_UNAVAILABLE},
  };
  for (auto& c : cases) {
    const ScanResult got = backend::classify(c.http, c.code);
    if (got != c.want) std::fprintf(stderr, "  classify(%d, %s) = %s\n", c.http, c.code,
                                    backend::result_name(got));
    CHECK(got == c.want);
  }
  CHECK(backend::is_final(RESULT_SUCCESS));
  CHECK(backend::is_final(RESULT_TOKEN_REJECTED));
  CHECK(backend::is_final(RESULT_REQUEST_REJECTED));
  CHECK(!backend::is_final(RESULT_BACKEND_UNAVAILABLE));
  CHECK(!backend::is_final(RESULT_RATE_LIMITED));
  CHECK(!backend::is_final(RESULT_AUTH_FAILED));
  CHECK(!backend::is_final(RESULT_CLOCK_NOT_SYNCED));
  CHECK(!backend::is_final(RESULT_NOT_PROVISIONED));
}

int main(int argc, char** argv) {
  g_vector_path = std::string(argc > 1 ? argv[1] : "firmware/tests") +
                  "/vectors/canonical_request_v1.txt";
  struct {
    const char* name;
    void (*fn)();
  } tests[] = {
      {"canonical_request_matches_shared_vector", test_canonical_request_matches_shared_vector},
      {"hex", test_hex},
      {"extract_error_code", test_extract_error_code},
      {"success_envelope", test_success_envelope},
      {"classification", test_classification},
  };
  for (auto& t : tests) {
    const int before = g_failures;
    t.fn();
    std::printf("%s %s\n", g_failures == before ? "ok  " : "FAIL", t.name);
  }
  std::printf("device_auth: %d checks, %d failures\n", g_checks, g_failures);
  return g_failures ? 1 : 0;
}
