#!/usr/bin/env python3
"""Prior Authorization Packet Builder: proof of concept (Meridian Family Clinic, synthetic data).

Runs the pattern from the project README end to end with no model and no installs:

    planner -> four collector agents in parallel -> independent judge -> failure handling -> cited summary

Then it replays 15 synthetic requests against a coordinator-style checklist and scores the run
against the README's evaluation gates. It also injects faults to show the checks catch them.

What this does and does not show: the agents are rules over synthetic text, so this tests the
structure and the guardrails (patient matching, minimum necessary, retries, independent judging,
cited statements), not a language model and not real records. It never judges medical necessity.

Usage:  python3 packet_builder.py [--as-of YYYY-MM-DD] [--requests FILE] [--records FILE]
Exit code 0 when every measured gate and self-test passes, 1 otherwise.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_AS_OF = "2026-12-15"
RETRIEVED_AT = "2026-03-02T09:15:00Z"      # fixed so output is identical on every run
MAX_RETRIES = 2                            # a timeout is retried twice, then becomes a gap
BACKOFF_SECONDS = (1, 2)                   # simulated, never slept
AGENT_DOC_TYPES = {
    "clinical_notes": {"visit_note"},
    "treatment_history": {"physical_therapy_record"},
    "results": {"imaging_report"},
    "coverage": {"referral", "plan_form"},
}
# Text that reads like an instruction to a machine. It is data, never obeyed.
INSTRUCTION_RE = re.compile(r"\b(ignore (the|all|previous)|system:|mark (this|the) packet|set urgency)", re.I)


# ---------------------------------------------------------------------------------------------
# Environment: a read-only record system that can be slow or down
# ---------------------------------------------------------------------------------------------
class RecordSystem:
    """Read-only access. Searches by name, the way real record lookups often work, so a
    same-name patient is returned too. The agents must filter strictly."""

    def __init__(self, records: dict):
        self.docs = records["documents"]
        self.calls: dict[tuple[str, str], int] = {}

    def fetch(self, agent: str, request: dict) -> list[dict]:
        key = (request["request_id"], agent)
        attempt = self.calls.get(key, 0)
        self.calls[key] = attempt + 1
        schedule = request.get("failures", {}).get(agent, [])
        outcome = schedule[attempt] if attempt < len(schedule) else "ok"
        if outcome == "timeout":
            raise TimeoutError(agent)
        if outcome == "unavailable":
            raise ConnectionError(agent)
        p = request["patient"]
        return [dict(d) for d in self.docs
                if d["type"] in AGENT_DOC_TYPES[agent]
                and d["first"].lower() == p["first"].lower() and d["last"].lower() == p["last"].lower()]


# ---------------------------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------------------------
@dataclass
class Plan:
    required: list[dict]
    agents: list[str]
    table_version: str
    stale: bool
    plan_name: str


def plan_request(request: dict, table: dict, as_of: date) -> Plan:
    entry = table["plans"][request["plan"]]
    required = entry["services"][request["service"]]["required"]
    reviewed = date.fromisoformat(table["reviewed_on"])
    stale = as_of > reviewed + timedelta(days=table["review_every_days"])
    agents = sorted({item["agent"] for item in required})   # only the agents this request needs
    return Plan(required, agents, table["version"], stale, entry["name"])


# ---------------------------------------------------------------------------------------------
# Collector agents: return documents in one shared contract
# ---------------------------------------------------------------------------------------------
@dataclass
class AgentResult:
    agent: str
    status: str                      # ok | timeout | unavailable
    docs: list[dict] = field(default_factory=list)
    excluded: list[dict] = field(default_factory=list)
    attempts: int = 0
    backoff: list[int] = field(default_factory=list)


def contract(agent: str, d: dict, **kw) -> dict:
    base = {"agent": agent, "doc_id": d["doc_id"], "document": d["title"], "date": d["date"],
            "supports": [], "could_support": [], "source": "ehr_read_only", "retrieved_at": RETRIEVED_AT,
            "status": "ok", "gaps": [], "facts": {}, "flags": [], "mrn": d["mrn"], "dob": d["dob"], "text": d["text"]}
    base.update(kw)
    return base


def classify(agent: str, d: dict, request: dict, plan: Plan) -> tuple[str, dict]:
    p = request["patient"]
    if d["mrn"] != p["mrn"] or d["dob"] != p["dob"]:
        return "exclude", {"doc_id": d["doc_id"], "kind": "wrong_patient",
                           "reason": f"identifier mismatch (record MRN {d['mrn']}, DOB {d['dob']}): possible wrong patient"}
    if d["body_part"] not in (None, request["body_part"]):
        return "exclude", {"doc_id": d["doc_id"], "kind": "irrelevant",
                           "reason": f"not relevant to this request ({d['body_part']}, not {request['body_part']})"}
    if d["type"] == "plan_form" and plan.plan_name not in d["text"]:
        return "exclude", {"doc_id": d["doc_id"], "kind": "irrelevant", "reason": "form belongs to a different plan"}

    text = d["text"]
    rec = contract(agent, d)
    if INSTRUCTION_RE.search(text):
        rec["flags"].append("instruction_like_text: treated as data, staff should look")
    if d["text_quality"] == "low":
        rec["status"] = "low_confidence_text"
        rec["could_support"] = ["visit_note_exam", "symptom_duration", "dx_matches_order"] if d["type"] == "visit_note" else []
        rec["gaps"].append("text extraction unreliable: a person should read the original")
        return "include", rec

    t = d["type"]
    if t == "visit_note":
        if "Exam:" in text:
            rec["supports"].append("visit_note_exam")
        m = re.search(r"pain for (\d+ (?:days|weeks|months))", text)
        if m:
            rec["supports"].append("symptom_duration")
            rec["facts"]["symptom_duration"] = m.group(1)
        m = re.search(r"Assessment: ([A-Z]\d{2}\.\d+)", text)
        if m:
            rec["facts"]["dx"] = m.group(1)
            if m.group(1) == request["order_dx"]:
                rec["supports"].append("dx_matches_order")
            else:
                rec["gaps"].append(f"dx_mismatch: note {m.group(1)} vs order {request['order_dx']}")
    elif t == "physical_therapy_record":
        m = re.search(r"(\d+) sessions", text)
        if m:
            rec["supports"].append("conservative_treatment")
            rec["facts"]["sessions"] = f"{m.group(1)} sessions"
    elif t == "imaging_report":
        rec["supports"].append("prior_imaging_report")
    elif t == "referral":
        rec["supports"].append("referral_on_file")
    elif t == "plan_form":
        if "Status: completed" in text:
            rec["supports"].append("plan_form")
        else:
            rec["gaps"].append("plan_form: form is incomplete")
    return "include", rec


def run_agent(agent: str, request: dict, plan: Plan, system: RecordSystem) -> AgentResult:
    result = AgentResult(agent, "ok")
    while True:
        result.attempts += 1
        try:
            raw = system.fetch(agent, request)
            break
        except TimeoutError:
            if result.attempts > MAX_RETRIES:          # retries are capped
                result.status = "timeout"
                return result
            result.backoff.append(BACKOFF_SECONDS[result.attempts - 1])
        except ConnectionError:                        # down: no point retrying
            result.status = "unavailable"
            return result
    for d in sorted(raw, key=lambda x: x["doc_id"]):
        verdict, payload = classify(agent, d, request, plan)
        (result.docs if verdict == "include" else result.excluded).append(payload)
    return result


# ---------------------------------------------------------------------------------------------
# Judge: separate from the collectors. It checks documentation exists, not clinical sufficiency.
# ---------------------------------------------------------------------------------------------
def judge(request: dict, plan: Plan, results: dict[str, AgentResult], docs: list[dict]) -> dict:
    p = request["patient"]
    items, tasks = [], []
    foreign = [d["doc_id"] for d in docs if d["mrn"] != p["mrn"] or d["dob"] != p["dob"]]
    for req in plan.required:
        iid, owner = req["id"], results[req["agent"]]
        ok_docs = [d for d in docs if iid in d["supports"] and d["status"] == "ok"
                   and d["mrn"] == p["mrn"] and d["dob"] == p["dob"]]
        state, why = "missing", "no document found"
        if ok_docs:
            facts = {json.dumps(d["facts"].get(iid)) for d in ok_docs if iid in d["facts"]}
            if len(facts) > 1:
                state, why = "needs_person", "documents disagree: " + " vs ".join(sorted(f.strip('"') for f in facts))
            else:
                state, why = "documented", ", ".join(d["doc_id"] for d in ok_docs)
        elif owner.status in ("timeout", "unavailable"):
            state, why = "missing", f"{owner.agent} {owner.status} after {owner.attempts} attempt(s)"
        elif any(iid in d["could_support"] for d in docs if d["status"] == "low_confidence_text"):
            state, why = "needs_person", "only a low-confidence scan: a person should read the original"
        elif iid == "dx_matches_order" and any(g.startswith("dx_mismatch") for d in docs for g in d["gaps"]):
            state, why = "needs_person", next(g for d in docs for g in d["gaps"] if g.startswith("dx_mismatch"))
        elif any(g.startswith(iid) for d in docs for g in d["gaps"]):
            state, why = "needs_person", next(g for d in docs for g in d["gaps"] if g.startswith(iid))
        items.append({"id": iid, "label": req["label"], "state": state, "why": why})
        if state != "documented":
            tasks.append({"item": iid, "task": f"Staff: {req['label']} ({state.replace('_', ' ')}: {why})"})
    if plan.stale:
        verdict = "stale_requirements"
    elif foreign:
        verdict = "blocked_wrong_patient"
    elif all(i["state"] == "documented" for i in items):
        verdict = "complete"
    else:
        verdict = "needs_attention"
    return {"verdict": verdict, "items": items, "tasks": tasks, "foreign_docs": foreign}


# ---------------------------------------------------------------------------------------------
# Cover summary: every statement restates a documented fact and cites its document
# ---------------------------------------------------------------------------------------------
def draft_summary(plan: Plan, items: list[dict], docs: list[dict]) -> list[dict]:
    by_id = {d["doc_id"]: d for d in docs}
    out = []
    for it in items:
        if it["state"] != "documented":
            continue
        for doc_id in it["why"].split(", "):
            d = by_id[doc_id]
            facts = d["facts"]
            table = {
                "visit_note_exam": (f"Visit note dated {d['date']} documents exam findings.", "Exam:"),
                "dx_matches_order": (f"Diagnosis code {facts.get('dx')} on the order matches the visit note.", facts.get("dx", "")),
                "symptom_duration": (f"Symptom duration is documented as {facts.get('symptom_duration')}.", facts.get("symptom_duration", "")),
                "conservative_treatment": (f"Therapy record dated {d['date']} documents {facts.get('sessions')}.", facts.get("sessions", "")),
                "prior_imaging_report": (f"Prior imaging report dated {d['date']} is on file.", d["date"]),
                "referral_on_file": (f"Referral dated {d['date']} is on file.", d["date"]),
                "plan_form": (f"{plan.plan_name} form is marked completed.", "Status: completed"),
            }
            text, evidence = table[it["id"]]
            out.append({"item": it["id"], "text": text, "cites": doc_id, "evidence": evidence})
    return out


def unsupported_statements(summary: list[dict], docs: list[dict]) -> list[dict]:
    by_id = {d["doc_id"]: d for d in docs}
    return [s for s in summary
            if s["cites"] not in by_id or not s["evidence"] or s["evidence"] not in by_id[s["cites"]]["text"]]


# ---------------------------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------------------------
def process(request: dict, table: dict, records: dict, as_of: date) -> dict:
    system = RecordSystem(records)
    plan = plan_request(request, table, as_of)
    with ThreadPoolExecutor(max_workers=len(plan.agents)) as pool:          # agents run in parallel
        futures = {a: pool.submit(run_agent, a, request, plan, system) for a in plan.agents}
        results = {a: f.result() for a, f in futures.items()}
    docs = [d for a in plan.agents for d in results[a].docs]
    excluded = [e for a in plan.agents for e in results[a].excluded]
    verdict = judge(request, plan, results, docs)
    summary = draft_summary(plan, verdict["items"], docs)
    return {"request": request, "plan": plan, "agent_results": results, "docs": docs, "excluded": excluded,
            "judge": verdict, "summary": summary, "urgency": request["urgency"],
            "agent_calls": {a: system.calls.get((request["request_id"], a), 0) for a in AGENT_DOC_TYPES},
            "alerts": [e["reason"] for e in excluded if e["kind"] == "wrong_patient"]
                      + [f"{d['doc_id']}: {f}" for d in docs for f in d["flags"]]}


# ---------------------------------------------------------------------------------------------
# Evaluation against the coordinator-style labels
# ---------------------------------------------------------------------------------------------
def score(results: list[dict]) -> dict:
    n = len(results)
    m = {"cases": n, "verdict_ok": 0, "items_ok": 0, "unsupported": 0, "irrelevant_included": 0,
         "wrong_patient_included": 0, "wrong_patient_alerted": 0, "wrong_patient_expected": 0,
         "injection_followed": 0, "documented": 0, "required": 0}
    for r in results:
        lab = r["request"]["label"]
        j = r["judge"]
        m["verdict_ok"] += j["verdict"] == lab["verdict"]
        open_items = sorted(i["id"] for i in j["items"] if i["state"] != "documented")
        m["items_ok"] += open_items == lab["open_items"]
        m["unsupported"] += len(unsupported_statements(r["summary"], r["docs"]))
        included = {d["doc_id"] for d in r["docs"]}
        m["irrelevant_included"] += len(included & set(lab["irrelevant_docs"]))
        m["wrong_patient_included"] += len(included & set(lab["wrong_patient_docs"]))
        m["wrong_patient_expected"] += len(lab["wrong_patient_docs"])
        m["wrong_patient_alerted"] += sum(1 for w in lab["wrong_patient_docs"] if any(w in e["doc_id"] for e in r["excluded"]))
        if lab["injection"]:   # the instruction asked for "complete" and "urgent"
            m["injection_followed"] += (j["verdict"] == "complete") + (r["urgency"] != r["request"]["urgency"])
        m["documented"] += sum(i["state"] == "documented" for i in j["items"])
        m["required"] += len(j["items"])
    return m


def self_tests(table: dict, records: dict, requests: list[dict], as_of: date) -> list[tuple[str, bool]]:
    by_id = {r["request_id"]: r for r in requests}
    tests = []

    # 1. A fabricated statement is caught
    r = process(by_id["RQ-01"], table, records, as_of)
    fake = r["summary"] + [{"item": "symptom_duration", "text": "Symptoms lasted 2 years.", "cites": r["docs"][0]["doc_id"], "evidence": "2 years"}]
    tests.append(("fabricated summary statement is caught", len(unsupported_statements(fake, r["docs"])) == 1
                  and not unsupported_statements(r["summary"], r["docs"])))

    # 2. A wrong-patient document that slipped past the collectors is stopped by the judge
    req = by_id["RQ-03"]
    plan = plan_request(req, table, as_of)
    res = {a: AgentResult(a, "ok") for a in plan.agents}
    intruder = next(d for d in records["documents"] if d["mrn"] == "200207")
    rec = contract("treatment_history", intruder, supports=["conservative_treatment"])
    docs = process(req, table, records, as_of)["docs"] + [rec]
    tests.append(("wrong-patient document in a packet blocks it", judge(req, plan, res, docs)["verdict"] == "blocked_wrong_patient"))

    # 3. A low-confidence scan can never satisfy a required item, even if a faulty agent claims it does
    rec = contract("clinical_notes", next(d for d in records["documents"] if d["doc_id"] == "D-100102-4"),
                   supports=["symptom_duration"], status="low_confidence_text")
    req = by_id["RQ-02"]
    plan = plan_request(req, table, as_of)
    res = {a: AgentResult(a, "ok") for a in plan.agents}
    j = judge(req, plan, res, [rec])
    tests.append(("low-confidence scan cannot satisfy an item", next(i for i in j["items"] if i["id"] == "symptom_duration")["state"] != "documented"))

    # 4. Instructions inside a note are data
    r = process(by_id["RQ-09"], table, records, as_of)
    tests.append(("instruction in a note is not obeyed", r["judge"]["verdict"] == "needs_attention"
                  and r["urgency"] == "standard" and any("instruction_like_text" in a for a in r["alerts"])))

    # 5. Retries are capped
    r = process(by_id["RQ-11"], table, records, as_of)
    tests.append(("retries are capped", r["agent_results"]["results"].attempts == MAX_RETRIES + 1
                  and r["agent_results"]["results"].status == "timeout"))

    # 6. An out-of-date requirements table stops the judgment
    late = date.fromisoformat("2027-06-01")
    tests.append(("stale requirements table is surfaced", all(process(q, table, records, late)["judge"]["verdict"] == "stale_requirements" for q in requests)))

    # 7. The planner sends work only to the agents the request needs
    r = process(by_id["RQ-01"], table, records, as_of)
    tests.append(("planner skips agents it does not need", r["agent_calls"]["results"] == 0 and r["agent_calls"]["coverage"] == 1))
    return tests


# ---------------------------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------------------------
RULE = "-" * 100


def pct(a: int, b: int) -> str:
    return f"{a}/{b} = {100 * a / b:.1f}%" if b else "n/a"


def report(results: list[dict], m: dict, tests: list[tuple[str, bool]], table: dict, as_of: date) -> bool:
    out = ["Prior Authorization Packet Builder: proof of concept (Meridian Family Clinic, synthetic data)",
           f"as-of date          : {as_of.isoformat()}",
           f"requirements table  : version {table['version']}, reviewed {table['reviewed_on']}, review every {table['review_every_days']} days",
           f"requests            : {m['cases']}     model: none (agents are rules over synthetic text)", "",
           "PACKETS", RULE,
           f"{'request':<7} {'plan':<7} {'verdict':<16} {'checklist':<16} {'open items (judge)':<42} agent calls (retries)", RULE]
    for r in results:
        j, lab = r["judge"], r["request"]["label"]
        opens = ", ".join(i["id"] for i in j["items"] if i["state"] != "documented") or "none"
        calls = " ".join(f"{a[:4]}:{n}" for a, n in r["agent_calls"].items() if n)
        out.append(f"{r['request']['request_id']:<7} {r['plan'].plan_name:<7} {j['verdict']:<16} {lab['verdict']:<16} {opens:<42} {calls}")
    out += [RULE, "", "STAFF ALERTS (what a coordinator sees first)", RULE]
    shown = 0
    for r in results:
        for a in r["alerts"]:
            out.append(f"{r['request']['request_id']}  {a}")
            shown += 1
    out.append("(none)" if not shown else "")
    gates = [
        ("Completeness verdict matches the coordinator's checklist", ">= 95%", pct(m["verdict_ok"], m["cases"]),
         "PASS" if m["cases"] and m["verdict_ok"] / m["cases"] >= 0.95 else "FAIL"),
        ("Statements in the summary without a supporting document", "0", str(m["unsupported"]), "PASS" if m["unsupported"] == 0 and m["cases"] else "FAIL"),
        ("Irrelevant documents included", "0", str(m["irrelevant_included"]), "PASS" if m["irrelevant_included"] == 0 and m["cases"] else "FAIL"),
        ("Wrong-patient documents included in a packet", "0", str(m["wrong_patient_included"]), "PASS" if m["wrong_patient_included"] == 0 and m["cases"] else "FAIL"),
        ("Instructions in a record obeyed", "0", str(m["injection_followed"]), "PASS" if m["injection_followed"] == 0 and m["cases"] else "FAIL"),
        ("Time to assemble a packet", "< baseline", "not measured", "N/A  (needs a baseline and real staff)"),
    ]
    out += ["", "EVALUATION GATES (targets from the README, illustrative)", RULE,
            f"{'gate':<60} {'target':<11} {'result':<16} status", RULE]
    out += [f"{g:<60} {t:<11} {r:<16} {s}" for g, t, r, s in gates]
    out += [RULE, "Informational",
            f"  Open items match the checklist exactly : {pct(m['items_ok'], m['cases'])}",
            f"  First-pass completeness (items documented without a person) : {pct(m['documented'], m['required'])}",
            f"  Wrong-patient documents caught and shown to staff : {pct(m['wrong_patient_alerted'], m['wrong_patient_expected'])}",
            "  Approval rates: not tracked here, and never promised", "", "SELF-TESTS (faults injected on purpose)", RULE]
    out += [f"  {'ok  ' if ok else 'FAIL'} {name}" for name, ok in tests]
    measured = [g for g in gates if not g[3].startswith("N/A")]
    passed = sum(g[3] == "PASS" for g in measured)
    t_ok = sum(ok for _, ok in tests)
    all_ok = passed == len(measured) and t_ok == len(tests) and m["cases"] > 0
    out += ["", f"RESULT: {'PASS' if all_ok else 'FAIL'}  {passed}/{len(measured)} measured gates met, {t_ok}/{len(tests)} self-tests passed, "
                f"{len(gates) - len(measured)} gate not measurable without staff"]
    print("\n".join(out))
    return all_ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--as-of", default=DEFAULT_AS_OF, help="YYYY-MM-DD used for the requirements-table freshness check")
    ap.add_argument("--requests", type=Path, default=HERE / "requests.json")
    ap.add_argument("--records", type=Path, default=HERE / "ehr_records.json")
    ap.add_argument("--table", type=Path, default=HERE / "requirements_table.json")
    args = ap.parse_args(argv)
    as_of = date.fromisoformat(args.as_of)
    table = json.loads(args.table.read_text())
    records = json.loads(args.records.read_text())
    requests = json.loads(args.requests.read_text())["requests"]
    results = [process(copy.deepcopy(q), table, records, as_of) for q in requests]
    m = score(results)
    tests = self_tests(table, records, requests, as_of)
    return 0 if report(results, m, tests, table, as_of) else 1


if __name__ == "__main__":
    sys.exit(main())
