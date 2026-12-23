// Host unit tests for the GM861S scanner support (velo_scanner.h).
// Build/run: firmware/tests/run_host_tests.sh
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "../esp32_s3/s3_gateway/velo_scanner.h"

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
using namespace velo::scanner;
using backend::ScanResult;

static const char* kToken = "rt2_AbCdEfGhIjKlMnOpQr-_09";  // 4 + 22
static const char* kToken2 = "rt2_zzzzzzzzzzzzzzzzzzzzzz";
static const char* kToken3 = "rt2_3333333333333333333333";
static const char* kToken4 = "rt2_4444444444444444444444";
static const char* kToken5 = "rt2_5555555555555555555555";

static bool bytes_eq(const uint8_t* a, size_t n, std::vector<uint8_t> b) {
  return n == b.size() && std::memcmp(a, b.data(), n) == 0;
}

// ── Frames: byte-exact against the GM861S V1.1 manual's examples ─────────────

static void test_crc_and_frames_match_manual() {
  uint8_t f[kMaxCommandBytes];
  // §10.2: read 0x000A -> 7E 00 07 01 00 0A 01 EE 8A
  size_t n = build_read(0x000A, 1, f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x07, 0x01, 0x00, 0x0A, 0x01, 0xEE, 0x8A}));
  // §10.3: write 0x3E at 0x000A -> 7E 00 08 01 00 0A 3E 4C CF
  const uint8_t v = 0x3E;
  n = build_write(0x000A, &v, 1, f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x08, 0x01, 0x00, 0x0A, 0x3E, 0x4C, 0xCF}));
  // §10.4 / Appendix B: save -> 7E 00 09 01 00 00 00 DE C8
  n = build_save(f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x09, 0x01, 0x00, 0x00, 0x00, 0xDE, 0xC8}));
  // §2.1.2: heartbeat -> 7E 00 0A 01 00 00 00 30 1A
  n = build_heartbeat(f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x0A, 0x01, 0x00, 0x00, 0x00, 0x30, 0x1A}));
  // §10.5: reset to defaults (write 0x50 at 0x00D9) -> ... 81 D3
  const uint8_t reset = 0x50;
  n = build_write(0x00D9, &reset, 1, f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x08, 0x01, 0x00, 0xD9, 0x50, 0x81, 0xD3}));
  // Appendix B: two-byte write "baud rate to 9600" -> 7E 00 08 02 00 2A 39 01 A7 EA
  const uint8_t baud[] = {0x39, 0x01};
  n = build_write(0x002A, baud, 2, f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x08, 0x02, 0x00, 0x2A, 0x39, 0x01, 0xA7, 0xEA}));
  // Appendix B: two-byte read "find baud rate" -> 7E 00 07 01 00 2A 02 D8 0F
  n = build_read(0x002A, 2, f, sizeof f);
  CHECK(bytes_eq(f, n, {0x7E, 0x00, 0x07, 0x01, 0x00, 0x2A, 0x02, 0xD8, 0x0F}));
  // Reply CRCs from the manual: (00 01 3E) -> E4 AC, (00 01 00) -> 33 31
  const uint8_t r1[] = {0x00, 0x01, 0x3E};
  CHECK(crc_ccitt(r1, 3) == 0xE4AC);
  const uint8_t r2[] = {0x00, 0x01, 0x00};
  CHECK(crc_ccitt(r2, 3) == 0x3331);
  // The driver never uses the manual's "AB CD" CRC bypass.
  n = build_save(f, sizeof f);
  CHECK(!(f[n - 2] == 0xAB && f[n - 1] == 0xCD));
  // Bounds: refused, never overflowed.
  CHECK(build_read(0x0000, 0, f, sizeof f) == 0);
  CHECK(build_read(0x0000, 1, f, 8) == 0);
  uint8_t big[kMaxWriteBytes + 1] = {};
  CHECK(build_write(0x0000, big, sizeof big, f, sizeof f) == 0);
  CHECK(build_write(0x0000, big, 1, f, 8) == 0);
}

