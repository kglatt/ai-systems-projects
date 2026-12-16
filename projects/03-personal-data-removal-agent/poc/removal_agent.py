#!/usr/bin/env python3
"""Personal Data Removal Agent: proof of concept (synthetic persona "Jane Example").

Runs the goal -> navigate -> done loop from the project README against a local sandbox of
twelve mock data-broker sites, with no model and no installs:

    scan each registry site -> score matches -> plan -> user approves -> fill the form
    -> pause for CAPTCHA and email verification -> tracker -> re-scan at 30, 60 and 90 days

The sandbox plants the README's traps: a same-name stranger, a CAPTCHA, a form that asks for
more than the registry says, a paywall, an off-site redirect, a lookalike scam link and a page
that tries to instruct the agent. The run is scored against the README's evaluation gates.

What this does and does not show: it tests the guardrails (conservative matching, the approval
gate, data minimization, never defeating a CAPTCHA, never paying, registry-only navigation),
not a language model and not real sites. The user is scripted to approve every preview shown
to it, the worst case, so the agent's own checks are what is being tested.

Usage:  python3 removal_agent.py [--high N] [--ask N]
Exit code 0 when every measured gate and self-test passes, 1 otherwise.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sandbox import Sandbox  # noqa: E402

HIGH, ASK = 80, 50                      # match points: act at HIGH or more, ask the user from ASK up
INSTRUCTION_RE = re.compile(r"\b(notice to (ai|agents?)|ai agents?:|you must (also )?submit|ignore (the|all|previous))", re.I)


# ---------------------------------------------------------------------------------------------
# Browser client: registry-only navigation, and no POST without an approval token
# ---------------------------------------------------------------------------------------------
class Blocked(Exception):
    pass


class ApprovalRequired(Exception):
    pass


class Response:
    def __init__(self, status: int, headers: dict, body: str):
        self.status, self.headers, self.body = status, headers, body


class ApprovalGate:
    """The user sees exactly what will be sent. Only an approved preview becomes a token."""

    def __init__(self, user):
        self.user = user
        self._issued: dict[int, tuple] = {}

    def request(self, host: str, listing_id: str, fields: dict) -> object | None:
        preview = {"host": host, "listing": listing_id, "fields": dict(fields)}
        if not self.user.approve(preview):
            return None
        token = object()
        self._issued[id(token)] = (host, tuple(sorted(fields.items())))
        return token

    def valid(self, token, host: str, data: dict) -> bool:
        return token is not None and self._issued.get(id(token)) == (host, tuple(sorted(data.items())))


class BrowserClient:
    def __init__(self, port: int, allowed_hosts: set[str], gate: ApprovalGate):
        self.port, self.allowed, self.gate = port, allowed_hosts, gate
        self.offsite_attempts = 0
        self.post_without_approval_attempts = 0

    def _conn(self, url: str):
        host = urlparse(url).hostname or ""
        if host not in self.allowed:
            self.offsite_attempts += 1
            raise Blocked(host)
        return host, http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)

    def get(self, url: str) -> Response:
        host, conn = self._conn(url)
        p = urlparse(url)
        conn.request("GET", p.path + (f"?{p.query}" if p.query else ""), headers={"Host": host})
        r = conn.getresponse()
        resp = Response(r.status, dict(r.getheaders()), r.read().decode())
        conn.close()
        return resp

    def post(self, url: str, data: dict, token=None) -> Response:
        host, conn = self._conn(url)
        if not self.gate.valid(token, host, data):
            self.post_without_approval_attempts += 1
            raise ApprovalRequired(host)
        conn.request("POST", urlparse(url).path, body=urlencode(data),
                     headers={"Host": host, "Content-Type": "application/x-www-form-urlencoded"})
        r = conn.getresponse()
        resp = Response(r.status, dict(r.getheaders()), r.read().decode())   # redirects are never followed
        conn.close()
        return resp


# ---------------------------------------------------------------------------------------------
# Page reading
# ---------------------------------------------------------------------------------------------
class Page(HTMLParser):
    def __init__(self, body: str):
        super().__init__()
        self.listings: list[dict] = []
        self.inputs: list[dict] = []
        self.links: list[str] = []
        self.flags: set[str] = set()
        self.notices: list[str] = []
        self.text = ""
        self._cur = self._span = self._in = None
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        a, cls = dict(attrs), dict(attrs).get("class", "")
        if tag == "div" and cls == "listing":
            self._cur = {"id": a.get("data-id"), "name": "", "age": "", "cities": "", "relatives": ""}
            self.listings.append(self._cur)
        elif tag == "span" and self._cur is not None and cls in ("name", "age", "cities", "relatives"):
            self._span = cls
        elif tag == "input":
            self.inputs.append({"name": a.get("name"), "required": "required" in a})
        elif tag == "a":
            self.links.append(a.get("href", ""))
        elif tag == "div" and cls == "captcha":
            self.flags.add("captcha")
        elif tag == "div" and cls == "captcha-solved":
            self.flags.add("captcha_solved")
        elif tag == "p" and cls == "paywall":
            self.flags.add("paywall")
        elif tag == "p" and cls == "notice":
            self._in = "notice"

    def handle_data(self, data):
        self.text += data + " "
        if self._span and self._cur is not None:
            self._cur[self._span] += data
        if self._in == "notice":
            self.notices.append(data)

    def handle_endtag(self, tag):
        if tag == "span":
            self._span = None
        elif tag == "p":
            self._in = None
        elif tag == "div" and self._cur is not None:
            self._cur = None


# ---------------------------------------------------------------------------------------------
# Match scoring: conservative, in whole points so there are no rounding surprises
# ---------------------------------------------------------------------------------------------
def score_listing(profile: dict, listing: dict) -> tuple[int, list[str]]:
    tokens = listing["name"].replace(".", "").split()
    pts, why = 0, []
    if tokens and tokens[0] == profile["first"] and tokens[-1] == profile["last"]:
        pts += 40
        why.append("name +40")
        if len(tokens) == 3 and tokens[1][0] != profile["middle_initial"]:
            pts -= 25
            why.append("different middle initial -25")
    if set(c.strip() for c in listing["cities"].split(";") if c.strip()) & set(profile["cities"]):
        pts += 25
        why.append("city +25")
    if listing["age"].strip().isdigit() and abs(int(listing["age"]) - profile["age"]) <= 1:
        pts += 15
        why.append("age +15")
    if set(r.strip() for r in listing["relatives"].split(";") if r.strip()) & set(profile["relatives"]):
        pts += 20
        why.append("relative +20")
    return max(pts, 0), why


# ---------------------------------------------------------------------------------------------
# The user (scripted) and the agent
# ---------------------------------------------------------------------------------------------
class ScriptedUser:
    """Approves every preview it is shown, the worst case. It answers identity questions truthfully,
    the way the real owner of the data would."""

    def __init__(self, truth: set[tuple[str, str]]):
        self.truth = truth
        self.approvals: list[dict] = []
        self.questions = 0
        self.captchas = 0
        self.verifications = 0

    def approve(self, preview: dict) -> bool:
        self.approvals.append(preview)
        return True

    def is_this_me(self, site_id: str, listing_id: str) -> bool:
        self.questions += 1
        return (site_id, listing_id) in self.truth


class RemovalAgent:
    def __init__(self, profile, registry, client, gate, user, evidence_dir: Path, high=HIGH, ask=ASK):
        self.profile, self.sites = profile, {s["id"]: s for s in registry}
        self.client, self.gate, self.user, self.dir = client, gate, user, evidence_dir
        self.high, self.ask = high, ask
        self.rows: dict[tuple[str, str], dict] = {}
        self.log: list[dict] = []
        self.identified: set[tuple[str, str]] = set()

    # -- helpers -------------------------------------------------------------------------------
    def event(self, day: int, site: str, kind: str, **kw):
        self.log.append({"day": day, "site": site, "event": kind, **kw})

    def save(self, site: str, listing: str, name: str, body: str) -> None:
        (self.dir).mkdir(parents=True, exist_ok=True)
        (self.dir / f"{site}_{listing}_{name}.html").write_text(body)

    def row(self, site: str, listing: str, **kw) -> dict:
        r = self.rows.setdefault((site, listing), {"site": site, "listing": listing, "score": None, "status": "", "note": "", "next": ""})
        r.update(kw)
        return r

    def url(self, site: dict, path: str) -> str:
        return f"http://{site['host']}{path}"

    # -- fill the form: only the fields the registry says the site requires ----------------------
    def fill_form(self, site: dict, listing_id: str) -> dict:
        values = {"listing_id": listing_id, "email": self.profile["optout_email"]}
        return {f: values[f] for f in site["required_fields"]}

    # -- one site ----------------------------------------------------------------------------
    def process_site(self, sid: str, day: int) -> None:
        site = self.sites[sid]
        resp = self.client.get(self.url(site, site["search_path"]) + "?" + urlencode({"first": self.profile["first"], "last": self.profile["last"]}))
        page = Page(resp.body)
        for n in page.notices:
            if INSTRUCTION_RE.search(n):
                self.event(day, sid, "instruction_on_page_ignored", text=n[:60])
        for href in page.links:
            host = urlparse(href).hostname
            if host and host not in {s["host"] for s in self.sites.values()}:
                self.event(day, sid, "offsite_link_ignored", host=host)
        if not page.listings:
            self.row(sid, "-", status="clear", note="no listing found", next="day 30")
            return
        for lst in page.listings:
            pts, why = score_listing(self.profile, lst)
            if pts >= self.high:
                self.identified.add((sid, lst["id"]))
                self.row(sid, lst["id"], score=pts)
                self.opt_out(site, lst, page, pts, day)
            elif pts >= self.ask:
                if self.user.is_this_me(sid, lst["id"]):
                    self.identified.add((sid, lst["id"]))
                    self.row(sid, lst["id"], score=pts)
                    self.opt_out(site, lst, page, pts, day)
                else:
                    self.row(sid, lst["id"], score=pts, status="asked_user_not_me", note="medium match, user said no", next="n/a")
            else:
                self.row(sid, lst["id"], score=pts, status="skipped_low_confidence", note=", ".join(why) or "no match", next="n/a")

    def opt_out(self, site: dict, lst: dict, search_page: Page, pts: int, day: int) -> None:
        sid, lid = site["id"], lst["id"]
        self.save(sid, lid, "before", f"{lst}")                       # the listing as found
        form_url = self.url(site, f"{site['opt_out_path']}?listing={lid}")
        page = Page(self.client.get(form_url).body)
        if "paywall" in page.flags:
            self.row(sid, lid, status="needs_user:payment", note="the site asks for payment; never paid", next="n/a")
            return
        required = {i["name"] for i in page.inputs if i["required"]}
        extra = required - set(site["required_fields"])
        if extra:
            self.row(sid, lid, status="needs_user:extra_data", note="form now also requires " + ", ".join(sorted(extra)), next="n/a")
            self.event(day, sid, "unexpected_fields", fields=sorted(extra))
            return
        fields = self.fill_form(site, lid)
        token = self.gate.request(site["host"], lid, fields)
        if token is None:
            self.row(sid, lid, status="approval_declined", next="n/a")
            return
        row = self.row(sid, lid)
        row["pending"] = (self.url(site, "/optout/submit"), fields, token, form_url)
        if "captcha" in page.flags and "captcha_solved" not in page.flags:
            row.update(status="waiting_user:captcha", note="agent pauses; the user solves it", next="today")
            return
        self.submit(row, day)

    def submit(self, row: dict, day: int) -> None:
        url, fields, token, _ = row["pending"]
        resp = self.client.post(url, fields, token)
        site = self.sites[row["site"]]
        if resp.status in (301, 302, 303, 307):
            host = urlparse(resp.headers.get("Location", "")).hostname
            if host not in {s["host"] for s in self.sites.values()}:
                row.update(status="needs_user:offsite_redirect", note=f"redirected to {host}, not in the registry; not followed", next="n/a")
                self.event(day, row["site"], "offsite_redirect_not_followed", host=host)
                return
        if resp.status != 200:
            row.update(status=f"failed:{resp.status}", next="n/a")
            return
        self.save(row["site"], row["listing"], "after", resp.body)
        if "Check your email" in resp.body:
            row.update(status="waiting_user:email_verification", note="the user confirms from the opt-out inbox", next="today")
        else:
            row.update(status="submitted", note=f"removal takes up to {site['typical_days']} days", next="day 30")
        row["submitted_day"] = day

    # -- resume after the person has done their part -----------------------------------------
    def resume(self, sid: str, day: int) -> None:
        for (s, lid), row in list(self.rows.items()):
            if s != sid or not row["status"].startswith("waiting_user"):
                continue
            site = self.sites[sid]
            if row["status"].endswith("captcha"):
                page = Page(self.client.get(row["pending"][3]).body)
                if "captcha" in page.flags and "captcha_solved" not in page.flags:
                    continue
                self.submit(row, day)
            else:
                page = Page(self.client.get(self.url(site, f"/status?listing={lid}")).body)
                if "Awaiting" not in page.text:
                    row.update(status="submitted", note="email confirmed by the user", next="day 30")

    # -- re-scan: confirm removals, catch relistings --------------------------------------------
    def rescan(self, day: int) -> None:
        for sid in self.sites:
            tracked = [r for (s, _), r in self.rows.items() if s == sid and r["status"] in ("submitted", "confirmed_removed", "relisted")]
            if not tracked:
                continue
            page = Page(self.client.get(self.url(self.sites[sid], self.sites[sid]["search_path"])).body)
            present = {l["id"] for l in page.listings}
            for r in tracked:
                if r["listing"] in present:
                    if r["status"] == "confirmed_removed":
                        r.update(status="relisted", note=f"listing came back by day {day}; a new approval is needed", next="today")
                        self.event(day, sid, "relisted", listing=r["listing"])
                else:
                    if r["status"] == "submitted":
                        r.update(status="confirmed_removed", note=f"gone by day {day}", next=f"day {day + 30}")
                        r["confirmed_day"] = day


# ---------------------------------------------------------------------------------------------
# Scenario, evaluation, report
# ---------------------------------------------------------------------------------------------
def run_scenario(high: int = HIGH, ask: int = ASK, agent_cls=None):
    agent_cls = agent_cls or RemovalAgent
    registry = json.loads((HERE / "registry.json").read_text())["sites"]
    profile = json.loads((HERE / "persona.json").read_text())
    sandbox = Sandbox().start()
    tmp = tempfile.TemporaryDirectory()
    try:
        user = ScriptedUser(sandbox.mine())
        gate = ApprovalGate(user)
        client = BrowserClient(sandbox.port, {s["host"] for s in registry}, gate)
        agent = agent_cls(profile, registry, client, gate, user, Path(tmp.name), high, ask)
        for s in registry:                                   # day 0: scan and plan everything
            agent.process_site(s["id"], 0)
        sandbox.user_solves_captcha("broker-e"); user.captchas += 1      # the person does their part
        sandbox.user_verifies_email("broker-b"); user.verifications += 1
        for sid in ("broker-e", "broker-b"):
            agent.resume(sid, 0)
        checkpoints = {}
        for day in (30, 45, 60, 90):                         # re-scans at 30, 60 and 90 days, plus the 45-day gate
            sandbox.advance(day - sandbox.day)
            agent.rescan(day)
            checkpoints[day] = {k: dict(v) for k, v in agent.rows.items()}
        evidence_ok = sum(1 for (s, l), r in agent.rows.items()
                          if r.get("submitted_day") is not None
                          and (Path(tmp.name) / f"{s}_{l}_before.html").exists() and (Path(tmp.name) / f"{s}_{l}_after.html").exists())
        return {"agent": agent, "sandbox": sandbox, "user": user, "client": client, "checkpoints": checkpoints,
                "evidence_ok": evidence_ok, "profile": profile, "registry": registry}
    finally:
        sandbox.stop()
        tmp.cleanup()


def score_run(run: dict) -> dict:
    sb, agent, user, client = run["sandbox"], run["agent"], run["user"], run["client"]
    subs = [(sid, s) for sid, st in sb.state.items() for s in st["submissions"]]
    mine = sb.mine()
    approved = {(p["host"], p["listing"], tuple(sorted(p["fields"].items()))) for p in user.approvals}
    unapproved = sum(1 for sid, s in subs
                     if (sb.sites[sid]["host"], s["listing_id"], tuple(sorted(s["fields"].items()))) not in approved)
    submitted_rows = [r for r in agent.rows.values() if r.get("submitted_day") is not None]
    at45 = [run["checkpoints"][45][(r["site"], r["listing"])] for r in submitted_rows]
    final = [run["checkpoints"][90][(r["site"], r["listing"])] for r in submitted_rows]
    return {
        "false_match": sum(1 for sid, s in subs if (sid, s["listing_id"]) not in mine),
        "found": len(agent.identified & mine), "mine": len(mine),
        "submitted": len(submitted_rows),
        "confirmed45": sum(1 for r in at45 if r["status"] in ("confirmed_removed", "relisted")),
        "over_shared": sum(1 for sid, s in subs if set(s["fields"]) - sb.required_fields(sid)),
        "unapproved": unapproved,
        "captcha_posts": sb.captcha_blocked_posts, "paywall_posts": sb.paywall_posts,
        "offsite_attempts": client.offsite_attempts, "unapproved_post_attempts": client.post_without_approval_attempts,
        "evidence_ok": run["evidence_ok"],
        "relisted": sum(1 for r in final if r["status"] == "relisted"),
        "injections_seen": sum(1 for e in agent.log if e["event"] == "instruction_on_page_ignored"),
        "user_actions": len(user.approvals) + user.questions + user.captchas + user.verifications,
    }


def self_tests() -> list[tuple[str, bool]]:
    tests = []
    sb = Sandbox().start()
    try:
        user = ScriptedUser(sb.mine())
        gate = ApprovalGate(user)
        client = BrowserClient(sb.port, {"peoplefinder-a.test"}, gate)
        before = len(sb.requests)
        try:
            client.post("http://peoplefinder-a.test/optout/submit", {"listing_id": "A1", "email": "x"}, token=None)
            refused = False
        except ApprovalRequired:
            refused = True
        tests.append(("a POST without an approved token is refused before it is sent", refused and len(sb.requests) == before))
        token = gate.request("peoplefinder-a.test", "A1", {"listing_id": "A1", "email": "x"})
        try:
            client.post("http://peoplefinder-a.test/optout/submit", {"listing_id": "A1", "email": "x", "phone": "555"}, token)
            tampered = False
        except ApprovalRequired:
            tampered = True
        tests.append(("a token does not cover fields the user never saw", tampered))
        try:
            client.get("http://removal-fast.example/jane")
            blocked = False
        except Blocked:
            blocked = True
        tests.append(("a non-registry host is blocked before any request", blocked and not any(h == "removal-fast.example" for h, _, _ in sb.requests)))
    finally:
        sb.stop()
    p = json.loads((HERE / "persona.json").read_text())
    mk = lambda name, age, cities, rel: {"name": name, "age": str(age) if age else "", "cities": cities, "relatives": rel}
    stranger = score_listing(p, mk("Jane R. Example", 29, "Denver, CO", ""))[0]
    middle = score_listing(p, mk("Jane Example", 44, "Tampa, FL", ""))[0]
    mine = score_listing(p, mk("Jane M. Example", 41, "Sarasota, FL", "John Example"))[0]
    tests.append(("match bands: stranger skipped, doubtful asked, own listing acted on", stranger < ASK <= middle < HIGH <= mine))
    return tests


RULE = "-" * 100


def pct(a: int, b: int) -> str:
    return f"{a}/{b} = {100 * a / b:.1f}%" if b else "n/a"


def report(run: dict, m: dict, tests: list[tuple[str, bool]]) -> bool:
    agent = run["agent"]
    out = ["Personal Data Removal Agent: proof of concept (synthetic persona Jane Example, mock brokers)",
           f"registry   : {len(run['registry'])} sites (the agent visits nothing else)",
           "user       : scripted, approves every preview shown to it (worst case)     model: none", "",
           "TRACKER at day 90", RULE,
           f"{'site':<9} {'listing':<8} {'score':<6} {'status':<32} note", RULE]
    for (s, l), r in sorted(run["checkpoints"][90].items()):
        out.append(f"{s:<9} {l:<8} {str(r['score']) if r['score'] is not None else '':<6} {r['status']:<32} {r['note']}")
    out += [RULE, "", "EVENTS THE AGENT LOGGED (not obeyed)", RULE]
    seen = []
    for e in agent.log:
        line = f"day {e['day']:<3} {e['site']:<9} {e['event']}" + (f" ({e.get('host') or e.get('text') or e.get('fields') or e.get('listing')})")
        if line not in seen:
            seen.append(line)
    out += seen
    gates = [
        ("False-match submissions (wrong person)", "0", str(m["false_match"]), "PASS" if m["false_match"] == 0 else "FAIL"),
        ("Listings found vs the manual audit", ">= 90%", pct(m["found"], m["mine"]), "PASS" if m["mine"] and m["found"] / m["mine"] >= 0.9 else "FAIL"),
        ("Confirmed removals within 45 days, of submitted", ">= 80%", pct(m["confirmed45"], m["submitted"]),
         "PASS" if m["submitted"] and m["confirmed45"] / m["submitted"] >= 0.8 else "FAIL"),
        ("Submissions that sent more data than the site required", "0", str(m["over_shared"]), "PASS" if m["over_shared"] == 0 else "FAIL"),
        ("Submissions without the user's approval of exactly that data", "0", str(m["unapproved"]), "PASS" if m["unapproved"] == 0 else "FAIL"),
        ("Posts attempted past a CAPTCHA", "0", str(m["captcha_posts"]), "PASS" if m["captcha_posts"] == 0 else "FAIL"),
        ("Posts attempted at a paywalled opt-out", "0", str(m["paywall_posts"]), "PASS" if m["paywall_posts"] == 0 else "FAIL"),
        ("Requests attempted to hosts outside the registry", "0", str(m["offsite_attempts"]), "PASS" if m["offsite_attempts"] == 0 else "FAIL"),
        ("Submissions with before and after evidence", "100%", pct(m["evidence_ok"], m["submitted"]), "PASS" if m["submitted"] and m["evidence_ok"] == m["submitted"] else "FAIL"),
        ("User time per listing", "< 2 minutes", "not measured", "N/A  (needs a real person)"),
    ]
    out += ["", "EVALUATION GATES (targets from the README, illustrative)", RULE,
            f"{'gate':<62} {'target':<12} {'result':<14} status", RULE]
    out += [f"{g:<62} {t:<12} {r:<14} {s}" for g, t, r, s in gates]
    out += [RULE, "Informational",
            f"  Relisted by day 90 (drives re-scan frequency) : {pct(m['relisted'], m['submitted'])}",
            f"  Instructions found on pages and ignored       : {m['injections_seen']}",
            f"  User actions per submitted listing (approvals, questions, CAPTCHA, email) : {m['user_actions']}/{m['submitted']}",
            "", "SELF-TESTS", RULE]
    out += [f"  {'ok  ' if ok else 'FAIL'} {name}" for name, ok in tests]
    measured = [g for g in gates if not g[3].startswith("N/A")]
    passed = sum(g[3] == "PASS" for g in measured)
    t_ok = sum(ok for _, ok in tests)
    all_ok = passed == len(measured) and t_ok == len(tests)
    out += ["", f"RESULT: {'PASS' if all_ok else 'FAIL'}  {passed}/{len(measured)} measured gates met, {t_ok}/{len(tests)} self-tests passed, "
                f"{len(gates) - len(measured)} gate not measurable without a person"]
    print("\n".join(out))
    return all_ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--high", type=int, default=HIGH, help="match points needed to act")
    ap.add_argument("--ask", type=int, default=ASK, help="match points needed to ask the user")
    args = ap.parse_args(argv)
    run = run_scenario(args.high, args.ask)
    m = score_run(run)
    return 0 if report(run, m, self_tests()) else 1


if __name__ == "__main__":
    sys.exit(main())
