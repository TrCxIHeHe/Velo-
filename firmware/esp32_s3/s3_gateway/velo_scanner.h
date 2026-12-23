/**
 * velo_scanner.h — GROW GM861S barcode scanner support for the S3 gateway.
 *
 * The GM861S decodes QR codes on the module and prints the decoded text on
 * its TTL UART (9600 8N1, no parity, no flow control, CR tail by default).
 * The S3 reads that text, keeps only well-formed Velo ride tokens, suppresses
 * repeats, and sends each token to the backend as a signed
 * POST /rides/confirm (velo_device_auth.h).
 *
 * Reference: GM861S Bar Code Reader Module User Manual V1.1 (May 2023),
 * Hangzhou Grow Technology. Section numbers below refer to that manual.
 *
 * The module is configured over the same UART:
 *   §10.2 read zone : 7E 00 07 01 <addrH> <addrL> <count> <crcH> <crcL>
 *   §10.3 write zone: 7E 00 08 <n> <addrH> <addrL> <data x n> <crcH> <crcL>
 *   §10.4 save      : 7E 00 09 01 00 00 00 DE C8   (whole zone table -> flash)
 *   §2.1.2 heartbeat: 7E 00 0A 01 00 00 00 30 1A   -> 03 00 00 01 00 33 31
 *   reply           : 02 00 00 <len> <data x len> <crcH> <crcL>
 *   §1.6 setup codes: the ASCII serial command "_SET_CODE_OFF", then save.
 * CRC (§10.1) = CRC-CCITT, poly 0x1021, init 0, MSB first, no final XOR,
 * over Types..Datas (every byte after the two head bytes). A bad CRC or an
 * unknown command gets no reply. The manual allows "AB CD" in place of the
 * CRC; this driver never uses that, it always sends the real CRC.
 *
 * Zone writes take effect at once but are lost at power-off until saved
 * (§10.3); a save always writes the whole table (§10.4). configure() below
 * therefore reads first, changes only what differs, saves ONCE at the end and
 * only if something changed, then reads everything back.
 *
 * Portable (no Arduino dependencies): host-tested by
 * firmware/tests/test_scanner.cpp. Spec: docs/hardware/qr-scanner-gm861s.md.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "velo_backend_result.h"

namespace velo {
namespace scanner {

constexpr uint32_t kBaud = 9600;  // GM861S factory default (§2.1, Form 2-1)

// ── Zone-bit command frames (§10) ─────────────────────────────────────────────

// §10.1 reference algorithm, byte-wise form.
inline uint16_t crc_ccitt(const uint8_t* p, size_t n) {
  uint16_t crc = 0;
  while (n--) {
    crc ^= (uint16_t)(*p++) << 8;
    for (int i = 0; i < 8; i++) {
      crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
  }
  return crc;
}

constexpr uint8_t kTypeRead = 0x07;
constexpr uint8_t kTypeWrite = 0x08;
constexpr uint8_t kTypeSave = 0x09;
constexpr uint8_t kTypeHeartbeat = 0x0A;
constexpr size_t kMaxWriteBytes = 8;
constexpr size_t kMaxCommandBytes = 8 + kMaxWriteBytes;

// Writes 7E 00 <type> <len> <addrH> <addrL> <data...> <crc> into out.
// Returns the frame length, or 0 if it does not fit.
inline size_t build_command(uint8_t type, uint16_t addr, const uint8_t* data, size_t n,
                            uint8_t* out, size_t cap) {
  if (n == 0 || n > kMaxWriteBytes || cap < 8 + n) return 0;
  out[0] = 0x7E;
  out[1] = 0x00;
  out[2] = type;
  out[3] = (uint8_t)n;
  out[4] = (uint8_t)(addr >> 8);
  out[5] = (uint8_t)(addr & 0xFF);
  memcpy(out + 6, data, n);
  const uint16_t crc = crc_ccitt(out + 2, 4 + n);
  out[6 + n] = (uint8_t)(crc >> 8);
  out[7 + n] = (uint8_t)(crc & 0xFF);
  return 8 + n;
}

// §10.2: read `count` (1..kMaxWriteBytes) consecutive zone bytes from addr.
inline size_t build_read(uint16_t addr, uint8_t count, uint8_t* out, size_t cap) {
  if (count == 0 || count > kMaxWriteBytes || cap < 9) return 0;
  out[0] = 0x7E;
  out[1] = 0x00;
  out[2] = kTypeRead;
  out[3] = 0x01;
  out[4] = (uint8_t)(addr >> 8);
  out[5] = (uint8_t)(addr & 0xFF);
  out[6] = count;
  const uint16_t crc = crc_ccitt(out + 2, 5);
  out[7] = (uint8_t)(crc >> 8);
  out[8] = (uint8_t)(crc & 0xFF);
  return 9;
}

// §10.3
inline size_t build_write(uint16_t addr, const uint8_t* data, size_t n, uint8_t* out, size_t cap) {
  return build_command(kTypeWrite, addr, data, n, out, cap);
}

// §10.4: save the whole zone table to the module's internal flash.
inline size_t build_save(uint8_t* out, size_t cap) {
  const uint8_t zero = 0x00;
  return build_command(kTypeSave, 0x0000, &zero, 1, out, cap);
}

// §2.1.2: heartbeat; the module answers 03 00 00 01 00 33 31.
inline size_t build_heartbeat(uint8_t* out, size_t cap) {
  const uint8_t zero = 0x00;
  return build_command(kTypeHeartbeat, 0x0000, &zero, 1, out, cap);
}

// §1.6: "Send serial command: _SET_CODE_OFF", then the save command. The
// manual gives the command as this bare ASCII text: no frame, no CRC, no
// terminator, and documents no reply. Its effect is verified by reading
// kZoneSetupCode back (bit 1 = setup codes closed, §10.6).
constexpr char kSetCodeOffCommand[] = "_SET_CODE_OFF";
constexpr size_t kSetCodeOffLen = sizeof(kSetCodeOffCommand) - 1;

inline size_t build_set_code_off(uint8_t* out, size_t cap) {
  if (cap < kSetCodeOffLen) return 0;
  memcpy(out, kSetCodeOffCommand, kSetCodeOffLen);
  return kSetCodeOffLen;
}

// ── Reply parser ─────────────────────────────────────────────────────────────

constexpr size_t kMaxReplyData = 16;
constexpr uint32_t kReplyByteGapMs = 400;  // the module's own inter-byte limit (§10.2)

class ReplyParser {
 public:
  enum Event : uint8_t { NONE, REPLY, BAD };

  void reset() { state_ = HEAD1; }

  // Feed one byte. REPLY: a complete reply with a valid CRC (head(), data(),
  // len()). BAD: a reply-shaped frame that failed its CRC or was too long.
  Event feed(uint8_t b, uint32_t now_ms) {
    if (state_ != HEAD1 && (uint32_t)(now_ms - last_ms_) > kReplyByteGapMs) state_ = HEAD1;
    last_ms_ = now_ms;
    switch (state_) {
      case HEAD1:
        if (b == 0x02 || b == 0x03) {
          head_ = b;
          state_ = HEAD2;
        }
        return NONE;
      case HEAD2:
        state_ = (b == 0x00) ? TYPE : HEAD1;
        return NONE;
      case TYPE:
        hdr_[0] = b;
        state_ = (b == 0x00) ? LEN : HEAD1;
        return NONE;
      case LEN:
        hdr_[1] = b;
        if (b == 0 || b > kMaxReplyData) {  // 0 would mean 256 bytes: never expected
          state_ = HEAD1;
          return BAD;
        }
        len_ = b;
        got_ = 0;
        state_ = DATA;
        return NONE;
      case DATA:
        data_[got_++] = b;
        if (got_ == len_) state_ = CRC1;
        return NONE;
      case CRC1:
        crc_hi_ = b;
        state_ = CRC2;
        return NONE;
      case CRC2: {
        state_ = HEAD1;
        uint8_t buf[2 + kMaxReplyData];
        buf[0] = hdr_[0];
        buf[1] = hdr_[1];
        memcpy(buf + 2, data_, len_);
        const uint16_t want = crc_ccitt(buf, 2 + len_);
        return (want == (uint16_t)((crc_hi_ << 8) | b)) ? REPLY : BAD;
      }
    }
    return NONE;
  }

  uint8_t head() const { return head_; }
  const uint8_t* data() const { return data_; }
  uint8_t len() const { return len_; }

  // Write / save acknowledgement and heartbeat answer: <head> 00 00 01 00.
  bool is_ack(uint8_t head) const { return head_ == head && len_ == 1 && data_[0] == 0x00; }

 private:
  enum State : uint8_t { HEAD1, HEAD2, TYPE, LEN, DATA, CRC1, CRC2 };
  State state_ = HEAD1;
  uint8_t head_ = 0, hdr_[2] = {0, 0}, len_ = 0, got_ = 0, crc_hi_ = 0;
  uint8_t data_[kMaxReplyData] = {};
  uint32_t last_ms_ = 0;
};

// ── Settings the firmware enforces (§10.6 zone table) ─────────────────────────
// Read-modify-write: only the bits named below change; every other bit of a
// zone byte is kept as the module reports it.

constexpr uint16_t kZoneMode = 0x0000;       // bits 1-0: 00 manual 01 command 10 continuous 11 induction
constexpr uint16_t kZoneSetupCode = 0x0003;  // bit 1: 1 = setup codes CLOSED; bit 0: echo setup-code content
constexpr uint16_t kZoneOutput = 0x000D;     // bits 1-0: 00 serial 01 USB keyboard 11 USB virtual serial
constexpr uint16_t kZoneSameDelay = 0x0013;  // bit 7 enable, bits 6-0 delay x 100 ms
constexpr uint16_t kZoneDataEdit = 0x0060;   // bit 7 protocol, 6-5 tail type, 4 RF, 3 prefix,
                                             // 2 Code ID, 1 suffix, 0 tail on
constexpr uint8_t kSetupCodeClosedBit = 0x02;
constexpr uint8_t kSameCodeDelay100ms = 30;  // 3.0 s between reads of the same code

inline bool setup_codes_closed(uint8_t zone_0003) { return (zone_0003 & kSetupCodeClosedBit) != 0; }

struct Zone {
  uint16_t addr;
  uint8_t (*target)(uint8_t current);
};

inline uint8_t target_mode(uint8_t v) { return (uint8_t)((v & ~0x03) | 0x02); }
inline uint8_t target_output(uint8_t v) { return (uint8_t)(v & ~0x03); }
inline uint8_t target_same_delay(uint8_t) { return (uint8_t)(0x80 | kSameCodeDelay100ms); }
// Pure decoded data (no <03><len> protocol wrapper), CR tail on, and no RF
// text, prefix, Code ID or suffix: the line is exactly the QR content + CR.
inline uint8_t target_data_edit(uint8_t) { return 0x01; }

// Written with zone writes. Setup codes are NOT here: they are closed with
// the documented _SET_CODE_OFF command (§1.6), before anything else.
constexpr size_t kZoneCount = 4;
inline const Zone* enforced_zones() {
  static const Zone zones[kZoneCount] = {
      {kZoneMode, target_mode},
      {kZoneOutput, target_output},
      {kZoneSameDelay, target_same_delay},
      {kZoneDataEdit, target_data_edit},
  };
  return zones;
}

// ── Configuration procedure ──────────────────────────────────────────────────

// The UART link to the module. s3_gateway.ino implements it over Serial1; the
// host tests implement it with a simulated module.
class Port {
 public:
  // Sends a command frame and waits for one reply. True only when a reply
  // with a valid CRC arrived (then in rp). Decoded text is skipped.
  virtual bool transact(const uint8_t* cmd, size_t n, ReplyParser& rp) = 0;
  // Sends raw bytes that have no documented reply (the _SET_CODE_OFF text),
  // then waits for the module to act on them, discarding anything it prints.
  virtual bool send_raw(const uint8_t* bytes, size_t n) = 0;

 protected:
  ~Port() = default;
};

enum ConfigStatus : uint8_t {
  CONFIG_OK_UNCHANGED = 0,   // every setting already correct: nothing written or saved
  CONFIG_OK_SAVED,           // settings changed, saved once, verified after the save
  CONFIG_NO_HEARTBEAT,       // no (valid) answer to the heartbeat: wiring / power / baud
  CONFIG_READ_FAILED,        // a zone read got no valid reply
  CONFIG_SETUP_CODE_FAILED,  // _SET_CODE_OFF did not close setup codes
  CONFIG_WRITE_FAILED,       // a zone write was not acknowledged or did not read back
  CONFIG_SAVE_FAILED,        // the save command was not acknowledged
  CONFIG_VERIFY_FAILED,      // a setting differed when read back after the save
};

inline bool config_ok(ConfigStatus s) { return s == CONFIG_OK_UNCHANGED || s == CONFIG_OK_SAVED; }

inline const char* config_status_name(ConfigStatus s) {
  switch (s) {
    case CONFIG_OK_UNCHANGED: return "OK (already configured, nothing written)";
    case CONFIG_OK_SAVED: return "OK (settings changed, saved once, verified)";
    case CONFIG_NO_HEARTBEAT: return "no heartbeat reply (check wiring, 3.3 V, 9600 8N1)";
    case CONFIG_READ_FAILED: return "zone read failed";
    case CONFIG_SETUP_CODE_FAILED: return "_SET_CODE_OFF did not close setup codes";
    case CONFIG_WRITE_FAILED: return "zone write failed";
    case CONFIG_SAVE_FAILED: return "save to module flash failed";
    case CONFIG_VERIFY_FAILED: return "read-back after save differs";
    default: return "unknown";
  }
}

struct ConfigReport {
  ConfigStatus status = CONFIG_NO_HEARTBEAT;
  uint16_t addr = 0;              // zone involved in a failure
  uint8_t zone_writes = 0;        // zone write commands sent
  bool sent_set_code_off = false; // _SET_CODE_OFF was sent
  bool saved = false;             // the save command was sent and acknowledged
};

inline bool heartbeat(Port& port) {
  uint8_t cmd[kMaxCommandBytes];
  ReplyParser rp;
  const size_t n = build_heartbeat(cmd, sizeof(cmd));
  return n != 0 && port.transact(cmd, n, rp) && rp.is_ack(0x03);
}

inline bool read_zone(Port& port, uint16_t addr, uint8_t* value) {
  uint8_t cmd[kMaxCommandBytes];
  ReplyParser rp;
  const size_t n = build_read(addr, 1, cmd, sizeof(cmd));
  if (n == 0 || !port.transact(cmd, n, rp) || rp.head() != 0x02 || rp.len() != 1) return false;
  *value = rp.data()[0];
  return true;
}

inline bool write_zone(Port& port, uint16_t addr, uint8_t value) {
  uint8_t cmd[kMaxCommandBytes];
  ReplyParser rp;
  const size_t n = build_write(addr, &value, 1, cmd, sizeof(cmd));
  return n != 0 && port.transact(cmd, n, rp) && rp.is_ack(0x02);
}

inline bool save_zones(Port& port) {
  uint8_t cmd[kMaxCommandBytes];
  ReplyParser rp;
  const size_t n = build_save(cmd, sizeof(cmd));
  return n != 0 && port.transact(cmd, n, rp) && rp.is_ack(0x02);
}

// Reads every enforced setting and reports the first one that is wrong.
// ok=false: a read failed (addr names it).
inline bool all_settings_correct(Port& port, bool* ok, uint16_t* addr) {
  *ok = true;
  uint8_t v = 0;
  if (!read_zone(port, kZoneSetupCode, &v)) {
    *ok = false;
    *addr = kZoneSetupCode;
    return false;
  }
  if (!setup_codes_closed(v)) {
    *addr = kZoneSetupCode;
    return false;
  }
  const Zone* zones = enforced_zones();
  for (size_t i = 0; i < kZoneCount; i++) {
    if (!read_zone(port, zones[i].addr, &v)) {
      *ok = false;
      *addr = zones[i].addr;
      return false;
    }
    if (zones[i].target(v) != v) {
      *addr = zones[i].addr;
      return false;
    }
  }
  return true;
}

// The whole procedure, run at boot and on `scanner reconfigure`:
//   1. heartbeat;
//   2. setup codes: read zone 0x0003; if bit 1 is clear, send _SET_CODE_OFF
//      and read it back (this is done first, before any other change);
//   3. each enforced zone: read, and write + read back only if it differs;
//   4. if anything changed: ONE save, then read every setting back again.
// When everything is already correct it only reads: nothing is written and
// the module's flash is not touched. Fails closed at the first problem.
inline ConfigReport configure(Port& port) {
  ConfigReport r;
  if (!heartbeat(port)) {
    r.status = CONFIG_NO_HEARTBEAT;
    return r;
  }

  bool changed = false;
  uint8_t v = 0;
  if (!read_zone(port, kZoneSetupCode, &v)) {
    r.status = CONFIG_READ_FAILED;
    r.addr = kZoneSetupCode;
    return r;
  }
  if (!setup_codes_closed(v)) {
    uint8_t cmd[kSetCodeOffLen];
    const size_t n = build_set_code_off(cmd, sizeof(cmd));
    r.sent_set_code_off = true;
    if (n == 0 || !port.send_raw(cmd, n) || !read_zone(port, kZoneSetupCode, &v) ||
        !setup_codes_closed(v)) {
      r.status = CONFIG_SETUP_CODE_FAILED;
      r.addr = kZoneSetupCode;
      return r;
    }
    changed = true;
  }

  const Zone* zones = enforced_zones();
  for (size_t i = 0; i < kZoneCount; i++) {
    if (!read_zone(port, zones[i].addr, &v)) {
      r.status = CONFIG_READ_FAILED;
      r.addr = zones[i].addr;
      return r;
    }
    const uint8_t want = zones[i].target(v);
    if (want == v) continue;
    r.zone_writes++;
    uint8_t check = 0;
    if (!write_zone(port, zones[i].addr, want) || !read_zone(port, zones[i].addr, &check) ||
        check != want) {
      r.status = CONFIG_WRITE_FAILED;
      r.addr = zones[i].addr;
      return r;
    }
    changed = true;
  }

  if (!changed) {
    r.status = CONFIG_OK_UNCHANGED;
    return r;
  }
  if (!save_zones(port)) {
    r.status = CONFIG_SAVE_FAILED;
    return r;
  }
  r.saved = true;
  bool read_ok = true;
  if (!all_settings_correct(port, &read_ok, &r.addr)) {
    r.status = read_ok ? CONFIG_VERIFY_FAILED : CONFIG_READ_FAILED;
    return r;
  }
  r.status = CONFIG_OK_SAVED;
  return r;
}

// Back-off between automatic configuration retries: 30 s doubling to 5 min,
// so a module that keeps failing (for example a save that is applied but not
// acknowledged) is not written to every 30 s forever.
constexpr uint32_t kConfigRetryMinMs = 30000;
constexpr uint32_t kConfigRetryMaxMs = 300000;

inline uint32_t next_retry_delay(uint32_t current_ms) {
  if (current_ms < kConfigRetryMinMs) return kConfigRetryMinMs;
  return current_ms >= kConfigRetryMaxMs / 2 ? kConfigRetryMaxMs : current_ms * 2;
}

// ── Decoded-text line reader ─────────────────────────────────────────────────

constexpr size_t kMaxLineBytes = 128;
constexpr uint32_t kLineGapMs = 200;  // a pause this long ends a line without a tail

class LineReader {
 public:
  // Feed one byte. Returns true when a complete line is ready in line().
  // CR, LF and CRLF all end a line; the empty "line" between CR and LF is
  // not reported.
  bool feed(uint8_t b, uint32_t now_ms) {
    last_ms_ = now_ms;
    if (b == '\r' || b == '\n') return finish();
    if (len_ >= kMaxLineBytes) {
      overlong_ = true;  // keep dropping until the line ends, then discard it whole
      return false;
    }
    if (b < 0x20 || b > 0x7E) bad_ = true;  // tokens are printable ASCII only
    buf_[len_++] = (char)b;
    return false;
  }

  // Call when no byte arrived: ends a pending line after kLineGapMs of silence.
  bool poll(uint32_t now_ms) {
    if ((len_ == 0 && !overlong_) || (uint32_t)(now_ms - last_ms_) < kLineGapMs) return false;
    return finish();
  }

  // Drops any partial line (used after the UART was used for commands).
  void reset() {
    len_ = 0;
    overlong_ = false;
    bad_ = false;
  }

  bool idle() const { return len_ == 0 && !overlong_; }
  const char* line() const { return buf_; }
  size_t length() const { return out_len_; }
  uint32_t discarded() const { return discarded_; }

 private:
  bool finish() {
    const bool usable = len_ > 0 && !overlong_ && !bad_;
    if (!usable && (len_ > 0 || overlong_)) discarded_++;
    if (usable) {
      buf_[len_] = '\0';
      out_len_ = len_;
    }
    len_ = 0;
    overlong_ = false;
    bad_ = false;
    return usable;
  }

  char buf_[kMaxLineBytes + 1] = {};
  size_t len_ = 0, out_len_ = 0;
  bool overlong_ = false, bad_ = false;
  uint32_t last_ms_ = 0, discarded_ = 0;
};

// ── Ride token filter ────────────────────────────────────────────────────────
// Backend format: "rt2_" + secrets.token_urlsafe(16) = 22 URL-safe base64
// characters (backend/app/ride/service.py). Setup / configuration barcodes,
// URLs and other apps' QR codes never match, so they are never sent.

constexpr size_t kTokenPrefixLen = 4;
constexpr size_t kTokenBodyLen = 22;
constexpr size_t kTokenLen = kTokenPrefixLen + kTokenBodyLen;

inline bool is_ride_token(const char* s, size_t n) {
  if (!s || n != kTokenLen || memcmp(s, "rt2_", kTokenPrefixLen) != 0) return false;
  for (size_t i = kTokenPrefixLen; i < n; i++) {
    const char c = s[i];
    const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                    c == '-' || c == '_';
    if (!ok) return false;
  }
  return true;
}

// ── Repeat suppression and back-off ──────────────────────────────────────────
// A small fixed cache of recently sent tokens, so two riders alternating in
// front of the scanner do not make each other's tokens look new. The backend
// stays authoritative (tokens are single-use there); this only avoids
// pointless repeat requests.

constexpr uint32_t kFinalRepeatMs = 10000;   // same token after a final answer
constexpr uint32_t kTransientRetryMs = 3000; // same token after a transient failure
constexpr uint32_t kHoldOffMs = 15000;       // all tokens after auth/rate-limit/provisioning errors
constexpr size_t kRecentTokens = 4;

class TokenGate {
 public:
  enum Verdict : uint8_t { SEND, REPEAT, HOLD_OFF };

  Verdict check(const char* token, uint32_t now_ms) const {
    if (holding_ && (uint32_t)(now_ms - hold_start_ms_) < kHoldOffMs) return HOLD_OFF;
    const Entry* e = find(token);
    if (e && live(*e, now_ms)) return REPEAT;
    return SEND;
  }

  void record(const char* token, backend::ScanResult r, uint32_t now_ms) {
    Entry* e = find(token);
    if (!e) e = victim(now_ms);
    strncpy(e->token, token, kTokenLen);
    e->token[kTokenLen] = '\0';
    e->used = true;
    e->ms = now_ms;
    e->final = backend::is_final(r);
    holding_ = r == backend::RESULT_AUTH_FAILED || r == backend::RESULT_RATE_LIMITED ||
               r == backend::RESULT_NOT_PROVISIONED;
    if (holding_) hold_start_ms_ = now_ms;
  }

 private:
  struct Entry {
    char token[kTokenLen + 1] = {};
    bool used = false, final = false;
    uint32_t ms = 0;
  };

  static uint32_t window(const Entry& e) { return e.final ? kFinalRepeatMs : kTransientRetryMs; }
  static bool live(const Entry& e, uint32_t now_ms) {
    return e.used && (uint32_t)(now_ms - e.ms) < window(e);  // wrap-safe
  }

  const Entry* find(const char* token) const {
    for (size_t i = 0; i < kRecentTokens; i++) {
      if (entries_[i].used && strncmp(entries_[i].token, token, kTokenLen + 1) == 0) {
        return &entries_[i];
      }
    }
    return nullptr;
  }
  Entry* find(const char* token) {
    return const_cast<Entry*>(static_cast<const TokenGate*>(this)->find(token));
  }

  // An unused or expired slot, otherwise the oldest entry.
  Entry* victim(uint32_t now_ms) {
    Entry* oldest = &entries_[0];
    for (size_t i = 0; i < kRecentTokens; i++) {
      Entry& e = entries_[i];
      if (!live(e, now_ms)) return &e;
      if ((uint32_t)(now_ms - e.ms) > (uint32_t)(now_ms - oldest->ms)) oldest = &e;
    }
    return oldest;
  }

  Entry entries_[kRecentTokens];
  bool holding_ = false;
  uint32_t hold_start_ms_ = 0;
};

}  // namespace scanner
}  // namespace velo