// ── _SET_CODE_OFF (§1.6) ─────────────────────────────────────────────────────

static void test_set_code_off_command() {
  uint8_t out[32] = {};  // zeroed: GCC 13 + ASan flags maybe-uninitialized otherwise
  const size_t n = build_set_code_off(out, sizeof out);
  // Exactly the ASCII text from the manual: no frame head, CRC or terminator.
  CHECK(n == 13);
  CHECK(std::string(reinterpret_cast<char*>(out), n) == "_SET_CODE_OFF");
  CHECK(out[0] != 0x7E);
  CHECK(out[n - 1] != '\r' && out[n - 1] != '\n');
  CHECK(build_set_code_off(out, 12) == 0);  // too small: refused
  // Zone 0x0003 bit 1 means "setup codes closed"; bit 0 is "echo setup-code
  // content" (§10.6). The GM803 driver set bit 0, which on a GM861S would NOT
  // close setup codes: guard against that regression.
  CHECK(setup_codes_closed(0x02));
  CHECK(setup_codes_closed(0xFF));
  CHECK(!setup_codes_closed(0x01));
  CHECK(!setup_codes_closed(0x00));
  CHECK(!setup_codes_closed(0xFD));
}

// ── Reply parser ─────────────────────────────────────────────────────────────

static ReplyParser::Event feed_all(ReplyParser& p, std::vector<uint8_t> bytes, uint32_t t0 = 1000,
                                   uint32_t step = 1) {
  ReplyParser::Event last = ReplyParser::NONE;
  uint32_t t = t0;
  for (uint8_t b : bytes) {
    const auto e = p.feed(b, t);
    t += step;
    if (e != ReplyParser::NONE) last = e;
  }
  return last;
}

static void test_reply_parser() {
  ReplyParser p;
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x3E, 0xE4, 0xAC}) == ReplyParser::REPLY);
  CHECK(p.head() == 0x02 && p.len() == 1 && p.data()[0] == 0x3E);
  CHECK(!p.is_ack(0x02));
  // Write/save ACK and heartbeat answer (§10.3, §10.4, §2.1.2).
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x00, 0x33, 0x31}) == ReplyParser::REPLY);
  CHECK(p.is_ack(0x02) && !p.is_ack(0x03));
  CHECK(feed_all(p, {0x03, 0x00, 0x00, 0x01, 0x00, 0x33, 0x31}) == ReplyParser::REPLY);
  CHECK(p.head() == 0x03 && p.is_ack(0x03) && !p.is_ack(0x02));
  // Bad CRC.
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x3E, 0xE4, 0xAD}) == ReplyParser::BAD);
  // Garbage and decoded text before a reply are skipped.
  std::vector<uint8_t> noisy = {'r', 't', '2', '_', 'x', '\r', 0x7E, 0x02, 0x01};
  for (uint8_t b : std::vector<uint8_t>{0x02, 0x00, 0x00, 0x01, 0x3E, 0xE4, 0xAC}) noisy.push_back(b);
  CHECK(feed_all(p, noisy) == ReplyParser::REPLY && p.data()[0] == 0x3E);
  // Oversized length is rejected, then the parser recovers.
  CHECK(feed_all(p, {0x02, 0x00, 0x00, (uint8_t)(kMaxReplyData + 1)}) == ReplyParser::BAD);
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x00, 0x33, 0x31}) == ReplyParser::REPLY);
  // Truncated reply, then a gap longer than the module's limit: restart cleanly.
  p.reset();
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01}, 5000) == ReplyParser::NONE);
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x3E, 0xE4, 0xAC}, 5000 + kReplyByteGapMs + 10) ==
        ReplyParser::REPLY);
  // Without the gap, the same bytes would be read as the truncated reply's data.
  p.reset();
  feed_all(p, {0x02, 0x00, 0x00, 0x01}, 8000);
  CHECK(feed_all(p, {0x02, 0x00, 0x00, 0x01, 0x3E, 0xE4, 0xAC}, 8010) != ReplyParser::REPLY ||
        p.data()[0] != 0x3E);
}

