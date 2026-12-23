/**
 * velo_lock.h — solenoid lock control for the S3 gateway (portable logic).
 *
 * Rules, all enforced here and host-tested by firmware/tests/test_lock.cpp:
 *   - Hardware unlock mode is a build-time switch (VELO_HARDWARE_UNLOCK_ENABLED
 *     in config.h, default 0). While it is off the coil is NEVER energized.
 *   - When it is on, only RESULT_SUCCESS (a 200 with the success envelope
 *     from POST /rides/confirm) starts a pulse. A QR read alone, a rejected
 *     token, any HTTP/TLS/network/auth failure never does.
 *   - The pulse is non-blocking: start() energizes, update() (called from
 *     loop()) de-energizes after the configured duration, wrap-safe.
 *   - A pulse is never restarted or extended while one is running, and the
 *     same token never unlocks twice (the backend also makes tokens
 *     single-use; this is defence in depth).
 *
 * The firmware switch does not bypass the backend: with HARDWARE_ENABLED off
 * the backend answers 503 HARDWARE_DISABLED, which is never a success.
 *
 * The GPIO itself is driven through a callback so this file has no Arduino
 * dependency. The coil must be switched by an external driver (logic-level
 * MOSFET or relay module) with a flyback diode: never from the GPIO directly.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "velo_backend_result.h"
#include "velo_scanner.h"

namespace velo {
namespace lock {

constexpr uint32_t kMinPulseMs = 100;
constexpr uint32_t kMaxPulseMs = 10000;

class LockController {
 public:
  using PinWriter = void (*)(bool energized);

  LockController(bool hardware_enabled, uint32_t pulse_ms, PinWriter writer)
      : enabled_(hardware_enabled), pulse_ms_(pulse_ms), writer_(writer) {}

  // Drives the output to its inactive level. Call first thing in setup().
  void init() {
    energized_ = false;
    write(false);
  }

  // The backend's answer for `token`. Returns true if a pulse was started.
  bool on_result(const char* token, backend::ScanResult r, uint32_t now_ms) {
    if (!enabled_ || r != backend::RESULT_SUCCESS || !token) return false;
    if (energized_) return false;  // never extend or restart a running pulse
    if (has_last_ && strncmp(last_token_, token, scanner::kTokenLen + 1) == 0) return false;
    strncpy(last_token_, token, scanner::kTokenLen);
    last_token_[scanner::kTokenLen] = '\0';
    has_last_ = true;
    start_ms_ = now_ms;
    energized_ = true;
    pulses_++;
    write(true);
    return true;
  }

  // Call every loop(). Returns true when the pulse ended on this call.
  bool update(uint32_t now_ms) {
    if (!energized_ || (uint32_t)(now_ms - start_ms_) < pulse_ms_) return false;
    energized_ = false;
    write(false);
    return true;
  }

  bool enabled() const { return enabled_; }
  bool energized() const { return energized_; }
  uint32_t pulse_ms() const { return pulse_ms_; }
  uint32_t pulses() const { return pulses_; }

 private:
  void write(bool on) {
    if (writer_) writer_(on && enabled_);  // disabled: only ever writes inactive
  }

  bool enabled_;
  uint32_t pulse_ms_;
  PinWriter writer_;
  bool energized_ = false, has_last_ = false;
  uint32_t start_ms_ = 0, pulses_ = 0;
  char last_token_[scanner::kTokenLen + 1] = {};
};

}  // namespace lock
}  // namespace velo
