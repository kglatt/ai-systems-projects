#!/usr/bin/env python3
"""CI checks for the demo page. Standard library only.

The page is only worth showing if every number on it still comes from the proof of concept. This script:

1. Re-runs the proof of concept and requires data.json to match it exactly.
2. Rebuilds the page and requires index.html to match.
3. Requires the page to use the data it is given: changing a gate result must change the output.
4. Requires the page to stay self-contained: no fetches, forms, or scripts from other hosts.
5. Requires the data to stay synthetic: the persona is Jane Example with example.test addresses.

Run it locally with:  python3 ci_check.py
"""
import copy
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402
import gen_data  # noqa: E402

checks = []


def check(name, ok, detail=""):
    checks.append(ok)
    print(("ok    " if ok else "FAIL  ") + name + (f"  ({detail})" if detail and not ok else ""))


def main():
    committed = json.loads((HERE / "data.json").read_text())
    fresh = json.loads(json.dumps(gen_data.generate()))  # round-trip so tuples compare like JSON
    check("data.json matches a fresh run of the proof of concept", committed == fresh,
          "run gen_data.py and commit the result")

    page = (HERE / "page.html").read_text()
    check("index.html matches page.html built with data.json", (HERE / "index.html").read_text() == build.build(page, committed),
          "run build.py and commit the result")

    changed = copy.deepcopy(committed)
    changed["gates"][0]["result"] = "99 = tampered"
    check("a changed gate result changes the built page", build.build(page, changed) != build.build(page, committed))
    check("the page prints gate results from the data, not from typed text",
          "99 = tampered" in build.build(page, changed) and "g.result" in page)

    html = (HERE / "index.html").read_text()
    check("no fetch, XMLHttpRequest, form or iframe in the page",
          not re.search(r"\bfetch\s*\(|XMLHttpRequest|<form\b|<iframe\b|sendBeacon|WebSocket", html))
    hosts = set(re.findall(r"""(?:src|href)=["']https?://([^/"']+)""", html))
    allowed = {"fonts.googleapis.com", "fonts.gstatic.com", "github.com", "www.linkedin.com"}
    check("the only outside hosts are fonts and two profile links", hosts <= allowed, str(sorted(hosts - allowed)))
    check("no script is loaded from another host", not re.search(r"<script[^>]+src=", html))

    p = committed["persona"]
    check("the persona is synthetic (Jane Example, example.test address)",
          (p["first"], p["last"]) == ("Jane", "Example") and p["optout_email"].endswith("@example.test"))
    check("the never-send fields are in the data, so the page can redact them",
          {"home_address", "phone", "ssn", "date_of_birth"} <= set(p["never_send"]))

    bad = checks.count(False)
    print(f"\nRESULT: {'PASS' if not bad else 'FAIL'}  {len(checks) - bad}/{len(checks)} checks")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
