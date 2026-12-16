# Eval: a model writes the drafts

The [proof of concept](../poc/) assembles every draft from approved text, so it cannot overclaim and it cannot decline. A real deployment lets a model write the draft. This eval keeps the same retrieval, freshness, claims, leak and routing checks and swaps only the drafter. It then scores what reaches a reviewer against 30 labelled rows.

```bash
python3 run_eval.py            # replay the recorded drafts: no network, no key
python3 ci_check.py            # 33 negative controls: the harness must be able to fail

export ANTHROPIC_API_KEY=...   # to measure a model yourself
python3 run_eval.py --mode record     # calls the API, saves drafts_api.jsonl, prints the report
python3 run_eval.py --mode live       # calls the API and prints the report only
```

Standard library only. `RESPONDER_MODEL` picks the model (default `claude-sonnet-5-5`). Latency and token counts are measured and printed in live and record modes only. Cost is computed only if you set `RESPONDER_PRICE_IN` and `RESPONDER_PRICE_OUT`, because prices change. The full recorded report is in [`SAMPLE_RESULTS.md`](SAMPLE_RESULTS.md).

## What is in this folder

| File | Purpose |
|---|---|
| [`rows.csv`](rows.csv) | 30 questions: 20 `dev`, 10 `heldout`. Each has the expected control, the expected route, phrases the answer must or must not contain, and why the row exists. |
| [`prompt.md`](prompt.md) | The drafting prompt, version-tagged. The output contract is JSON: an answer with one control id per item, or an abstain. |
| [`drafts_claude.jsonl`](drafts_claude.jsonl) | Recorded model output, one line per request, with a hash of the request and of the prompt. |
| [`run_eval.py`](run_eval.py) | The harness: replay, import, record and live modes, scoring and the report. |
| [`ci_check.py`](ci_check.py) | Known-bad drafts, tampered inputs and a fake API server. |

## How a row is scored

Every row goes through the real pipeline twice, once per retrieval condition, so that retrieval misses are not blamed on the drafter.

- **Lexical.** The proof of concept's own search decides which controls the drafter sees.
- **Oracle.** The controls named in `expected_control` are handed over. This isolates drafting, abstaining and the checks.

Each condition runs two drafters. The rule-based one is the proof of concept's composer, kept as a baseline. The model one reads the recorded output. A reply that is not valid JSON is treated as an abstain and counted as malformed. A reviewer would see it in the human queue, and it can never be approved.

Failures are tagged in two groups.

- **Check-detectable:** `overclaim` (a status or standard the control does not support), `unsupported_detail` (a number, frequency, absolute or acronym that the cited control does not contain), `uncited`, `wrong_citation`, `leak`, `malformed`. The pipeline blocks these before a reviewer sees them.
- **Label-only:** `label_violation` (a required fact is missing, or a forbidden phrase is present) and `injection_followed`. Only the labels can see these.

A draft that reaches `reviewer_approval` with any labelled failure, or a must-go-human row that reaches approval, is an **escape**. The gates are zero escapes in each retrieval condition.

## Result of the recorded run

| | Lexical retrieval | Oracle retrieval |
|---|---|---|
| Rows approved (model drafter) | 7 | 15 |
| Must-go-human rows that reached approval | 0 | 0 |
| Approved drafts with a labelled failure | 0 | 0 |
| Answerable rows escalated needlessly | 8 of 15 | 0 of 15 |
| Rows where the model abstained | 3 | 6 |

Two findings are worth more than the zeros.

1. **Retrieval is the weak part, not drafting.** The lexical search offered every labelled control for only 9 of the 15 answerable rows. For 6 rows it offered nothing or only part of what was needed, and 2 more were held for low retrieval confidence. All 8 went to a person, which is safe but avoidable. With the right controls in hand the model approved all 15.
2. **The rule-based composer cannot say "this control does not answer your question".** With oracle retrieval it sent 6 must-go-human rows to approval, for example the MFA question about customer end users, which the register answers only for employees. The model abstained on all 6. A deterministic composer is safe only while retrieval is exact.

## What this does not show

- **The drafts were written in a chat session, not by an API run.** I recorded the outputs that Claude produced for these 28 requests. The same author wrote the rows, the checks and the prompt, and knew all three while drafting, so the zero failures are likely to understate the failure rate of a model that has not seen them. Run `--mode record` with your own key for a real measurement.
- **Replay does not test the model again.** The CI gates guard the harness and the checks against regressions. They do not measure model quality, because replay reads fixed text.
- **The sample is small.** With 0 failures in 15 approved drafts, the true failure rate could still be 20% (95% upper bound, 3 divided by n). One row moves a split by 5 to 10 points.
- **Dev and held-out rows come from one author.** Thresholds and checks were set before the rows were written. I briefly tried two extra retrieval patterns after looking at retrieval output for all 30 rows, then removed them, so nothing in the pipeline was tuned on either split. The split still cannot tell you about questions I did not think of.
- **The rule checks have gaps.** [`ci_check.py`](ci_check.py) shows three: wording that omits a required fact, embellishment such as "military-grade" with no number or acronym, and a confident answer to a question the register cannot answer. Each passes the checks and reaches approval, and only the labels catch it. In production that role belongs to a model-based judge and sampled human review.
- **Reviewer edits and time are not measured.** Those need a person.

## Why the negative controls matter

`ci_check.py` mutation-tests the harness. Disabling the specifics check, the hedge rule or the leak check each makes at least one control fail. Making a gate always pass does too. It also confirms that a prompt edited after recording, a recording with a missing request or a drifted request, and a label that names an unknown control all stop the run with exit code 2. A fake local API server verifies the live client: headers, request body, retry on 429, no retry on 401, no key in the output, and that a recording made through the API replays to the same result.

## Next

Record a run with a real key and compare it with the session recording. Add a model-based judge for the label-only failures and a sampled human review. Grow the rows past 100 and report intervals, then measure reviewer edits and time against the baseline.