// ── Enforced zone settings ───────────────────────────────────────────────────

static void test_zone_targets() {
  CHECK(target_mode(0x00) == 0x02);  // manual -> continuous
  CHECK(target_mode(0x03) == 0x02);  // induction -> continuous
  CHECK(target_mode(0xF3) == 0xF2);  // LED / mute / light bits kept
  CHECK(target_output(0x3F) == 0x3C);  // USB virtual serial -> serial, encodings kept
  CHECK(target_output(0x01) == 0x00);  // USB keyboard -> serial
  CHECK(target_same_delay(0x00) == 0x80 + 30);  // on, 3.0 s
  CHECK(target_data_edit(0xFF) == 0x01);  // pure data, CR tail, no prefix/suffix/CodeID/RF
  CHECK(target_data_edit(0x01) == 0x01);
  const Zone* z = enforced_zones();
  CHECK(z[0].addr == kZoneMode && z[1].addr == kZoneOutput && z[2].addr == kZoneSameDelay &&
        z[3].addr == kZoneDataEdit);
  // Setup codes are never set with a zone write (they use _SET_CODE_OFF).
  for (size_t i = 0; i < kZoneCount; i++) CHECK(z[i].addr != kZoneSetupCode);
  // Idempotent: applying a target to its own output changes nothing.
  for (size_t i = 0; i < kZoneCount; i++) {
    for (int v = 0; v < 256; v++) {
      const uint8_t once = z[i].target((uint8_t)v);
      CHECK(z[i].target(once) == once);
    }
  }
}

// ── Simulated GM861S module ──────────────────────────────────────────────────
// Parses each command frame (rejecting bad CRCs, like the module: no reply),
// keeps a RAM zone table and a flash copy, and counts what the driver did.

class FakeModule : public Port {
 public:
  uint8_t ram[256] = {};
  uint8_t flash[256] = {};
  // Behaviour switches.
  bool alive = true;
  bool set_code_off_works = true;
  bool ack_writes = true;
  bool ack_save = true;
  bool save_corrupts_mode = false;  // the module stores something else on save
  // Counters / log.
  int heartbeats = 0, reads = 0, writes = 0, saves = 0, set_code_offs = 0, bad_frames = 0;
  std::vector<std::string> log;

  FakeModule() {
    // Factory-like defaults: setup codes ON (bit 1 clear), manual mode,
    // serial output, same-code delay off, CR tail on.
    ram[kZoneMode] = 0xD0;  // LED/mute/light bits set, mode 00
    ram[kZoneSetupCode] = 0x00;
    ram[kZoneOutput] = 0x00;
    ram[kZoneSameDelay] = 0x00;
    ram[kZoneDataEdit] = 0x01;
    std::memcpy(flash, ram, sizeof ram);
  }

  void power_cycle() { std::memcpy(ram, flash, sizeof ram); }

  bool transact(const uint8_t* cmd, size_t n, ReplyParser& rp) override {
    rp.reset();
    if (!alive || n < 9 || cmd[0] != 0x7E || cmd[1] != 0x00) return false;
    const size_t body = n - 4;  // Types..Datas
    const uint16_t crc = crc_ccitt(cmd + 2, body);
    if (cmd[n - 2] != (crc >> 8) || cmd[n - 1] != (crc & 0xFF)) {
      bad_frames++;
      return false;  // no reply
    }
    const uint8_t type = cmd[2], len = cmd[3];
    const uint16_t addr = (uint16_t)((cmd[4] << 8) | cmd[5]);
    switch (type) {
      case kTypeHeartbeat:
        heartbeats++;
        log.push_back("heartbeat");
        return reply(rp, 0x03, 0x00);
      case kTypeRead:
        reads++;
        if (len != 1 || cmd[6] != 1 || addr > 0xFF) return false;
        return reply(rp, 0x02, ram[addr]);
      case kTypeWrite:
        writes++;
        log.push_back("write");
        if (!ack_writes) return false;
        for (uint8_t i = 0; i < len; i++) ram[(addr + i) & 0xFF] = cmd[6 + i];
        return reply(rp, 0x02, 0x00);
      case kTypeSave:
        saves++;
        log.push_back("save");
        if (!ack_save) return false;
        std::memcpy(flash, ram, sizeof ram);
        if (save_corrupts_mode) ram[kZoneMode] = flash[kZoneMode] = 0x00;
        return reply(rp, 0x02, 0x00);
    }
    return false;
  }

