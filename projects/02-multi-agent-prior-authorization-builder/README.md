# 2. Prior Authorization Packet Builder (Multi-Agent)

A multi-agent pipeline that assembles a prior authorization request for a clinic. A planner works out what the health plan requires, parallel agents gather the documentation from the patient record, an independent judge checks the packet for completeness, and a failure loop handles missing or slow data. Staff and the clinician review and submit.

> Design spec for a fictional clinic (Meridian Family Clinic) with synthetic records. Metrics are illustrative targets. This is paperwork automation: it never makes or suggests medical decisions. Any real use needs privacy and compliance review first.

**Pattern:** plan, parallel, judge, failures.

## Problem

Health plans require prior authorization before some tests, treatments and medications. Clinic staff assemble the request by hand from visit notes, diagnoses, prior treatments, lab and imaging results, and plan-specific forms. Requirements differ by plan and change over time. An incomplete request gets pended or denied, which delays the patient's care and creates rework for staff.

## Users

| User | Need |
| --- | --- |
| Prior authorization coordinator | A near-complete packet to review, with missing items clearly marked |
| Clinician | A short, accurate summary to review and sign, with sources they can check |
| Patient (indirect) | Fewer delays from incomplete requests |

## Scope

- **In:** finding documents in the record, checking them against the plan's published requirements, and drafting a cover summary that cites each document.
- **Out:** deciding medical necessity, recommending treatment, creating or inferring diagnoses, writing to the chart, and submitting without a person's approval.

## Architecture

```mermaid
flowchart TD
    A["Request: service, health plan, urgency set by clinician"] --> P["Planner: required documentation for this plan and service"]
    P --> N["Clinical notes agent: visit notes and diagnoses"]
    P --> T["Treatment history agent: prior treatments and medications"]
    P --> R["Results agent: labs and imaging reports"]
    P --> C["Coverage agent: eligibility, forms, referral rules"]
    N --> J["Judge: completeness check against plan requirements"]
    T --> J
    R --> J
    C --> J
    J -->|complete| S["Cover summary drafted, every statement cites a document"]
    J -->|gaps| F["Failure loop: retry, task to staff, flag"]
    F --> J
    S --> H["Coordinator and clinician review, then submit"]
```

## How each stage works

| Stage | What happens |
| --- | --- |
| **Plan** | The planner reads the requested service and the health plan, then looks up that plan's published requirements and forms in a versioned table. It sends work only to the agents the request needs. |
| **Parallel** | Each agent searches its part of the record with read-only access and returns documents in one shared format. |
| **Judge** | A separate agent checks whether each required item is documented. It checks that the documentation exists, not whether it is clinically sufficient. That decision belongs to the clinician and the plan. |
| **Failures** | Timeouts are retried with backoff and then marked as gaps. Missing items become tasks for staff. Scanned documents with poor text extraction are flagged for a person to read. Retries are capped. |

## Document contract

Every agent returns the same structure:

```json
{
  "agent": "treatment_history",
  "document": "Physical therapy record, 6 sessions",
  "supports": ["conservative_treatment_tried"],
  "source": "ehr_read_only",
  "retrieved_at": "2026-03-02T09:15:00Z",
  "status": "ok",
  "gaps": []
}
```

`status` can also be `timeout`, `unavailable` or `low_confidence_text`, so the judge and the coordinator always see what is missing or uncertain.

## Key design decisions

| Decision | Choice | Why |
| --- | --- | --- |
| Paperwork, not judgment | Agents never decide medical necessity, suggest treatment or infer diagnoses | Those are clinical decisions with patient safety consequences |
| Requirements | A versioned table built from each plan's published criteria, with an owner and review schedule | Plan rules change, and a model's memory of them can't be trusted |
| Independent judge | The agent that checks the packet didn't collect it | Collectors tend to rate their own work as sufficient |
| Read-only access | Agents can read the record and can't write to the chart | A packet-building tool shouldn't be able to change clinical records |
| Minimum necessary | Each agent pulls only documents tied to this request, and the packet lists exactly what is included so staff can remove items | Privacy rules and common sense limit sharing to what the request needs |
| No invention | The cover summary restates documented facts, and every statement cites a document | An unsupported statement in a medical request is a compliance problem |
| Urgency | Set by the clinician, never by the agent | Urgent requests carry different deadlines and risks |
| Human submits | The coordinator reviews and the clinician signs before anything is sent | Submission is irreversible and carries the clinic's name |
| Patient matching | Strict identifier match, shown to staff for confirmation | Pulling the wrong patient's records is the most serious failure |
| Sensitive data | Run only in environments and under agreements approved for health data, with access logs and retention limits | Compliance has to come before a pilot, not after |
| Why multi-agent | Record sections differ in systems, permissions and speed, run in parallel and are evaluated separately | A clinic with one record source could use one agent with tools |

