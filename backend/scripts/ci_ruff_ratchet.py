"""Ruff ratchet for CI (Stage 1, S-H13).

The repository still carries pre-existing ruff findings that were not
mass-fixed (no mass reformatting). Instead of a non-blocking lint, CI blocks
any INCREASE: for every rule, the current count must not exceed the count in
``ruff-baseline.json``. When counts drop, lower the baseline in the same PR
(``--update``) so the gain is locked in.

    python scripts/ci_ruff_ratchet.py            # check (CI)
    python scripts/ci_ruff_ratchet.py --update   # rewrite the baseline
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
BASELINE = BACKEND / "ruff-baseline.json"
TARGETS = ["app", "tests"]


def current_counts() -> dict[str, int]:
    out = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *TARGETS, "--output-format", "json", "--exit-zero"],
        cwd=BACKEND, capture_output=True, text=True, check=True,
    ).stdout
    return dict(sorted(collections.Counter(item["code"] for item in json.loads(out)).items()))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="rewrite the baseline from the current counts")
    args = parser.parse_args()
    counts = current_counts()
    if args.update:
        BASELINE.write_text(json.dumps(counts, indent=2) + "\n", encoding="utf-8")
        print(f"baseline updated: {sum(counts.values())} findings")
        return 0

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    worse = {code: (baseline.get(code, 0), n) for code, n in counts.items() if n > baseline.get(code, 0)}
    better = {code: (n, counts.get(code, 0)) for code, n in baseline.items() if counts.get(code, 0) < n}
    print(f"ruff findings: {sum(counts.values())} (baseline {sum(baseline.values())})")
    for code, (was, now) in sorted(better.items()):
        print(f"  improved {code}: {was} -> {now}  (run with --update to lock this in)")
    for code, (was, now) in sorted(worse.items()):
        print(f"  NEW FINDINGS {code}: {was} -> {now}")
    if worse:
        print("Fix the new findings (see `ruff check app tests`). The baseline only ever goes down.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