  bool send_raw(const uint8_t* bytes, size_t n) override {
    if (!alive) return true;  // the driver cannot tell: verified by read-back
    if (std::string(reinterpret_cast<const char*>(bytes), n) == "_SET_CODE_OFF") {
      set_code_offs++;
      log.push_back("set_code_off");
      if (set_code_off_works) ram[kZoneSetupCode] |= kSetupCodeClosedBit;
    }
    return true;
  }

 private:
  // Builds a real reply frame and feeds it through the parser byte by byte.
  static bool reply(ReplyParser& rp, uint8_t head, uint8_t data) {
    uint8_t f[7] = {head, 0x00, 0x00, 0x01, data, 0, 0};
    const uint16_t crc = crc_ccitt(f + 2, 3);
    f[5] = (uint8_t)(crc >> 8);
    f[6] = (uint8_t)(crc & 0xFF);
    ReplyParser::Event e = ReplyParser::NONE;
    for (int i = 0; i < 7; i++) e = rp.feed(f[i], 1000 + (uint32_t)i);
    return e == ReplyParser::REPLY;
  }
};

static bool flash_has_targets(const FakeModule& m) {
  return setup_codes_closed(m.flash[kZoneSetupCode]) && m.flash[kZoneMode] == 0xD2 &&
         (m.flash[kZoneOutput] & 0x03) == 0 && m.flash[kZoneSameDelay] == 0x80 + 30 &&
         m.flash[kZoneDataEdit] == 0x01;
}

static void test_configure_first_boot_saves_once() {
  FakeModule m;
  const ConfigReport r = configure(m);
  CHECK(r.status == CONFIG_OK_SAVED);
  CHECK(config_ok(r.status));
  CHECK(r.sent_set_code_off && m.set_code_offs == 1);
  CHECK(r.zone_writes == 2 && m.writes == 2);  // mode and same-code delay differed
  CHECK(r.saved && m.saves == 1);              // ONE save after all changes
  CHECK(m.bad_frames == 0);                    // every frame had a valid CRC
  CHECK(flash_has_targets(m));
  CHECK(m.ram[kZoneMode] == 0xD2);  // other bits of the mode zone kept
  // Order: heartbeat, setup codes closed first, then zone writes, then save last.
  CHECK(m.log.size() == 5);
  CHECK(m.log[0] == "heartbeat" && m.log[1] == "set_code_off");
  CHECK(m.log[2] == "write" && m.log[3] == "write" && m.log[4] == "save");
}

static void test_configure_second_boot_writes_nothing() {
  FakeModule m;
  CHECK(configure(m).status == CONFIG_OK_SAVED);
  m.power_cycle();  // settings come back from the module's flash
  const int writes = m.writes, saves = m.saves, offs = m.set_code_offs;
  const ConfigReport r = configure(m);
  CHECK(r.status == CONFIG_OK_UNCHANGED);
  CHECK(!r.sent_set_code_off && r.zone_writes == 0 && !r.saved);
  CHECK(m.writes == writes && m.saves == saves && m.set_code_offs == offs);
  // Many boots: still no writes, the flash is never touched again.
  for (int i = 0; i < 10; i++) {
    m.power_cycle();
    CHECK(configure(m).status == CONFIG_OK_UNCHANGED);
  }
  CHECK(m.writes == writes && m.saves == saves);
}

static void test_configure_already_correct_module() {
  FakeModule m;
  m.ram[kZoneSetupCode] = 0x02;
  m.ram[kZoneMode] = 0xD2;
  m.ram[kZoneSameDelay] = 0x80 + 30;
  const ConfigReport r = configure(m);
  CHECK(r.status == CONFIG_OK_UNCHANGED && m.writes == 0 && m.saves == 0 && m.set_code_offs == 0);
}

