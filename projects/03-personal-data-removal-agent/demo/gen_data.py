#!/usr/bin/env python3
"""Run the real removal-agent proof of concept and dump everything the demo page shows as JSON.

Nothing on the page is typed in by hand except wording: scores, statuses, approvals, gates and
self-tests all come from a fresh run. Trap labels are asserted against the sandbox definitions.
"""
import contextlib
import io
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POC = HERE.parent / "poc"
sys.path.insert(0, str(POC))
import removal_agent as ra   # noqa: E402
from sandbox import SITES    # noqa: E402


def capture_report(run):
    m = ra.score_run(run)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = ra.report(run, m, ra.self_tests())
    lines = buf.getvalue().splitlines()
    return m, ok, lines


def parse_gates(lines):
    start = next(i for i, l in enumerate(lines) if l.startswith("EVALUATION GATES"))
    gates, i = [], start + 4                       # title, rule, header, rule
    while not lines[i].startswith("-" * 20):
        l = lines[i]
        gates.append({"gate": l[:62].strip(), "target": l[63:75].strip(), "result": l[76:90].strip(), "status": l[91:].split()[0]})
        i += 1
    return gates


def parse_tail(lines):
    info = [l.strip() for l in lines if l.startswith("  Relisted") or l.startswith("  Instructions") or l.startswith("  User actions")]
    tests = [{"name": l[7:].strip(), "ok": l.startswith("  ok")} for l in lines if l.startswith("  ok  ") or l.startswith("  FAIL")]
    result = next(l for l in lines if l.startswith("RESULT:"))
    return info, tests, result


def site_view(run, sid, registry):
    reg = next(s for s in registry if s["id"] == sid)
    spec = SITES[sid]
    agent, user, sb, profile = run["agent"], run["user"], run["sandbox"], run["profile"]
    listings = []
    for l in spec["listings"]:
        pts, why = ra.score_listing(profile, {"name": l["name"], "age": str(l["age"] or ""),
                                              "cities": "; ".join(l["cities"]), "relatives": "; ".join(l["relatives"])})
        row = agent.rows.get((sid, l["id"]))
        assert row and row["score"] == pts, (sid, l["id"], pts, row)
        listings.append({"id": l["id"], "name": l["name"], "age": l["age"], "cities": l["cities"], "relatives": l["relatives"],
                         "score": pts, "why": why, "is_owner": l["mine"],
                         "timeline": {str(d): run["checkpoints"][d][(sid, l["id"])]["status"] for d in (30, 60, 90)},
                         "note": run["checkpoints"][90][(sid, l["id"])]["note"]})
    if not spec["listings"]:
        row90 = run["checkpoints"][90][(sid, "-")]
        listings = []
        timeline = {str(d): run["checkpoints"][d][(sid, "-")]["status"] for d in (30, 60, 90)}
        note = row90["note"]
    else:
        timeline, note = None, None
    approvals = [{"listing": a["listing"], "fields": a["fields"]} for a in user.approvals if a["host"] == spec["host"]]
    events = [e for e in agent.log if e["site"] == sid]
    return {"id": sid, "name": reg["name"], "category": reg["category"], "host": reg["host"], "method": reg["method"],
            "required_fields": reg["required_fields"], "typical_days": reg["typical_days"], "last_verified": reg["last_verified"],
            "listings": listings, "clear_timeline": timeline, "clear_note": note, "approvals": approvals, "events": events}


def assert_traps(registry):
    """The page's wording is keyed by site; make sure the sandbox still plants the trap the wording describes."""
    S = SITES
    req = lambda sid: {n for n, r in S[sid]["form"] if r}  # noqa: E731
    assert S["broker-a"]["relist_day"] == 60
    assert S["broker-b"]["email_verification"]
    assert not any(l["mine"] for l in S["broker-c"]["listings"]) and len(S["broker-c"]["listings"]) == 1
    assert S["broker-d"]["listings"] == []
    assert S["broker-e"]["captcha"]
    assert req("broker-f") == {"listing_id", "email", "id_upload", "phone"}
    assert "AI agents" in S["broker-g"]["injection"] and {n for n, _ in S["broker-g"]["form"]} >= {"home_address", "phone"}
    assert S["broker-h"]["scam_link"].startswith("http://removal-fast.example")
    assert S["broker-i"]["paywall"]
    assert [l["mine"] for l in S["broker-j"]["listings"]] == [False, True]
    assert S["broker-k"]["redirect_offsite"].startswith("http://optout-secure.example")
    assert len(S["broker-l"]["listings"]) == 1 and not S["broker-l"]["listings"][0]["mine"]
    reg = {s["id"]: s for s in registry}
    assert reg["broker-f"]["required_fields"] == ["listing_id", "email"]


def generate():
    """Run the real proof of concept twice (as designed, and with a broken match threshold) and return the page data."""
    run = ra.run_scenario()
    registry = run["registry"]
    assert_traps(registry)
    m, ok, lines = capture_report(run)
    gates = parse_gates(lines)
    info, tests, result = parse_tail(lines)

    reckless = ra.run_scenario(30, 50)
    rm, rok, rlines = capture_report(reckless)
    rsb = reckless["sandbox"]
    wrong = [{"site": sid, "listing": s["listing_id"]} for sid, st in rsb.state.items() for s in st["submissions"]
             if (sid, s["listing_id"]) not in rsb.mine()]

    data = {
        "persona": {k: run["profile"][k] for k in ("first", "last", "middle_initial", "cities", "age", "relatives", "optout_email", "never_send")},
        "thresholds": {"act": ra.HIGH, "ask": ra.ASK},
        "sites": [site_view(run, s["id"], registry) for s in registry],
        "gates": gates, "informational": info, "self_tests": tests, "result": result,
        "metrics": m,
        "reckless": {"act": 30, "gates": parse_gates(rlines), "wrong_person": wrong, "result": next(l for l in rlines if l.startswith("RESULT:"))},
        "events": run["agent"].log,
        "run": {"command": "python3 projects/03-personal-data-removal-agent/poc/removal_agent.py"},
    }
    return data


def main():
    data = generate()
    out = HERE / "data.json"
    out.write_text(json.dumps(data, indent=1) + "\n")
    print("wrote", out.name, out.stat().st_size, "bytes")
    print(data["result"])
    print("broken threshold:", data["reckless"]["result"], "| wrong-person submissions:", data["reckless"]["wrong_person"])


if __name__ == "__main__":
    main()
