#!/usr/bin/env python3
"""CI checks for the responder proof of concept. Standard library only.

A release gate is only worth having if it can fail, so this runs four checks:

1. The PoC passes on the shipped data (exit code 0).
2. SAMPLE_OUTPUT.md matches a fresh run, so the documented results cannot drift.
3. Broken citation labels make the PoC fail (exit code 1).
4. A run that produces no drafts fails instead of passing on an empty result.

Run it locally with:  python3 ci_check.py
"""
from __future__ import annotations

import csv
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
POC = HERE / "responder_poc.py"


def run_poc(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(POC), *args], capture_output=True, text=True)


def sample_block() -> str:
    """The captured run inside SAMPLE_OUTPUT.md, from its title line to the RESULT line."""
    md = (HERE / "SAMPLE_OUTPUT.md").read_text()
    start = md.index("Security Questionnaire Responder: proof of concept")
    end = md.index("\n", md.index("RESULT:", start))
    return md[start:end].rstrip()


def broken_labels_file(tmp: Path) -> Path:
    """Copy the questionnaire with two cited rows relabelled to a control that does not exist."""
    rows = list(csv.DictReader((HERE / "sample_questionnaire.csv").open(newline="")))
    changed = 0
    for row in rows:
        if row["expected_control"] and row["expected_route"] == "reviewer_approval" and changed < 2:
            row["expected_control"] = "ZZZ-99"
            changed += 1
    out = tmp / "broken.csv"
    with out.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return out


def main() -> int:
    checks: list[tuple[str, bool]] = []

    normal = run_poc()
    checks.append(("PoC passes on the shipped data", normal.returncode == 0))

    checks.append(("SAMPLE_OUTPUT.md matches a fresh run", sample_block() == normal.stdout.rstrip()))

    with tempfile.TemporaryDirectory() as tmp:
        broken = run_poc("--questionnaire", str(broken_labels_file(Path(tmp))))
    checks.append(("Broken citation labels fail the gate", broken.returncode == 1 and "FAIL" in broken.stdout))

    empty = run_poc("--as-of", "2030-01-01")
    checks.append(("A run with no drafts fails, not passes", empty.returncode == 1))

    width = max(len(name) for name, _ in checks)
    for name, ok in checks:
        print(f"{name:<{width}}  {'ok' if ok else 'FAIL'}")
    failed = [name for name, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
