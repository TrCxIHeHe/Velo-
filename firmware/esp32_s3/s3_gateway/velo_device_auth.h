/**
 * velo_device_auth.h — device request signing contract, firmware side (HW-H01).
 *
 * Scheme VELO-ECDSA-P256-SHA256-V1. Must match backend/app/devices/auth.py
 * byte for byte; both are checked against the shared vector
 * firmware/tests/vectors/canonical_request_v1.txt.
 * Specification: docs/hardware/device-identity-and-auth.md
 *
 * Portable (no Arduino / mbedTLS): unit-tested on the host by
 * firmware/tests/test_device_auth.cpp. Signing itself (mbedTLS) is in
 * s3_gateway.ino.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace velo {
namespace auth {

constexpr const char* kScheme = "VELO-ECDSA-P256-SHA256-V1";

constexpr const char* kHeaderKeyId = "X-Velo-Key-Id";
constexpr const char* kHeaderTimestamp = "X-Velo-Timestamp";
constexpr const char* kHeaderNonce = "X-Velo-Nonce";
constexpr const char* kHeaderContentSha256 = "X-Velo-Content-SHA256";
constexpr const char* kHeaderSignature = "X-Velo-Signature";

constexpr size_t kKeyIdHexLen = 64;   // SHA-256 of DER SubjectPublicKeyInfo
constexpr size_t kNonceBytes = 16;    // -> 32 hex chars
constexpr size_t kSha256HexLen = 64;

inline void to_hex(const uint8_t* in, size_t n, char* out /* 2n+1 */) {
  static const char kDigits[] = "0123456789abcdef";
  for (size_t i = 0; i < n; i++) {
    out[2 * i] = kDigits[in[i] >> 4];
    out[2 * i + 1] = kDigits[in[i] & 0x0F];
  }
  out[2 * n] = '\0';
}

/**
 * Canonical request: eight fields joined by '\n', no trailing newline:
 *   scheme, METHOD (uppercased), path (no query), query (no '?', may be
 *   empty), timestamp, nonce, key id, content sha256.
 * Writes a NUL-terminated string. Returns its length, or 0 if `cap` is too small.
 */
inline size_t build_canonical(char* out, size_t cap, const char* method, const char* path,
                              const char* query, const char* timestamp, const char* nonce,
                              const char* key_id, const char* content_sha256) {
  const char* fields[8] = {kScheme, method, path, query, timestamp, nonce, key_id, content_sha256};
  size_t pos = 0;
  for (int f = 0; f < 8; f++) {
    const char* s = fields[f] ? fields[f] : "";
    const size_t n = strlen(s);
    if (pos + n + (f < 7 ? 1 : 0) + 1 > cap) return 0;
    for (size_t i = 0; i < n; i++) {
      char c = s[i];
      if (f == 1 && c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
      out[pos++] = c;
    }
    if (f < 7) out[pos++] = '\n';
  }
  out[pos] = '\0';
  return pos;
}

}  // namespace auth
}  // namespace velo
