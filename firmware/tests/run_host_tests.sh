#!/usr/bin/env bash
# Host-side firmware tests (no ESP32 needed). Used by CI (firmware-host job).
#
#   bash firmware/tests/run_host_tests.sh
#
# Builds and runs the GM861S scanner, auth/result and lock unit tests with
# -Werror (plus ASan/UBSan where the toolchain supports them). These prove
# the portable logic only; they are not hardware validation.
set -euo pipefail

TESTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CXX="${CXX:-g++}"
FLAGS=(-std=c++17 -O1 -g -Wall -Wextra -Werror -Wno-unused-function)
case "$(uname -s)" in
  Linux*|Darwin*) FLAGS+=(-fsanitize=address,undefined -fno-omit-frame-pointer) ;;
  # MSYS2 / Git Bash: link statically so a different libstdc++ DLL earlier on
  # PATH (for example Git's mingw64) cannot crash the test binaries.
  MINGW*|MSYS*|CYGWIN*) FLAGS+=(-static) ;;
esac

status=0
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
for t in test_scanner test_device_auth test_lock; do
  "$CXX" "${FLAGS[@]}" "$TESTS/$t.cpp" -o "$OUT/$t"
  if ! "$OUT/$t" "$TESTS"; then status=1; fi
done
exit $status