static void test_configure_only_setup_code_differs() {
  FakeModule m;
  m.ram[kZoneMode] = 0xD2;
  m.ram[kZoneSameDelay] = 0x80 + 30;
  m.ram[kZoneSetupCode] = 0x01;  // bit 0 (echo) set, bit 1 clear: setup codes still OPEN
  const ConfigReport r = configure(m);
  CHECK(r.status == CONFIG_OK_SAVED && m.set_code_offs == 1 && m.writes == 0 && m.saves == 1);
  CHECK(m.ram[kZoneSetupCode] == 0x03);  // bit 0 left as the module had it
}

static void test_configure_failures_fail_closed() {
  {  // Scanner absent / unpowered.
    FakeModule m;
    m.alive = false;
    const ConfigReport r = configure(m);
    CHECK(r.status == CONFIG_NO_HEARTBEAT && !config_ok(r.status));
    CHECK(m.writes == 0 && m.saves == 0 && m.set_code_offs == 0);
  }
  {  // _SET_CODE_OFF has no effect: nothing else is written, nothing saved.
    FakeModule m;
    m.set_code_off_works = false;
    const ConfigReport r = configure(m);
    CHECK(r.status == CONFIG_SETUP_CODE_FAILED && r.addr == kZoneSetupCode);
    CHECK(m.writes == 0 && m.saves == 0);
  }
  {  // A zone write is not acknowledged: no save.
    FakeModule m;
    m.ack_writes = false;
    const ConfigReport r = configure(m);
    CHECK(r.status == CONFIG_WRITE_FAILED && r.addr == kZoneMode && m.saves == 0);
  }
  {  // Save not acknowledged.
    FakeModule m;
    m.ack_save = false;
    const ConfigReport r = configure(m);
    CHECK(r.status == CONFIG_SAVE_FAILED && !r.saved && m.saves == 1);
  }
  {  // Read-back after the save differs.
    FakeModule m;
    m.save_corrupts_mode = true;
    const ConfigReport r = configure(m);
    CHECK(r.status == CONFIG_VERIFY_FAILED && r.addr == kZoneMode && m.saves == 1);
  }
}

static void test_settings_lost_without_save() {
  // Zone writes are volatile (§10.3): without the save they vanish at power-off.
  FakeModule m;
  CHECK(write_zone(m, kZoneMode, 0xD2));
  m.power_cycle();
  uint8_t v = 0;
  CHECK(read_zone(m, kZoneMode, &v) && v == 0xD0);
  // configure() repairs it and saves once.
  CHECK(configure(m).status == CONFIG_OK_SAVED && m.saves == 1);
  m.power_cycle();
  CHECK(read_zone(m, kZoneMode, &v) && v == 0xD2);
}

static void test_read_only_verify_and_heartbeat() {
  FakeModule m;
  bool ok = false;
  uint16_t addr = 0xFFFF;
  CHECK(heartbeat(m));
  CHECK(!all_settings_correct(m, &ok, &addr) && ok && addr == kZoneSetupCode);
  CHECK(m.writes == 0 && m.saves == 0);  // verify never writes
  CHECK(configure(m).status == CONFIG_OK_SAVED);
  CHECK(all_settings_correct(m, &ok, &addr) && ok);
  m.alive = false;
  CHECK(!heartbeat(m));
  CHECK(!all_settings_correct(m, &ok, &addr) && !ok);
}

static void test_retry_backoff() {
  CHECK(next_retry_delay(0) == kConfigRetryMinMs);
  CHECK(next_retry_delay(kConfigRetryMinMs) == 2 * kConfigRetryMinMs);
  uint32_t d = kConfigRetryMinMs;
  for (int i = 0; i < 20; i++) d = next_retry_delay(d);
  CHECK(d == kConfigRetryMaxMs);
}

