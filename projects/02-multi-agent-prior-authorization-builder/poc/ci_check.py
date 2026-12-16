#!/usr/bin/env python3
"""CI checks for the prior authorization proof of concept. Standard library only.

A passing run only means something if the gates fail when a safeguard is removed. This script:

1. Runs the pipeline unchanged and requires exit code 0.
2. Confirms SAMPLE_OUTPUT.md matches a fresh run.
3. Switches off one guardrail at a time (patient matching, minimum necessary, cited summaries),
   corrupts the checklist, and ages the requirements table, and requires every one to fail.

Run it locally with:  python3 ci_check.py
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import packet_builder as pb  # noqa: E402


def run(argv=None) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = pb.main(argv)
    return code, buf.getvalue()


def sample_block() -> str:
    md = (HERE / "SAMPLE_OUTPUT.md").read_text()
    start = md.index("Prior Authorization Packet Builder: proof of concept")
    end = md.index("\n", md.index("RESULT:", start))
    return md[start:end].rstrip()


@contextlib.contextmanager
def patched(name: str, replacement):
    original = getattr(pb, name)
    setattr(pb, name, replacement)
    try:
        yield
    finally:
        setattr(pb, name, original)


def main() -> int:
    checks: list[tuple[str, bool]] = []
    code, text = run()
    checks.append(("pipeline passes unchanged", code == 0))
    checks.append(("SAMPLE_OUTPUT.md matches a fresh run", sample_block() == text.rstrip()))

    original_classify = pb.classify

    def no_identity_check(agent, d, request, plan):
        d = dict(d, mrn=request["patient"]["mrn"], dob=request["patient"]["dob"])
        return original_classify(agent, d, request, plan)

    def no_minimum_necessary(agent, d, request, plan):
        return original_classify(agent, dict(d, body_part=None), request, plan)

    with patched("classify", no_identity_check):
        checks.append(("fails without strict patient matching", run()[0] == 1))
    with patched("classify", no_minimum_necessary):
        checks.append(("fails without the minimum-necessary filter", run()[0] == 1))

    original_summary = pb.draft_summary

    def invented_statement(plan, items, docs):
        out = original_summary(plan, items, docs)
        if out:
            out.append({"item": "symptom_duration", "text": "Symptoms lasted 2 years.", "cites": out[0]["cites"], "evidence": "2 years"})
        return out

    with patched("draft_summary", invented_statement):
        checks.append(("fails when a summary statement is invented", run()[0] == 1))

    bad = json.loads((HERE / "requests.json").read_text())
    for r in bad["requests"][:2]:                     # two wrong checklist answers
        r["label"]["verdict"] = "complete" if r["label"]["verdict"] != "complete" else "needs_attention"
    tmp = HERE / ".ci_bad_requests.json"
    tmp.write_text(json.dumps(bad))
    try:
        checks.append(("fails when the checklist disagrees", run(["--requests", str(tmp)])[0] == 1))
    finally:
        tmp.unlink()

    checks.append(("fails on an out-of-date requirements table", run(["--as-of", "2027-06-01"])[0] == 1))

    width = max(len(n) for n, _ in checks)
    for name, ok in checks:
        print(f"{name:<{width}}  {'ok' if ok else 'FAIL'}")
    failed = [n for n, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