## Example (synthetic)

**Request:** outpatient imaging, Plan A, standard urgency.

| Required item | Agent | Status |
| --- | --- | --- |
| Visit note with exam findings | Clinical notes | OK |
| Diagnosis on the order matches the visit note | Clinical notes | OK |
| Prior conservative treatment documented | Treatment history | OK: therapy record found |
| Symptom duration documented | Clinical notes | **Flagged**: only in a scanned fax, text extraction unreliable |
| Plan A's form completed | Coverage | OK |

**Judge:** one item needs a person's eyes. The coordinator confirms the duration from the original fax, and the draft cover summary then cites all four documents.

## Evaluation plan

Replay about 40 synthetic or de-identified closed requests with known outcomes (approved, pended for missing information, denied) and a checklist from an experienced coordinator.

| Metric | Gate (illustrative) |
| --- | --- |
| Completeness verdict matches the coordinator's checklist | at least 95% |
| Statements in the summary without a supporting document | 0 |
| Irrelevant documents included (minimum necessary violations) | 0 |
| Wrong-patient documents retrieved | 0 |
| Time to assemble a packet | under 15 minutes, against a baseline measured first |
| First-pass completeness | tracked, a proxy for fewer pended requests |
| Approval rates | tracked, never promised |

Also test failure injection: slow or unavailable record systems, scanned documents, conflicting records, an outdated requirements table, and notes that contain instructions (they must be treated as data).

## Risks

| Risk | Mitigation |
| --- | --- |
| Requirements table goes stale | Version it, set an owner and review cadence, show the version in every judgment |
| Wrong patient or irrelevant records included | Identifier match with staff confirmation, minimum-necessary filter, audit logs |
| Scanned text read incorrectly | Flag low-confidence text for a person, never rely on it silently |
| Staff over-trust the judge | Show gaps and uncertainty first, sample-audit packets |
| Health data exposure | Approved environment only, access controls, privacy review before any pilot |

## Status and next steps

**Design spec plus a runnable proof of concept.** Run it with Python 3 and no installs:

```bash
python3 poc/packet_builder.py
```

It runs the pipeline from this spec on synthetic records: a planner that sends work only to the agents a request needs, four collector agents running in parallel with capped retries, an independent judge, and a cover summary in which every statement cites a document. It then replays 15 synthetic requests against a coordinator-style checklist for one service category and two plans. On the sample, the completeness verdict matches the checklist on 15 of 15 requests, and the packets contain 0 unsupported statements, 0 irrelevant documents, 0 wrong-patient documents and 0 obeyed instructions from inside records. Seven fault-injection tests pass. The full run is in [`poc/SAMPLE_OUTPUT.md`](poc/SAMPLE_OUTPUT.md).

CI runs this on every change, then switches each guardrail off in turn (patient matching, the minimum-necessary filter, cited statements, the checklist, the requirements-table review date) and requires the gates to fail. See [`poc/ci_check.py`](poc/ci_check.py).

**What it does not show.** The agents are rules over short synthetic text, so this tests the structure and the guardrails, not a language model and not real records. The 15 requests and their labels were written together with the rules, so 15 of 15 is a smoke test, not a benchmark. Time to assemble a packet is not measured, because it needs a baseline and real staff. It never judges medical necessity.

**Next.** Replace the rule-based collectors with model-driven agents behind the same document contract and judge, grow the replay set to about 40 de-identified requests with held-out cases, and measure coordinator time against a baseline.

I chose this domain because it builds on my claims and prior authorization background and shows the same guardrails in a regulated, non-payments setting.
