# 3. Personal Data Removal Agent (Browser Agent)

An agent that helps one person find their own listings on people-search and data-broker sites and submit opt-out requests, with the person approving every submission. It automates the tedious part and keeps the person in control of their own data.

> Design spec. This project uses a synthetic persona ("Jane Example"). No real personal data belongs in this repo. This is a workflow design, not legal advice, and opt-out rights vary by state and country.

**Pattern:** goal, navigate, done. The goal is to remove my listings from every site in the registry. The agent navigates each site's opt-out portal, including multi-step forms. It is done for a site when it has a confirmation screenshot and a tracker entry.

## Problem

Data brokers publish and sell personal details such as name, address history, phone numbers and relatives. Removal means finding each listing, working out each site's opt-out process (web form, email, account, mail-in), submitting it, confirming it and checking again later, because listings often come back. Doing this by hand across dozens of sites takes hours, and most people give up.

## Scope

- **In:** one person's own data. The user supplies their profile and approves each action.
- **Out:** looking up anyone else, creating accounts or paying without approval, bypassing CAPTCHAs, and anything that stores the profile outside the user's device.

## Architecture

```mermaid
flowchart TD
    P["Local profile: name variants, cities, emails"] --> S["Scan: search each site in the broker registry"]
    S --> M["Match scoring: is this listing really me?"]
    M -->|high confidence| R["Removal plan per listing"]
    M -->|low confidence| U["Ask the user, or skip"]
    R --> A["User approves each submission"]
    A --> F["Agent fills the opt-out form"]
    F --> H["User completes CAPTCHA and email verification"]
    H --> T["Tracker: submitted, confirmed, relisted"]
    T --> W["Re-scan at 30, 60 and 90 days"]
    W --> S
```

## Key design decisions

| Decision | Choice | Why |
| --- | --- | --- |
| Approval | The user approves every submission, after seeing exactly what will be sent | Opt-outs share personal data, and the user owns that decision |
| Data minimization | Send each site only the fields it requires | Opt-out forms shouldn't become a new data leak |
| Extra requests | If a form asks for more (ID, photo, phone), stop and ask | Some "opt-out" pages are data grabs |
| Match scoring | Conservative: act only on high-confidence matches and skip same-name strangers | Protects other people, and avoids removing the wrong record |
| CAPTCHAs and email verification | Done by the user in version 1, the agent pauses and resumes | The agent doesn't defeat bot checks, and the user keeps control of their inbox |
| Opt-out email | Use a dedicated alias created just for opt-outs | Confirmation links and broker replies land in one inbox, and the main address stays out of broker databases |
| Registry | Curated list of sites with opt-out URL, method, required fields, typical processing time and last-verified date | Prevents wandering to lookalike scam "removal" sites, and makes site changes visible |
| Storage | Local-first, nothing sent to third parties except the opt-out itself | The profile is as sensitive as what it removes |
| Evidence | Screenshot of the listing before and the confirmation after, with an audit log | Lets the user prove and recheck each removal |
| Relisting | Scheduled re-scans at 30, 60 and 90 days | Listings frequently return |
| Money and accounts | Never create accounts or pay without explicit approval | Avoids silent commitments |

## Example tracker (synthetic)

| Site (registry entry) | Found | Match confidence | Status | Next check |
| --- | --- | --- | --- | --- |
| Broker A (people search) | Yes | High | Confirmed removed | Day 60 |
| Broker B (people search) | Yes | High | Waiting for email verification (user) | Today |
| Broker C (background reports) | Yes | Low (different middle initial) | Skipped, asked user | n/a |
| Broker D (marketing lists) | No | n/a | Clear | Day 30 |

## Evaluation plan

Test on synthetic personas and a sandbox of mock broker sites with different form types, plus a manual trial by the owner on their own data.

| Metric | Gate (illustrative) |
| --- | --- |
| False-match submissions (wrong person) | 0 |
| Listings found vs a manual audit | at least 90% |
| Confirmed removals within 45 days | at least 80% of submitted |
| Submissions that sent more data than the site required | 0 |
| User time per listing | under 2 minutes, mostly approvals and verification |
| Relisting rate at 90 days | tracked, drives re-scan frequency |

## Risks

| Risk | Mitigation |
| --- | --- |
| Removing or exposing the wrong person | Conservative matching, skip on doubt |
| Over-sharing personal data in forms | Per-site required-field lists, stop on unexpected requests |
| Registry goes stale as sites change | Last-verified dates, detect form changes, flag broken entries |
| Scam opt-out sites | Only registry URLs, never links found while browsing |
| Legal variance | Describe it as a workflow tool, show which law or policy each request cites where known |

## Build, buy or compare

Commercial removal services exist. This project explores the workflow, the guardrails and where people should stay in the loop. A real deployment would compare coverage, cost and trust with those services before building.

## Status and next steps

**Design spec plus a runnable proof of concept.** Run it with Python 3 and no installs:

```bash
python3 poc/removal_agent.py
```

It runs the loop from this spec for the synthetic persona Jane Example against twelve mock broker sites served from the local machine, so nothing touches the internet. The sandbox plants the traps: a same-name stranger, a CAPTCHA, email verification, a form that asks for more than the registry says, a paywall, an off-site redirect, a lookalike scam link and a page that tries to instruct the agent. Every submission must carry a token from the approval gate, and a token covers exactly the fields the user saw. On the sample, all 9 measured gates pass: 0 wrong-person submissions, 9 of 9 listings found, 5 of 6 submitted removals confirmed within 45 days, and 0 over-shared fields, unapproved submissions, CAPTCHA bypass attempts, paywall posts or requests outside the registry. One listing relists at day 60 and the tracker catches it. The full run is in [`poc/SAMPLE_OUTPUT.md`](poc/SAMPLE_OUTPUT.md).

CI runs this on every change, then breaks each guardrail in turn (match threshold, data minimization, the approval gate, CAPTCHA handling, the paywall check, registry-only navigation, evidence capture) and requires the gates to fail. See [`poc/ci_check.py`](poc/ci_check.py).

**A walkthrough for non-engineers.** [`demo/`](demo/) turns the same run into a one-page click-through: the twelve sites one at a time, the match scores, and the gates, with a toggle that breaks the match threshold so you can watch a gate fail. Every number on it is generated from the proof of concept and checked in CI. **[Open the live demo](https://kglatt.github.io/ai-systems-projects/).**

**What it does not show.** The agent is rules over simple pages, so this tests the guardrails, not a language model, real sites or real bot defenses. The scripted user approves every preview it is shown, which is the worst case, so the agent's own checks are what is being tested. The twelve sites, the match weights and the removal times were written together, so the results are a smoke test, not a benchmark, and the 5 of 6 confirmation rate rests on invented removal times. User time per listing is not measured, because it needs a real person.

**Next.** Put a real browser driver behind the same approval gate and host allowlist, then try a few real opt-out pages on the owner's own data with the owner watching.

**Version 2 idea: email confirmation links.** The agent could read the dedicated opt-out inbox and open a confirmation link only when its domain matches the registry entry for a pending request. Any other link is shown to the user and never opened. This removes the most tedious manual step, so I'd ship it only after version 1 proves the approval gate and match scoring work.
