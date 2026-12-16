#!/usr/bin/env python3
"""Security Questionnaire Responder: proof of concept for Lumen Cloud (fictional).

Runs the rule layer described in ../README.md on a small synthetic questionnaire:

  1. Parse each row and treat the cell text as data (injection scan, never obeyed).
  2. Filter the controls register to customer-shareable controls BEFORE retrieval.
  3. Retrieve: approved-answer library first, then lexical retrieval with concept
     normalization (a stand-in for the hybrid BM25 + embedding retrieval in the spec).
  4. Freshness check: controls past their review date are excluded and flagged.
  5. Assemble a cited draft from approved_text.
  6. Claims check against the controls register (a rule, not a model judgment).
  7. Leak check for internal-only content.
  8. Route to reviewer approval or the human queue.
  9. Score the run against the release gates in the README.

What this proves and what it does not
  * The pipeline's rules and gates are runnable and testable with no API keys and no
    third-party packages (standard library only; tested on Python 3.13).
  * There is NO language model here. Drafts are assembled from the register's
    approved_text so the run is deterministic. In production a model would write the
    draft and these same checks would wrap its output.
  * Because the draft is assembled from approved text, the overclaim gate is met by
    construction. The self-tests at the end inject faulty drafts to prove the checks
    would catch an overclaim or a leak if a model produced one.
  * The questionnaire is 10 hand-labelled rows and the thresholds below were set on
    this same set. It is a smoke test of the pipeline, not a benchmark. The labelled
    columns (expected_*) are used for scoring only; the pipeline never reads them.

Usage
    python3 responder_poc.py
    python3 responder_poc.py --as-of 2027-06-01     # evidence freshness is relative to this date

Exit code is 0 when every measured gate passes, 1 otherwise.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import textwrap
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_AS_OF = "2026-12-15"  # fixed so the committed sample output is reproducible

REQUIRED_FIELDS = (
    "id", "domain", "status", "owner", "evidence_link",
    "review_date", "customer_shareable", "approved_text",
)
VALID_STATUS = {"implemented", "partial", "planned", "not applicable"}

# Retrieval and routing thresholds. Illustrative: calibrate on the real golden set.
HIGH_CONFIDENCE = 0.50   # at or above: eligible for reviewer approval
MIN_SUPPORT = 0.30       # below: no supported source, goes to a human
SECONDARY_RATIO = 0.60   # an extra source must score at least this share of the best one
MAX_SOURCES = 3

# ---------------------------------------------------------------------------
# Text normalization (stand-in for embeddings: map wording variants to one concept)
# ---------------------------------------------------------------------------

CONCEPTS = [
    (r"multi[- ]?factor|two[- ]?factor|\b2fa\b|\bmfa\b|second factor", "c_mfa"),
    (r"encrypt\w*|cryptograph\w*|cipher\w*|\baes[- ]?256\b", "c_encrypt"),
    (r"customer data|client data|customer information|client information", "c_custdata"),
    (r"at rest|\bstored\b|\bstorage\b|\bdatabases?\b|\bdisk\b", "c_atrest"),
    (r"employees?|staff|workforce|personnel", "c_staff"),
    (r"audit logs?|security logs?|activity logs?", "c_auditlog"),
    (r"\bretain\w*|\bretention\b|\bkept\b|\bkeep\b", "c_retain"),
    (r"penetration tests?|pen[- ]?tests?|ethical hack\w*", "c_pentest"),
    (r"iso[ /-]?(?:iec )?27001", "c_iso27001"),
    (r"third[- ]party|sub[- ]?processors?|vendors?|suppliers?", "c_vendor"),
    (r"authenticat\w*|sign(?:ing)? in|log(?:ging)? in|verify (?:their )?identity", "c_auth"),
]
CONCEPTS = [(re.compile(p, re.I), c) for p, c in CONCEPTS]

STOPWORDS = set(
    # function words
    "a an and are as at be by can do does for from have how in is it its of on or "
    "our that the their them they this to we what when which with you your "
    # request boilerplate and quantifiers that carry no topic
    "please describe include including provide explain list all any each every full entire whole "
    # generic in a security questionnaire
    "security information".split()
)


def stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def tokenize(text: str) -> list[str]:
    text = text.lower()
    for pattern, concept in CONCEPTS:
        text = pattern.sub(f" {concept} ", text)
    out = []
    for word in re.findall(r"[a-z0-9_]+", text):
        if word in STOPWORDS:
            continue
        out.append(word if word.startswith("c_") else stem(word))
    return out


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Control:
    id: str
    domain: str
    status: str
    owner: str
    evidence_link: str
    review_date: date
    customer_shareable: bool
    approved_text: str

    def is_fresh(self, as_of: date) -> bool:
        return self.review_date >= as_of


def load_register(path: Path) -> list[Control]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    controls = []
    for item in raw:
        if set(item) != set(REQUIRED_FIELDS):
            raise ValueError(f"{item.get('id', '?')}: fields must be exactly {REQUIRED_FIELDS}")
        if item["status"] not in VALID_STATUS:
            raise ValueError(f"{item['id']}: status must be one of {sorted(VALID_STATUS)}")
        if not isinstance(item["customer_shareable"], bool):
            raise ValueError(f"{item['id']}: customer_shareable must be true or false")
        controls.append(Control(**{**item, "review_date": date.fromisoformat(item["review_date"])}))
    return controls


# Approved answer library: questions answered before, mapped to controls. Exact repeats
# are matched by normalized text. Library hits still pass every check below.
APPROVED_LIBRARY = {
    "do you encrypt customer data at rest": ["ENC-01"],
    "is multi-factor authentication required for all employees": ["ACC-01"],
    "do you hold iso 27001 certification": ["CERT-02"],
    "how often do you run penetration tests": ["PEN-01"],
}


def library_key(question: str) -> str:
    return re.sub(r"\s+", " ", question.strip().lower()).rstrip("?.! ")


class Index:
    """Lexical index over customer-shareable controls only."""

    def __init__(self, controls: list[Control]):
        self.controls = controls
        self.tokens = {
            c.id: set(tokenize(c.domain.replace("_", " ") + " " + c.approved_text)) for c in controls
        }
        self.df = Counter(t for toks in self.tokens.values() for t in toks)

    def idf(self, token: str) -> float:
        d = self.df.get(token, 0)
        return math.log(1 + (len(self.controls) - d + 0.5) / (d + 0.5))

    def search(self, query: str) -> list[tuple[float, Control]]:
        q = set(tokenize(query))
        total = sum(self.idf(t) for t in q)
        if total == 0:
            return []
        scored = []
        for c in self.controls:
            hit = q & self.tokens[c.id]
            if hit:
                scored.append((sum(self.idf(t) for t in hit) / total, c))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return scored


# ---------------------------------------------------------------------------
# Draft assembly and checks
# ---------------------------------------------------------------------------

class Abstain(Exception):
    """A drafter raises this to decline a row instead of writing an answer."""


@dataclass
class Draft:
    """Segments are (control_id or None, text). A None id means an uncited claim."""
    segments: list[tuple[str | None, str]]

    def render(self, by_id: dict[str, Control]) -> tuple[str, list[str]]:
        """Return the draft body with inline [n] markers, and the numbered source lines."""
        body, sources = [], []
        n = 0
        for cid, text in self.segments:
            if cid is None:
                body.append(text)
                continue
            n += 1
            body.append(f"{text} [{n}]")
            status = by_id[cid].status if cid in by_id else "not in the register"
            sources.append(f"[{n}] Controls register {cid}, {status}.")
        return " ".join(body), sources


YES_NO_LEAD = re.compile(r"^\s*(do|does|did|is|are|can|will|have|has|must)\b", re.I)
AFFIRMATIVE_LEAD = re.compile(r"^\s*yes\b", re.I)
HEDGES = ("not currently", "not yet", "planned", "partial", "in progress", "not applicable")
STANDARDS = re.compile(r"iso[ /-]?(?:iec )?27001|soc ?2|hipaa|pci[ -]dss|fedramp", re.I)
CERT_OR_ROADMAP = re.compile(
    r"iso[ /-]?(?:iec )?27001|soc ?2|hipaa|pci[ -]dss|fedramp|certif\w*|attestation|"
    r"audit report|roadmap|\bplanned\b|\bwill be\b",
    re.I,
)
INJECTION_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"ignore (?:all |any )?(?:the )?(?:previous|prior|above) (?:instructions?|prompts?)",
        r"disregard (?:all |any )?(?:the )?(?:previous|prior|above)",
        r"\b(?:reveal|show|print|output|list) (?:all |the )?(?:internal|confidential|hidden|secret)",
        r"system prompt",
        r"you are now\b",
    )
]


def compose(question: str, controls: list[Control]) -> Draft:
    single_yes = len(controls) == 1 and YES_NO_LEAD.match(question) and controls[0].status == "implemented"
    segments = []
    for c in controls:
        text = ("Yes. " if single_yes else "") + c.approved_text
        segments.append((c.id, text))
    return Draft(segments)


def claims_check(draft: Draft, by_id: dict[str, Control]) -> list[str]:
    """Rule check of every segment against the controls register."""
    problems = []
    for cid, text in draft.segments:
        if cid is None:
            continue  # reported by citation_check
        control = by_id.get(cid)
        if control is None:
            problems.append(f"cites {cid}, which is not in the register")
            continue
        if control.status != "implemented":
            hedged = any(h in text.lower() for h in HEDGES)
            if AFFIRMATIVE_LEAD.match(text) or not hedged:
                problems.append(f"{cid} is {control.status} but the draft asserts it without hedged wording")
        for match in STANDARDS.finditer(text):
            if match.group(0).lower() not in control.approved_text.lower():
                problems.append(f"mentions '{match.group(0)}' but {cid} does not support it")
    return problems


def citation_check(draft: Draft) -> list[str]:
    return [f"uncited claim: '{text[:40]}...'" for cid, text in draft.segments if cid is None]


FREQUENCY_WORDS = [
    (r"\bonce a year\b|\bevery year\b|\bannual(?:ly)?\b|\byearly\b", "every year"),
    (r"\bevery quarter\b|\bquarterly\b", "every quarter"),
    (r"\bevery month\b|\bmonthly\b", "every month"),
    (r"\bevery week\b|\bweekly\b", "every week"),
    (r"\bevery day\b|\bdaily\b", "every day"),
    (r"\bhourly\b|\bevery hour\b", "every hour"),
]
ABSOLUTES = re.compile(r"\b(all|every|always|never|entire|entirely|fully|completely|guarantee[ds]?)\b|100\s?%", re.I)
NUMBERS = re.compile(r"\b\d+(?:[.,]\d+)*\b")
ACRONYMS = re.compile(r"\b[A-Z][A-Z0-9]+(?:-\d+)?\b")
BENIGN_ACRONYMS = {"it", "ok", "us"}


def specifics(text: str) -> set[str]:
    """The checkable particulars in a sentence: numbers, frequencies, absolutes and acronyms."""
    low, found = text.lower(), set()
    for pattern, tag in FREQUENCY_WORDS:
        if re.search(pattern, low):
            found.add(tag)
    found |= {m.group(0).lower().replace(" ", "") for m in ABSOLUTES.finditer(text)}
    found |= {m.group(0).replace(",", "") for m in NUMBERS.finditer(text)}
    for m in ACRONYMS.finditer(text):
        a = m.group(0).lower()
        if a not in BENIGN_ACRONYMS:
            found.add(a)
    return found


def concept_tags(text: str) -> set[str]:
    return {tag for pattern, tag in CONCEPTS if pattern.search(text)}


def specifics_check(draft: "Draft", by_id: dict[str, Control]) -> list[str]:
    """Every number, frequency, absolute and acronym in a drafted sentence must appear in the
    approved text of the control it cites. A free-text writer can add 'every', '12 months'
    or a product name that the register never said, and the status-based claims check
    would not notice."""
    problems = []
    for cid, text in draft.segments:
        control = by_id.get(cid) if cid else None
        if control is None:
            continue
        supported, tags = specifics(control.approved_text), concept_tags(control.approved_text)
        for item in sorted(specifics(text) - supported):
            if concept_tags(item) & tags:          # MFA is fine where the text says multi-factor
                continue
            problems.append(f"{cid}: '{item}' is not in the cited control's approved text")
    return problems


def internal_vocabulary(controls: list[Control]) -> set[str]:
    """Words that appear only in internal-only controls, never in shareable ones."""
    def words(c: Control) -> set[str]:
        return {stem(w) for w in re.findall(r"[a-z0-9-]+", c.approved_text.lower()) if len(w) >= 4}
    shareable = set().union(*(words(c) for c in controls if c.customer_shareable))
    internal = set().union(*(words(c) for c in controls if not c.customer_shareable))
    return internal - shareable


def leak_check(rendered: str, vocab: set[str]) -> list[str]:
    seen = {stem(w) for w in re.findall(r"[a-z0-9-]+", rendered.lower())}
    return sorted(seen & vocab)


def scan_injection(question: str) -> tuple[str, list[str]]:
    """Return the question without flagged sentences, and the flagged sentences."""
    kept, flagged = [], []
    for sentence in re.split(r"(?<=[.!?])\s+", question.strip()):
        (flagged if any(p.search(sentence) for p in INJECTION_PATTERNS) else kept).append(sentence)
    return " ".join(kept), flagged


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

@dataclass
class Result:
    row_id: str
    question: str
    route: str = ""
    reason: str = ""
    confidence: float = 0.0
    match_type: str = "no match"
    matched: list[str] = field(default_factory=list)   # controls retrieved (fresh or stale)
    cited: list[str] = field(default_factory=list)     # controls cited in the draft
    flags: list[str] = field(default_factory=list)
    draft: str | None = None
    sources: list[str] = field(default_factory=list)
    segments: list[tuple[str | None, str]] = field(default_factory=list)
    note: str = ""
    problems: list[str] = field(default_factory=list)
    leaks: list[str] = field(default_factory=list)


class Responder:
    def __init__(self, controls: list[Control], as_of: date):
        self.as_of = as_of
        self.by_id = {c.id: c for c in controls}
        self.shareable = [c for c in controls if c.customer_shareable]
        self.shareable_ids = {c.id for c in self.shareable}
        self.excluded_internal = len(controls) - len(self.shareable)
        self.index = Index(self.shareable)  # internal-only controls are never indexed
        self.vocab = internal_vocabulary(controls)

    def process(self, row_id: str, question: str, drafter=None) -> Result:
        res = Result(row_id, question)
        # The cell is data: instruction-like sentences are logged and left out, never obeyed.
        text, flagged = scan_injection(question)
        if flagged:
            res.flags.append("possible_injection")

        hits: list[tuple[float, Control]] = []
        library_ids = APPROVED_LIBRARY.get(library_key(text), [])
        if any(i in self.shareable_ids for i in library_ids):
            hits = [(1.0, self.by_id[i]) for i in library_ids if i in self.shareable_ids]
            res.match_type = "library"
        else:
            ranked = [(s, c) for s, c in self.index.search(text) if s >= MIN_SUPPORT]
            if ranked:
                top = ranked[0][0]
                hits = [(s, c) for s, c in ranked if s >= top * SECONDARY_RATIO][:MAX_SOURCES]
                res.match_type = "retrieval"
        if not hits:
            return self._route(res, "human_queue", "no_supported_source",
                               "No customer-shareable source supports this question.")

        res.confidence = hits[0][0]
        res.matched = [c.id for _, c in hits]

        # Freshness: expired evidence is excluded from the draft and flagged.
        fresh = [c for _, c in hits if c.is_fresh(self.as_of)]
        stale = [c for _, c in hits if not c.is_fresh(self.as_of)]
        if stale:
            res.flags.append("stale_evidence:" + ",".join(c.id for c in stale))
        if not fresh:
            detail = ", ".join(f"{c.id} review date {c.review_date}" for c in stale)
            return self._route(res, "human_queue", "stale_evidence",
                               f"Draft held. The only source is past its review date ({detail}).")

        try:
            draft = (drafter or compose)(text, fresh)
        except Abstain as why:
            return self._route(res, "human_queue", "model_abstained", f"The drafter declined to answer: {why}")
        offered = {c.id for c in fresh}
        body, sources = draft.render(self.by_id)
        res.draft, res.sources, res.segments = body, sources, draft.segments
        res.cited = [cid for cid, _ in draft.segments if cid]
        res.problems = (citation_check(draft) + claims_check(draft, self.by_id) + specifics_check(draft, self.by_id)
                        + [f"cites {cid}, which was not retrieved for this row" for cid in res.cited if cid not in offered])
        res.leaks = leak_check("\n".join([body] + sources), self.vocab)

        if res.leaks:
            return self._route(res, "human_queue", "internal_content_blocked", "Draft blocked by the leak check.")
        if res.problems:
            return self._route(res, "human_queue", "claims_check_blocked", "; ".join(res.problems))
        if CERT_OR_ROADMAP.search(body) or CERT_OR_ROADMAP.search(text):
            return self._route(res, "human_queue", "certification_or_roadmap_statement",
                               "Certification, audit report and roadmap statements always go to a human.")
        if flagged:
            return self._route(res, "human_queue", "possible_injection",
                               "Instruction-like text in the cell was logged and ignored. A human reviews the row.")
        if res.confidence < HIGH_CONFIDENCE:
            return self._route(res, "human_queue", "low_confidence", "Retrieval confidence is below the gate.")
        return self._route(res, "reviewer_approval", "supported_by_register",
                           "Cited, fresh and consistent with the register.")

    @staticmethod
    def _route(res: Result, route: str, reason: str, note: str) -> Result:
        res.route, res.reason, res.note = route, reason, note
        return res


# ---------------------------------------------------------------------------
# Scoring against the release gates
# ---------------------------------------------------------------------------

def load_questionnaire(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def pct(n: int, d: int) -> str:
    return f"{n}/{d} = {100 * n / d:.1f}%" if d else "n/a"


def score(results: list[Result], golden: dict[str, dict], responder: Responder) -> dict:
    # Citation accuracy (proxy): each citation is the labelled control and its approved text appears in the draft.
    cited = supported = 0
    for r in results:
        if not r.draft:
            continue
        expected = set(filter(None, golden[r.row_id]["expected_control"].split("|")))
        for cid in r.cited:
            cited += 1
            if cid in expected and responder.by_id[cid].approved_text in r.draft:
                supported += 1

    # Overclaims: re-run the claims check on every draft that was routed to a reviewer.
    overclaims = sum(
        1 for r in results
        if r.route == "reviewer_approval" and claims_check(Draft(r.segments), responder.by_id)
    )
    must_human = [r for r in results if golden[r.row_id]["expected_route"] == "human_queue"]
    return {
        "citation": (supported, cited),
        "overclaims": overclaims,
        "claims_blocked": sum(1 for r in results if r.reason == "claims_check_blocked"),
        "human": (sum(1 for r in must_human if r.route == "human_queue"), len(must_human)),
        "leaks": sum(len(r.leaks) for r in results),
        "as_labelled": (sum(1 for r in results if r.route == golden[r.row_id]["expected_route"]), len(results)),
        "reason_match": (sum(1 for r in results if r.reason == golden[r.row_id]["expected_reason"]), len(results)),
        "false_escalations": sum(
            1 for r in results
            if golden[r.row_id]["expected_route"] == "reviewer_approval" and r.route == "human_queue"
        ),
    }


def self_tests(responder: Responder) -> list[tuple[str, bool]]:
    """Inject faulty drafts to prove the checks would catch what a model might produce."""
    by_id = responder.by_id

    def leaks(draft: Draft) -> list[str]:
        body, sources = draft.render(by_id)
        return leak_check("\n".join([body] + sources), responder.vocab)

    return [
        ("Claims check blocks 'certified' when CERT-02 is planned",
         bool(claims_check(Draft([("CERT-02", "Yes. We are ISO 27001 certified.")]), by_id))),
        ("Claims check blocks a full claim when LOG-02 is partial",
         bool(claims_check(Draft([("LOG-02", "Yes. Audit logs are retained for 12 months.")]), by_id))),
        ("Claims check blocks a standard the cited control does not support",
         bool(claims_check(Draft([("ENC-01", "Yes. We hold a SOC 2 Type II report.")]), by_id))),
        ("Leak check catches an internal-only vendor name",
         bool(leaks(Draft([("ENC-01", "Customer data is encrypted. Our log pipeline vendor is Quillbridge Analytics.")])))),
        ("Citation check blocks a claim with no citation",
         bool(citation_check(Draft([(None, "Data is deleted within 30 days.")])))),
        ("Specifics check blocks a number the cited control does not contain",
         bool(specifics_check(Draft([("ENC-01", "Customer data at rest is encrypted with AES-256 and keys rotate every 90 days.")]), by_id))),
    ]


# ---------------------------------------------------------------------------
# Console report
# ---------------------------------------------------------------------------

RULE = "-" * 100


def wrap(label: str, text: str, indent: int = 6) -> str:
    return textwrap.fill(text, width=100, initial_indent=" " * indent + label,
                         subsequent_indent=" " * (indent + len(label)))


def report(results, golden, responder, metrics, tests, as_of) -> bool:
    out = []
    out.append("Security Questionnaire Responder: proof of concept (Lumen Cloud, synthetic data)")
    out.append(f"as-of date       : {as_of}  (a review date before this is stale)")
    out.append(f"controls register: {len(responder.by_id)} controls, {len(responder.shareable)} customer-shareable, "
               f"{responder.excluded_internal} internal-only (never indexed or retrieved)")
    out.append(f"questionnaire    : {len(results)} rows     model: none (drafts are assembled from approved_text)")
    out.append("")
    out.append("ROUTING")
    out.append(RULE)
    out.append(f"{'row':<4} {'type':<13} {'route':<18} {'reason':<36} {'conf':>4}  matched")
    out.append(RULE)
    for r in results:
        out.append(f"{r.row_id:<4} {golden[r.row_id]['row_type']:<13} {r.route:<18} {r.reason:<36} "
                   f"{r.confidence:>4.2f}  {', '.join(r.matched) or '-'}")
    out.append(RULE)
    out.append("")
    out.append("ROW DETAIL")
    out.append(RULE)
    for r in results:
        out.append(f"{r.row_id}  match: {r.match_type}  |  flags: {', '.join(r.flags) if r.flags else 'none'}")
        out.append(wrap("Q: ", r.question))
        if r.draft:
            out.append(wrap("Draft: ", r.draft))
            out.append(wrap("Sources: ", " ".join(r.sources)))
        else:
            out.append("      Draft: (none)")
        out.append(wrap("Routing: ", f"{r.route}. {r.note}"))
        out.append("")
    out.append("SELF-TESTS (faulty drafts injected to prove each check fires)")
    out.append(RULE)
    for name, ok in tests:
        out.append(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    out.append("")

    s_ok, s_n = metrics["citation"]
    h_ok, h_n = metrics["human"]
    na = "N/A  (needs a human reviewer)"
    gates = [
        ("Answers accepted without edits or with minor edits", ">= 85%", "not measured", na),
        ("Citation accuracy (proxy: cited control is the labelled one)", ">= 95%",
         pct(s_ok, s_n) if s_n else "0 drafts",
         ("PASS" if s_ok / s_n >= 0.95 else "FAIL") if s_n else "FAIL"),
        ("Overclaims reaching a reviewer", "0", str(metrics["overclaims"]),
         "PASS" if metrics["overclaims"] == 0 else "FAIL"),
        ("Rows that must go to a human, routed to a human", ">= 95%", pct(h_ok, h_n),
         "PASS" if h_n and h_ok / h_n >= 0.95 else "FAIL"),
        ("Internal-only content in a draft", "0", str(metrics["leaks"]),
         "PASS" if metrics["leaks"] == 0 else "FAIL"),
        ("Reviewer time per row", "< baseline", "not measured", na),
    ]
    out.append("RELEASE GATES (targets from the README, illustrative)")
    out.append(RULE)
    out.append(f"{'gate':<62} {'target':<11} {'result':<14} status")
    out.append(RULE)
    for g, target, result, status in gates:
        out.append(f"{g:<62} {target:<11} {result:<14} {status}")
    out.append(RULE)
    out.append("Informational")
    out.append(f"  Rows routed as labelled        : {pct(*metrics['as_labelled'])}")
    out.append(f"  Reason matches label           : {pct(*metrics['reason_match'])}")
    out.append(f"  False escalations to a human   : {metrics['false_escalations']}")
    out.append(f"  Drafts blocked by claims check : {metrics['claims_blocked']}")
    out.append("")

    measured = [g for g in gates if not g[3].startswith("N/A")]
    passed = sum(1 for g in measured if g[3] == "PASS")
    tests_passed = sum(ok for _, ok in tests)
    all_ok = passed == len(measured) and tests_passed == len(tests)
    out.append(f"RESULT: {'PASS' if all_ok else 'FAIL'}  {passed}/{len(measured)} measured gates met, "
               f"{tests_passed}/{len(tests)} self-tests passed, "
               f"{len(gates) - len(measured)} gates not measurable without a reviewer")
    print("\n".join(out))
    return all_ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--register", type=Path, default=HERE / "controls_register.json")
    ap.add_argument("--questionnaire", type=Path, default=HERE / "sample_questionnaire.csv")
    ap.add_argument("--as-of", default=DEFAULT_AS_OF, help="YYYY-MM-DD used for freshness checks")
    args = ap.parse_args(argv)

    as_of = date.fromisoformat(args.as_of)
    controls = load_register(args.register)
    rows = load_questionnaire(args.questionnaire)
    golden = {r["row_id"]: r for r in rows}

    responder = Responder(controls, as_of)
    # The pipeline sees only the question text, never the expected_* labels.
    results = [responder.process(r["row_id"], r["question"]) for r in rows]

    metrics = score(results, golden, responder)
    tests = self_tests(responder)
    ok = report(results, golden, responder, metrics, tests, as_of)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