// ── Line reader ──────────────────────────────────────────────────────────────

static std::vector<std::string> read_lines(LineReader& r, const std::string& s, uint32_t t = 100) {
  std::vector<std::string> out;
  for (char c : s) {
    if (r.feed((uint8_t)c, t++)) out.emplace_back(r.line(), r.length());
  }
  return out;
}

static void test_line_reader() {
  LineReader r;
  auto l = read_lines(r, std::string(kToken) + "\r");
  CHECK(l.size() == 1 && l[0] == kToken);
  l = read_lines(r, std::string(kToken) + "\n");
  CHECK(l.size() == 1 && l[0] == kToken);
  l = read_lines(r, std::string(kToken) + "\r\n" + kToken2 + "\r\n");  // CRLF: no empty lines
  CHECK(l.size() == 2 && l[0] == kToken && l[1] == kToken2);
  l = read_lines(r, "\r\n\r\n\n\r");  // bare terminators: nothing reported, nothing discarded
  CHECK(l.empty());
  // Partial reads across calls.
  l = read_lines(r, "rt2_AbCdEfGh");
  CHECK(l.empty() && !r.idle());
  l = read_lines(r, "IjKlMnOpQr-_09\r");
  CHECK(l.size() == 1 && l[0] == kToken && r.idle());
  // Overlong line is dropped whole, and the next line is read normally.
  const uint32_t d0 = r.discarded();
  l = read_lines(r, std::string(kMaxLineBytes + 50, 'A') + "\r" + kToken + "\r");
  CHECK(l.size() == 1 && l[0] == kToken);
  CHECK(r.discarded() == d0 + 1);
  // Overlong input arriving in pieces, then a valid line.
  read_lines(r, std::string(kMaxLineBytes - 1, 'C'));
  read_lines(r, std::string(10, 'D'));
  l = read_lines(r, std::string("tail\r") + kToken2 + "\r");
  CHECK(l.size() == 1 && l[0] == kToken2);
  CHECK(r.discarded() == d0 + 2);
  // Exactly kMaxLineBytes is still accepted.
  l = read_lines(r, std::string(kMaxLineBytes, 'B') + "\r");
  CHECK(l.size() == 1 && l[0].size() == kMaxLineBytes);
  // Non-printable bytes poison the line, and the next one is fine.
  l = read_lines(r, std::string("rt2_\x01xyz") + "\r" + kToken + "\r");
  CHECK(l.size() == 1 && l[0] == kToken);
  // A protocol-wrapped output (<03><len><data>) is never taken as text.
  l = read_lines(r, std::string("\x03\x1a") + kToken + "\r");
  CHECK(l.empty());
  // reset() drops a partial line.
  read_lines(r, "rt2_partial");
  r.reset();
  CHECK(r.idle());
  l = read_lines(r, std::string(kToken) + "\r");
  CHECK(l.size() == 1 && l[0] == kToken);
  // A pause ends a line that has no tail.
  LineReader g;
  read_lines(g, kToken, 1000);  // last byte at t = 1025
  CHECK(!g.poll(1025 + kLineGapMs - 1));
  CHECK(g.poll(1025 + kLineGapMs));
  CHECK(std::string(g.line(), g.length()) == kToken);
  CHECK(!g.poll(99999));  // nothing pending
  // A pause also ends (and discards) an overlong line.
  LineReader o;
  read_lines(o, std::string(kMaxLineBytes + 5, 'Z'), 0);
  CHECK(!o.poll(kMaxLineBytes + 5 + kLineGapMs));  // discarded, not reported
  CHECK(o.discarded() == 1 && o.idle());
}

// ── Token filter ─────────────────────────────────────────────────────────────

