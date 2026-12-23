/**
 * velo_backend_result.h — classify the backend's answer to a signed
 * POST /rides/confirm into a ScanResult that drives the S3's logging,
 * back-off (velo_scanner.h TokenGate) and the lock (velo_lock.h).
 * Portable; host-tested by firmware/tests/test_device_auth.cpp.
 *
 * Envelopes (backend/app/core/response.py):
 *   success: {"success":true,"data":{...}}
 *   error  : {"success":false,"error":{"code":"...","message":"..."}}
 * Error codes: backend/app/core/exceptions.py, docs/api/dock-devices.md.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace velo {
namespace backend {

enum ScanResult : uint8_t {
  RESULT_SUCCESS = 0,              // 200 with the success envelope: ride confirmed
  RESULT_TOKEN_REJECTED = 1,       // the token was read; the ride was refused (final)
  RESULT_REQUEST_REJECTED = 2,     // 400/404/411/413/415/422: malformed request (final)
  RESULT_RATE_LIMITED = 3,         // 429
  RESULT_BACKEND_UNAVAILABLE = 4,  // transport/TLS error, 1xx/3xx, 5xx, HARDWARE_DISABLED,
                                   // or a 200 without the success envelope
  RESULT_AUTH_FAILED = 5,          // DEVICE_* (operator action needed)
  RESULT_NOT_PROVISIONED = 6,      // no device key on this S3
  RESULT_CLOCK_NOT_SYNCED = 7,     // no NTP time, or DEVICE_AUTH_TIMESTAMP_INVALID
};

namespace detail {
inline const char* skip_ws(const char* p) {
  while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
  return p;
}
// Position just after `"key"` followed by optional whitespace and ':', or
// nullptr. Searches from `from`.
inline const char* after_key(const char* from, const char* quoted_key) {
  const size_t klen = strlen(quoted_key);
  for (const char* k = strstr(from, quoted_key); k; k = strstr(k + 1, quoted_key)) {
    const char* p = skip_ws(k + klen);
    if (*p == ':') return skip_ws(p + 1);
  }
  return nullptr;
}
}  // namespace detail

/**
 * Copies error.code out of the error envelope into `out` (NUL-terminated,
 * truncated to cap-1). Empty when absent or not a plain code. `body` must be
 * NUL-terminated (the gateway reads at most a fixed number of bytes).
 * Only [A-Z0-9_] is accepted, so a hostile or garbled body cannot inject
 * anything into the log.
 */
inline void extract_error_code(const char* body, char* out, size_t cap) {
  if (cap == 0) return;
  out[0] = '\0';
  if (!body) return;
  const char* err = detail::after_key(body, "\"error\"");
  const char* p = detail::after_key(err ? err : body, "\"code\"");
  if (!p || *p != '"') return;
  p++;
  size_t n = 0;
  while (p[n] && p[n] != '"') {
    const char c = p[n];
    if (!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) return;
    n++;
  }
  if (p[n] != '"' || n == 0) return;
  if (n >= cap) n = cap - 1;
  memcpy(out, p, n);
  out[n] = '\0';
}

/**
 * True when the body is the success envelope: a top-level-looking
 * "success": true. A 200 without it (for example from a misconfigured proxy)
 * is NOT treated as a confirmed ride.
 */
inline bool is_success_envelope(const char* body) {
  if (!body) return false;
  const char* p = detail::after_key(body, "\"success\"");
  return p && strncmp(p, "true", 4) == 0;
}

inline bool starts_with(const char* s, const char* prefix) {
  return strncmp(s, prefix, strlen(prefix)) == 0;
}

/**
 * http_code <= 0 means a transport error (no WiFi, DNS, TCP, TLS
 * certificate/handshake failure, timeout). Never success.
 */
inline ScanResult classify(int http_code, const char* error_code) {
  const char* code = error_code ? error_code : "";
  if (http_code == 200) return RESULT_SUCCESS;
  // <= 0 transport error, 1xx, 2xx other than 200, 3xx (redirects are not
  // followed), 5xx: nothing was confirmed.
  if (http_code < 400 || http_code >= 500) return RESULT_BACKEND_UNAVAILABLE;
  if (http_code == 429) return RESULT_RATE_LIMITED;
  if (strcmp(code, "DEVICE_AUTH_TIMESTAMP_INVALID") == 0) return RESULT_CLOCK_NOT_SYNCED;
  if (starts_with(code, "DEVICE_")) return RESULT_AUTH_FAILED;
  if (starts_with(code, "RIDE_") || starts_with(code, "VEHICLE_") || starts_with(code, "FARE_") ||
      starts_with(code, "WALLET_")) {
    return RESULT_TOKEN_REJECTED;
  }
  if (http_code == 401 || http_code == 409) return RESULT_TOKEN_REJECTED;
  return RESULT_REQUEST_REJECTED;  // 400/404/411/413/415/422 request problems
}

/**
 * Full classification of a response: a 200 counts as SUCCESS only with the
 * success envelope in `body`.
 */
inline ScanResult classify_response(int http_code, const char* error_code, const char* body) {
  if (http_code == 200) {
    return is_success_envelope(body) ? RESULT_SUCCESS : RESULT_BACKEND_UNAVAILABLE;
  }
  return classify(http_code, error_code);
}

// Final results end the attempt for this token; the others may be retried.
inline bool is_final(ScanResult r) {
  return r == RESULT_SUCCESS || r == RESULT_TOKEN_REJECTED || r == RESULT_REQUEST_REJECTED;
}

inline const char* result_name(ScanResult r) {
  switch (r) {
    case RESULT_SUCCESS: return "SUCCESS";
    case RESULT_TOKEN_REJECTED: return "TOKEN_REJECTED";
    case RESULT_REQUEST_REJECTED: return "REQUEST_REJECTED";
    case RESULT_RATE_LIMITED: return "RATE_LIMITED";
    case RESULT_BACKEND_UNAVAILABLE: return "BACKEND_UNAVAILABLE";
    case RESULT_AUTH_FAILED: return "AUTH_FAILED";
    case RESULT_NOT_PROVISIONED: return "NOT_PROVISIONED";
    case RESULT_CLOCK_NOT_SYNCED: return "CLOCK_NOT_SYNCED";
    default: return "UNKNOWN";
  }
}

}  // namespace backend
}  // namespace velo
