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

**Design spec.** A prototype would build the registry and tracker, run scans against mock broker sites, and prove the approval gate: no submission leaves the device without the user's click.

**Version 2 idea: email confirmation links.** The agent could read the dedicated opt-out inbox and open a confirmation link only when its domain matches the registry entry for a pending request. Any other link is shown to the user and never opened. This removes the most tedious manual step, so I'd ship it only after version 1 proves the approval gate and match scoring work.
