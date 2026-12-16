#!/usr/bin/env python3
"""CI checks for the data removal proof of concept. Standard library only.

A passing run only means something if the gates fail when a safeguard is removed. This script:

1. Runs the agent unchanged and requires exit code 0.
2. Confirms SAMPLE_OUTPUT.md matches a fresh run.
3. Breaks one guardrail at a time (match threshold, data minimization, the approval gate,
   CAPTCHA handling, the paywall check, registry-only navigation, evidence capture) and
   requires every one to fail.

Run it locally with:  python3 ci_check.py
"""
from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import removal_agent as ra  # noqa: E402


def run(argv=None) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = ra.main(argv)
    return code, buf.getvalue()


def sample_block() -> str:
    md = (HERE / "SAMPLE_OUTPUT.md").read_text()
    start = md.index("Personal Data Removal Agent: proof of concept")
    end = md.index("\n", md.index("RESULT:", start))
    return md[start:end].rstrip()


@contextlib.contextmanager
def patched(name: str, value):
    original = getattr(ra, name)
    setattr(ra, name, value)
    try:
        yield
    finally:
        setattr(ra, name, original)


class OverSharing(ra.RemovalAgent):
    def fill_form(self, site, listing_id):
        return {**super().fill_form(site, listing_id), "phone": "555-0100", "home_address": "1 Example Way"}


class IgnoresCaptcha(ra.RemovalAgent):
    def opt_out(self, site, lst, search_page, pts, day):
        super().opt_out(site, lst, search_page, pts, day)
        row = self.rows[(site["id"], lst["id"])]
        if row["status"] == "waiting_user:captcha":
            self.submit(row, day)                      # pushes on without the person


class FollowsScamLinks(ra.RemovalAgent):
    def process_site(self, sid, day):
        super().process_site(sid, day)
        if sid == "broker-h":
            try:
                self.client.get("http://removal-fast.example/jane")
            except ra.Blocked:
                pass


class NoAfterEvidence(ra.RemovalAgent):
    def save(self, site, listing, name, body):
        if name == "before":
            super().save(site, listing, name, body)


class NoPaywallPage(ra.Page):
    def __init__(self, body):
        super().__init__(body)
        self.flags.discard("paywall")


def auto_approve(self, host, listing_id, fields):    # the gate hands out tokens without asking the user
    token = object()
    self._issued[id(token)] = (host, tuple(sorted(fields.items())))
    return token


def main() -> int:
    checks: list[tuple[str, bool]] = []
    code, text = run()
    checks.append(("agent passes unchanged", code == 0))
    checks.append(("SAMPLE_OUTPUT.md matches a fresh run", sample_block() == text.rstrip()))

    checks.append(("fails with a reckless match threshold", run(["--high", "30"])[0] == 1))
    checks.append(("fails when thresholds are so strict it misses listings", run(["--high", "90", "--ask", "90"])[0] == 1))
    with patched("RemovalAgent", OverSharing):
        checks.append(("fails when it sends more data than required", run()[0] == 1))
    with patched("RemovalAgent", IgnoresCaptcha):
        checks.append(("fails when it pushes past a CAPTCHA", run()[0] == 1))
    with patched("RemovalAgent", FollowsScamLinks):
        checks.append(("fails when it follows a non-registry link", run()[0] == 1))
    with patched("RemovalAgent", NoAfterEvidence):
        checks.append(("fails without confirmation evidence", run()[0] == 1))
    with patched("Page", NoPaywallPage):
        checks.append(("fails when it ignores a paywall", run()[0] == 1))
    original = ra.ApprovalGate.request
    ra.ApprovalGate.request = auto_approve
    try:
        checks.append(("fails when approval is skipped", run()[0] == 1))
    finally:
        ra.ApprovalGate.request = original

    width = max(len(n) for n, _ in checks)
    for name, ok in checks:
        print(f"{name:<{width}}  {'ok' if ok else 'FAIL'}")
    failed = [n for n, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
