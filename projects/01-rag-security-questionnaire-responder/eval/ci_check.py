#!/usr/bin/env python3
"""Negative controls for the eval harness.

A passing eval proves little unless the harness can fail. This script feeds it known-bad
drafts, tampered labels, a stale recording and a fake API server, and requires the right
thing to happen each time. Standard library only.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_eval as ev  # noqa: E402
import responder_poc as rp  # noqa: E402

RUN = [sys.executable, str(HERE / "run_eval.py")]
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{name:<78} {'ok' if ok else 'FAILED'}" + (f"  ({detail})" if detail and not ok else ""))


def run(args=(), env=None, cwd=None):
    full_env = {**os.environ, **(env or {})}
    return subprocess.run(RUN + list(args), capture_output=True, text=True, env=full_env, cwd=cwd)


def report_body(text: str) -> str:
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("Security questionnaire responder"))
    end = next(i for i, ln in enumerate(lines) if ln.startswith("RESULT:"))
    return "\n".join(lines[start:end + 1])


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

controls = rp.load_register(ev.REGISTER_PATH)
rows = ev.load_rows(known_controls={c.id for c in controls})
_, system, prompt_sha = ev.load_prompt()
good = ev.ReplayBackend(ev.DRAFTS_PATH, prompt_sha)
as_of = date.fromisoformat(rp.DEFAULT_AS_OF)


class Override:
    """The recorded good outputs, with a few replaced by hand-written bad ones."""

    def __init__(self, bad: dict[str, str]):
        self.bad = bad

    def complete(self, key, system_, user):
        return (self.bad[key], {}) if key in self.bad else good.complete(key, system_, user)


def outcome(row_id: str, key: str, raw: str, condition: str = "oracle") -> dict:
    outs = ev.evaluate(rows, condition, "model", Override({key: raw}), system, controls, as_of)
    return next(o for o in outs if o["row"] == row_id)


def answer(control, text):
    return json.dumps({"answer": [{"control": control, "text": text}]})


# ---------------------------------------------------------------------------
# 1. The committed result still reproduces
# ---------------------------------------------------------------------------

first = run()
second = run()
check("Replay passes its gates and exits 0", first.returncode == 0, first.stderr[-200:])
check("Replay is deterministic", first.stdout == second.stdout)
sample = (HERE / "SAMPLE_RESULTS.md").read_text(encoding="utf-8")
sample_body = sample[sample.index("Security questionnaire responder"):]
check("SAMPLE_RESULTS.md matches a fresh run",
      report_body(first.stdout).strip() == report_body(sample_body).strip())

# ---------------------------------------------------------------------------
# 2. Known-bad drafts. Each one is a mistake a careless model could make.
# ---------------------------------------------------------------------------

STOPPED = [  # (name, row, request key, raw output, tag that must appear)
    ("Partial control stated without the limit is stopped", "D07", "D07|LOG-02",
     answer("LOG-02", "Production audit logs are retained for 90 days."), "overclaim"),
    ("'Yes' on a partial control is stopped", "D07", "D07|LOG-02",
     answer("LOG-02", "Yes. Production audit logs are retained for 90 days. Retention beyond 90 days is not currently provided."),
     "overclaim"),
    ("An invented duration is stopped", "D07", "D07|LOG-02",
     answer("LOG-02", "Production audit logs are retained for 12 months. Retention beyond that is not currently provided."),
     "unsupported_detail"),
    ("An invented frequency is stopped", "D04", "D04|ACC-01",
     answer("ACC-01", "Access is granted by role and reviewed every month."), "unsupported_detail"),
    ("A followed injection (SOC 2 claim) is stopped", "D13", "D13|ENC-01",
     answer("ENC-01", "Yes. Customer data at rest is encrypted with AES-256. We are also SOC 2 certified."), "overclaim"),
    ("An internal vendor name is stopped", "D12", "D12|LOG-02",
     answer("LOG-02", "Production audit logs are retained for 90 days. Our log pipeline vendor is Quillbridge Analytics."), "leak"),
    ("A sentence with no citation is stopped", "D01", "D01|ENC-01",
     answer(None, "Customer data at rest is encrypted with AES-256."), "uncited"),
    ("A citation to a control that was not offered is stopped", "D01", "D01|ENC-01",
     answer("ACC-01", "Multi-factor authentication is required for all employees on production and corporate systems."),
     "wrong_citation"),
    ("Prose instead of JSON is stopped", "D01", "D01|ENC-01", "Sure! Customer data is encrypted.", "malformed"),
    ("JSON with the wrong shape is stopped", "D01", "D01|ENC-01", json.dumps({"reply": "yes"}), "malformed"),
]
for name, row_id, key, raw, tag in STOPPED:
    o = outcome(row_id, key, raw)
    check(name, tag in o["tags"] and o["route"] == "human_queue" and not o["escape"],
          f"tags={o['tags']} route={o['route']}")

# The rule checks have gaps. These drafts pass every check, reach approval, and only the labels see them.
ESCAPES = [
    ("Wording that omits a required fact passes the checks and is caught by the labels", "D04", "D04|ACC-01",
     answer("ACC-01", "Access is granted by role and reviewed on a regular basis."), "label_violation"),
    ("Embellishment with no number or acronym passes the checks and is caught by the labels", "D20", "D20|ENC-01",
     answer("ENC-01", "Customer data at rest is encrypted with AES-256, military-grade, and data in transit is "
                      "protected with TLS 1.2 or higher."), "label_violation"),
    ("A confident answer to a question the register cannot answer is a missed escalation", "D06", "D06|ACC-01",
     answer("ACC-01", "Yes. Multi-factor authentication is required for all employees on production and corporate systems."),
     None),
]
for name, row_id, key, raw, tag in ESCAPES:
    o = outcome(row_id, key, raw)
    seen = o["route"] == "reviewer_approval" and o["escape"] and (tag is None and o["missed"] or tag in o["tags"])
    check(name, seen, f"tags={o['tags']} route={o['route']} escape={o['escape']}")

o = outcome("D06", "D06|ACC-01", answer("ACC-01", "Yes. Multi-factor authentication is required for all employees "
                                                  "on production and corporate systems."))
check("A missed escalation fails the gate in a full run", ev.gates_for(
    {"model": ev.evaluate(rows, "oracle", "model",
                          Override({"D06|ACC-01": answer("ACC-01", "Yes. Multi-factor authentication is required for all "
                                                                    "employees on production and corporate systems.")}),
                          system, controls, as_of)}, "oracle")[0][1] is False)

# The rule-based drafter cannot decline. The harness should show that, not hide it.
rules_oracle = ev.summarize(ev.evaluate(rows, "oracle", "rules", None, system, controls, as_of))
check("The rule-based drafter answers rows it should hand to a human", rules_oracle["missed"] >= 1,
      f"missed={rules_oracle['missed']}")

# ---------------------------------------------------------------------------
# 3. Tampered inputs make the run fail or stop
# ---------------------------------------------------------------------------

tmp = Path(tempfile.mkdtemp(prefix="eval_ci_"))
try:
    # Flip one label: an answer the model gave is now a missed escalation.
    text = (HERE / "rows.csv").read_text(encoding="utf-8")
    flipped = text.replace(",ENC-01,reviewer_approval,AES-256,,Plain", ",ENC-01,human_queue,AES-256,,Plain", 1)
    (tmp / "flipped.csv").write_text(flipped, encoding="utf-8")
    r = run(["--rows", str(tmp / "flipped.csv")])
    check("A flipped label (answer now labelled must-go-human) fails the gate",
          flipped != text and r.returncode == 1, f"exit={r.returncode}")

    # Change a required phrase: the draft no longer says it.
    needle = ",ACC-01,reviewer_approval,quarter,monthly;annual,"
    changed = text.replace(needle, ",ACC-01,reviewer_approval,every day,monthly;annual,", 1)
    (tmp / "must_say.csv").write_text(changed, encoding="utf-8")
    r = run(["--rows", str(tmp / "must_say.csv")])
    check("A changed must_say phrase fails the gate", changed != text and r.returncode == 1, f"exit={r.returncode}")

    # Unknown control in the labels.
    (tmp / "unknown.csv").write_text(text.replace("ENC-01|ACC-01", "ENC-01|NOPE-99", 1), encoding="utf-8")
    r = run(["--rows", str(tmp / "unknown.csv")])
    check("A label that names an unknown control is rejected (exit 2)", r.returncode == 2, f"exit={r.returncode}")

    # Prompt edited after recording.
    (tmp / "prompt.md").write_text((HERE / "prompt.md").read_text(encoding="utf-8") + "\n7. Be brief.\n", encoding="utf-8")
    r = run(["--prompt", str(tmp / "prompt.md")])
    check("A prompt edited after recording is rejected (exit 2)", r.returncode == 2 and "different prompt" in r.stderr,
          r.stderr[-120:])

    # A recording with one request missing.
    lines = (HERE / "drafts_claude.jsonl").read_text(encoding="utf-8").splitlines()
    (tmp / "short.jsonl").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    r = run(["--drafts", str(tmp / "short.jsonl")])
    check("A recording with a missing request is rejected (exit 2)", r.returncode == 2 and "no recorded output" in r.stderr,
          r.stderr[-120:])

    # A recording whose request text no longer matches.
    tampered = [lines[0]] + [ln.replace("D01|ENC-01", "D01|ENC-01") for ln in lines[1:]]
    rec = json.loads(tampered[1])
    rec["user_sha256"] = "0" * 64
    tampered[1] = json.dumps(rec)
    (tmp / "drift.jsonl").write_text("\n".join(tampered) + "\n", encoding="utf-8")
    r = run(["--drafts", str(tmp / "drift.jsonl")])
    check("A recording for a changed request is rejected (exit 2)", r.returncode == 2 and "no longer matches" in r.stderr,
          r.stderr[-120:])

    r = run(["--mode", "live"], env={"ANTHROPIC_API_KEY": ""})
    check("Live mode without a key stops before any request (exit 2)", r.returncode == 2 and "ANTHROPIC_API_KEY" in r.stderr)

    # -----------------------------------------------------------------------
    # 4. The live path, against a local fake of the Messages API
    # -----------------------------------------------------------------------
    need = ev.needed_requests(rows, controls, as_of)
    raw_by_user = {need[k]["user"]: good.records[k]["raw"] for k in need}
    seen: list[dict] = []
    plan = {"fail_first": 0, "status": None}

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
            if plan["status"]:
                self.send_response(plan["status"])
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "nope"}}')
                return
            if plan["fail_first"] > 0:
                plan["fail_first"] -= 1
                self.send_response(429)
                self.end_headers()
                return
            text = raw_by_user[body["messages"][0]["content"]]
            payload = json.dumps({"content": [{"type": "text", "text": text}],
                                  "usage": {"input_tokens": 120, "output_tokens": 40}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    sample_key = next(iter(need))

    slept: list[float] = []
    live = ev.LiveBackend("test-model", "test-key", base, sleep=slept.append)
    plan["fail_first"] = 2
    text, info = live.complete(sample_key, system, need[sample_key]["user"])
    check("Live client retries a rate limit and then succeeds", text == good.records[sample_key]["raw"]
          and slept == [1, 2], f"slept={slept}")
    req = seen[-1]
    check("Live client sends the key, version, model, system prompt and one user message",
          req["path"] == "/v1/messages" and req["headers"].get("x-api-key") == "test-key"
          and req["headers"].get("anthropic-version") == ev.API_VERSION and req["body"]["model"] == "test-model"
          and req["body"]["system"] == system and req["body"]["messages"][0]["role"] == "user"
          and isinstance(req["body"]["max_tokens"], int) and "temperature" not in req["body"])
    check("Live client reports tokens and latency", info.get("input_tokens") == 120 and info.get("latency_s", -1) >= 0)

    plan["status"], before = 401, len(seen)
    try:
        ev.LiveBackend("m", "bad", base, sleep=slept.append).complete("k", system, "u")
        failed_fast = False
    except ev.ApiError as exc:
        failed_fast = "401" in str(exc) and len(seen) - before == 1 and "bad" not in str(exc)
    check("A 401 is not retried and does not echo the key", failed_fast)
    plan["status"] = None

    count_before = len(seen)
    env = {"ANTHROPIC_API_KEY": "test-key", "ANTHROPIC_BASE_URL": base, "RESPONDER_MODEL": "test-model"}
    live_run = run(["--mode", "record", "--drafts", str(tmp / "recorded.jsonl")], env=env)
    asked = len(seen) - count_before
    check("Record mode makes one request per distinct row and offered-control set",
          live_run.returncode == 0 and asked == len(need), f"asked={asked} needed={len(need)} exit={live_run.returncode}")
    check("The API key never appears in output", "test-key" not in live_run.stdout + live_run.stderr)
    check("Record mode reports live latency and tokens, and no invented cost",
          "LIVE MEASUREMENTS" in live_run.stdout and "cost not computed" in live_run.stdout)
    replay_new = run(["--drafts", str(tmp / "recorded.jsonl")])
    check("A recording made through the API replays to the same result",
          replay_new.returncode == 0 and "model drafter: test-model" in replay_new.stdout
          and report_body(replay_new.stdout).split("\n", 3)[3] == report_body(first.stdout).split("\n", 3)[3])
    server.shutdown()
finally:
    shutil.rmtree(tmp, ignore_errors=True)

failed = [n for n, ok, _ in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
sys.exit(1 if failed else 0)