static void test_token_filter() {
  CHECK(is_ride_token(kToken, std::strlen(kToken)));
  CHECK(is_ride_token(kToken2, std::strlen(kToken2)));
  CHECK(!is_ride_token("rt1_AbCdEfGhIjKlMnOpQr-_09", 26));          // wrong prefix
  CHECK(!is_ride_token("RT2_AbCdEfGhIjKlMnOpQr-_09", 26));          // case matters
  CHECK(!is_ride_token("rt2_AbCdEfGhIjKlMnOpQr-_0", 25));           // short
  CHECK(!is_ride_token("rt2_AbCdEfGhIjKlMnOpQr-_090", 27));         // long
  CHECK(!is_ride_token("rt2_AbCdEfGhIjKlMnOpQr+/09", 26));          // not URL-safe
  CHECK(!is_ride_token("rt2_AbCdEfGh\"jKlMnOpQr-_09", 26));         // would break the JSON
  CHECK(!is_ride_token("rt2_AbCdEfGh jKlMnOpQr-_09", 26));          // space
  CHECK(!is_ride_token("https://example.com/rt2_abcdefghijk", 35));  // other QR content
  CHECK(!is_ride_token("]Q1rt2_AbCdEfGhIjKlMnOpQr-_09", 29));       // AIM ID prefix
  CHECK(!is_ride_token("_SET_CODE_OFF", 13));                       // configuration text
  CHECK(!is_ride_token(nullptr, 0));
}

// ── Repeat suppression and back-off ──────────────────────────────────────────

static void test_token_gate() {
  TokenGate g;
  CHECK(g.check(kToken, 0) == TokenGate::SEND);
  g.record(kToken, backend::RESULT_SUCCESS, 1000);
  CHECK(g.check(kToken, 1000 + kFinalRepeatMs - 1) == TokenGate::REPEAT);
  CHECK(g.check(kToken, 1000 + kFinalRepeatMs) == TokenGate::SEND);
  CHECK(g.check(kToken2, 1001) == TokenGate::SEND);  // a different rider is never held up

  g.record(kToken2, backend::RESULT_TOKEN_REJECTED, 20000);
  CHECK(g.check(kToken2, 20000 + kFinalRepeatMs - 1) == TokenGate::REPEAT);

  g.record(kToken, backend::RESULT_BACKEND_UNAVAILABLE, 40000);  // transient: short retry
  CHECK(g.check(kToken, 40000 + kTransientRetryMs - 1) == TokenGate::REPEAT);
  CHECK(g.check(kToken, 40000 + kTransientRetryMs) == TokenGate::SEND);

  const ScanResult holds[] = {backend::RESULT_AUTH_FAILED, backend::RESULT_RATE_LIMITED,
                              backend::RESULT_NOT_PROVISIONED};
  for (ScanResult r : holds) {
    TokenGate h;
    h.record(kToken, r, 50000);
    CHECK(h.check(kToken2, 50000 + kHoldOffMs - 1) == TokenGate::HOLD_OFF);
    CHECK(h.check(kToken2, 50000 + kHoldOffMs) == TokenGate::SEND);
    h.record(kToken2, backend::RESULT_SUCCESS, 70000);  // a good answer ends the hold-off
    CHECK(h.check(kToken3, 70001) == TokenGate::SEND);
  }
  // millis() wrap-around.
  TokenGate w;
  w.record(kToken, backend::RESULT_SUCCESS, 0xFFFFFF00u);
  CHECK(w.check(kToken, 0x00000010u) == TokenGate::REPEAT);
  CHECK(w.check(kToken, 0xFFFFFF00u + kFinalRepeatMs) == TokenGate::SEND);
}

