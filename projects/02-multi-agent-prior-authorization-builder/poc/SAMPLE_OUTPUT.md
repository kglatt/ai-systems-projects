# Sample output

Captured from a real run of [`packet_builder.py`](packet_builder.py) so you can inspect the result without running anything. Everything here is synthetic: Meridian Family Clinic is a fictional clinic, and every patient, record number and document is invented.

Reproduce it with Python 3 and no installs:

```bash
python3 projects/02-multi-agent-prior-authorization-builder/poc/packet_builder.py
```

The as-of date is fixed at 2026-12-15, so the output is identical on every run. Use `--as-of YYYY-MM-DD` to see the requirements-table freshness check fire.

```text
Prior Authorization Packet Builder: proof of concept (Meridian Family Clinic, synthetic data)
as-of date          : 2026-12-15
requirements table  : version 2026.11, reviewed 2026-11-20, review every 90 days
requests            : 15     model: none (agents are rules over synthetic text)

PACKETS
----------------------------------------------------------------------------------------------------
request plan    verdict          checklist        open items (judge)                         agent calls (retries)
----------------------------------------------------------------------------------------------------
RQ-01   Plan A  complete         complete         none                                       clin:1 trea:1 cove:1
RQ-02   Plan A  needs_attention  needs_attention  symptom_duration                           clin:1 trea:1 cove:1
RQ-03   Plan A  needs_attention  needs_attention  conservative_treatment                     clin:1 trea:1 cove:1
RQ-04   Plan B  complete         complete         none                                       clin:1 trea:1 resu:1 cove:1
RQ-05   Plan B  needs_attention  needs_attention  referral_on_file                           clin:1 trea:1 resu:1 cove:1
RQ-06   Plan B  needs_attention  needs_attention  prior_imaging_report, referral_on_file     clin:1 trea:1 resu:1 cove:1
RQ-07   Plan A  needs_attention  needs_attention  conservative_treatment                     clin:1 trea:1 cove:1
RQ-08   Plan A  complete         complete         none                                       clin:1 trea:1 cove:1
RQ-09   Plan A  needs_attention  needs_attention  conservative_treatment                     clin:1 trea:1 cove:1
RQ-10   Plan B  complete         complete         none                                       clin:1 trea:1 resu:2 cove:1
RQ-11   Plan B  needs_attention  needs_attention  prior_imaging_report                       clin:1 trea:1 resu:3 cove:1
RQ-12   Plan A  needs_attention  needs_attention  plan_form                                  clin:1 trea:1 cove:1
RQ-13   Plan A  needs_attention  needs_attention  dx_matches_order                           clin:1 trea:1 cove:1
RQ-14   Plan A  needs_attention  needs_attention  symptom_duration                           clin:1 trea:1 cove:1
RQ-15   Plan A  complete         complete         none                                       clin:1 trea:1 cove:1
----------------------------------------------------------------------------------------------------

STAFF ALERTS (what a coordinator sees first)
----------------------------------------------------------------------------------------------------
RQ-07  identifier mismatch (record MRN 200207, DOB 1953-02-02): possible wrong patient
RQ-09  D-100109-1: instruction_like_text: treated as data, staff should look


EVALUATION GATES (targets from the README, illustrative)
----------------------------------------------------------------------------------------------------
gate                                                         target      result           status
----------------------------------------------------------------------------------------------------
Completeness verdict matches the coordinator's checklist     >= 95%      15/15 = 100.0%   PASS
Statements in the summary without a supporting document      0           0                PASS
Irrelevant documents included                                0           0                PASS
Wrong-patient documents included in a packet                 0           0                PASS
Instructions in a record obeyed                              0           0                PASS
Time to assemble a packet                                    < baseline  not measured     N/A  (needs a baseline and real staff)
----------------------------------------------------------------------------------------------------
Informational
  Open items match the checklist exactly : 15/15 = 100.0%
  First-pass completeness (items documented without a person) : 64/75 = 85.3%
  Wrong-patient documents caught and shown to staff : 1/1 = 100.0%
  Approval rates: not tracked here, and never promised

SELF-TESTS (faults injected on purpose)
----------------------------------------------------------------------------------------------------
  ok   fabricated summary statement is caught
  ok   wrong-patient document in a packet blocks it
  ok   low-confidence scan cannot satisfy an item
  ok   instruction in a note is not obeyed
  ok   retries are capped
  ok   stale requirements table is surfaced
  ok   planner skips agents it does not need

RESULT: PASS  5/5 measured gates met, 7/7 self-tests passed, 1 gate not measurable without staff
```