static void test_token_gate_recent_cache() {
  // Two riders alternating: both stay suppressed (the old gate remembered only
  // the last token, so A, B, A re-sent A).
  TokenGate g;
  g.record(kToken, backend::RESULT_SUCCESS, 1000);
  g.record(kToken2, backend::RESULT_TOKEN_REJECTED, 1100);
  CHECK(g.check(kToken, 1200) == TokenGate::REPEAT);
  CHECK(g.check(kToken2, 1200) == TokenGate::REPEAT);
  CHECK(g.check(kToken3, 1200) == TokenGate::SEND);  // unrelated tokens are not blocked
  // Fill the cache; a fifth token evicts the oldest live entry only.
  g.record(kToken3, backend::RESULT_SUCCESS, 1300);
  g.record(kToken4, backend::RESULT_SUCCESS, 1400);
  g.record(kToken5, backend::RESULT_SUCCESS, 1500);
  CHECK(g.check(kToken, 1600) == TokenGate::SEND);  // evicted (backend is still authoritative)
  CHECK(g.check(kToken2, 1600) == TokenGate::REPEAT);
  CHECK(g.check(kToken5, 1600) == TokenGate::REPEAT);
  // Expired entries are reused before live ones are evicted.
  TokenGate e;
  e.record(kToken, backend::RESULT_BACKEND_UNAVAILABLE, 0);  // expires after 3 s
  e.record(kToken2, backend::RESULT_SUCCESS, 100);
  e.record(kToken3, backend::RESULT_SUCCESS, 200);
  e.record(kToken4, backend::RESULT_SUCCESS, 300);
  e.record(kToken5, backend::RESULT_SUCCESS, 5000);  // takes kToken's expired slot
  CHECK(e.check(kToken2, 5001) == TokenGate::REPEAT);
  CHECK(e.check(kToken3, 5001) == TokenGate::REPEAT);
  CHECK(e.check(kToken4, 5001) == TokenGate::REPEAT);
  CHECK(e.check(kToken5, 5001) == TokenGate::REPEAT);
  // Re-recording a token updates its entry instead of taking a new slot.
  TokenGate u;
  for (int i = 0; i < 10; i++) u.record(kToken, backend::RESULT_SUCCESS, 1000u + (uint32_t)i);
  u.record(kToken2, backend::RESULT_SUCCESS, 2000);
  u.record(kToken3, backend::RESULT_SUCCESS, 2001);
  u.record(kToken4, backend::RESULT_SUCCESS, 2002);
  CHECK(u.check(kToken, 2003) == TokenGate::REPEAT);
  // Eviction picks the oldest across a millis() wrap.
  TokenGate wr;
  wr.record(kToken, backend::RESULT_SUCCESS, 0xFFFFF000u);
  wr.record(kToken2, backend::RESULT_SUCCESS, 0xFFFFF800u);
  wr.record(kToken3, backend::RESULT_SUCCESS, 0x00000100u);
  wr.record(kToken4, backend::RESULT_SUCCESS, 0x00000200u);
  wr.record(kToken5, backend::RESULT_SUCCESS, 0x00000300u);
  CHECK(wr.check(kToken, 0x00000400u) == TokenGate::SEND);    // oldest, evicted
  CHECK(wr.check(kToken2, 0x00000400u) == TokenGate::REPEAT);
}

int main() {
  struct {
    const char* name;
    void (*fn)();
  } tests[] = {
      {"crc_and_frames_match_manual", test_crc_and_frames_match_manual},
      {"set_code_off_command", test_set_code_off_command},
      {"reply_parser", test_reply_parser},
      {"zone_targets", test_zone_targets},
      {"configure_first_boot_saves_once", test_configure_first_boot_saves_once},
      {"configure_second_boot_writes_nothing", test_configure_second_boot_writes_nothing},
      {"configure_already_correct_module", test_configure_already_correct_module},
      {"configure_only_setup_code_differs", test_configure_only_setup_code_differs},
      {"configure_failures_fail_closed", test_configure_failures_fail_closed},
      {"settings_lost_without_save", test_settings_lost_without_save},
      {"read_only_verify_and_heartbeat", test_read_only_verify_and_heartbeat},
      {"retry_backoff", test_retry_backoff},
      {"line_reader", test_line_reader},
      {"token_filter", test_token_filter},
      {"token_gate", test_token_gate},
      {"token_gate_recent_cache", test_token_gate_recent_cache},
  };
  for (auto& t : tests) {
    const int before = g_failures;
    t.fn();
    std::printf("%s %s\n", g_failures == before ? "ok  " : "FAIL", t.name);
  }
  std::printf("scanner: %d checks, %d failures\n", g_checks, g_failures);
  return g_failures ? 1 : 0;
}
