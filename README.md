# AI Systems Projects

[![PoC release gates](https://github.com/kglatt/ai-systems-projects/actions/workflows/poc-gates.yml/badge.svg)](https://github.com/kglatt/ai-systems-projects/actions/workflows/poc-gates.yml)

Three product specs showing how I would bring AI into regulated, high-trust work: cybersecurity, healthcare administration and consumer privacy. Each one targets a workflow that is slow, repetitive and expensive to get wrong, and each is built so a person stays accountable for the decisions that matter.

> **Status: design specs, each with a runnable proof of concept.** Every project has an architecture, design decisions, guardrails, an evaluation plan and a path to a first pilot. Each also ships a proof of concept that runs on the Python standard library with no keys or packages, and CI runs its release gates on every change. They are smoke tests on synthetic data, not benchmarks and not deployed systems. The scenarios use fictional organizations. Numbers in a spec are targets. Numbers in a proof of concept's sample output are results of that synthetic run, and each README says what they do not show.

## Projects

| # | Project | Domain | Pattern | What it improves | Target (illustrative) | Runnable proof |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | [Security Questionnaire Responder](projects/01-rag-security-questionnaire-responder/README.md) | Cybersecurity and compliance | RAG | Turnaround on customer security questionnaires, without risky claims | Same-day first drafts, with no claim outside the controls register | [Guardrails](projects/01-rag-security-questionnaire-responder/poc/) and a [model-in-the-loop eval](projects/01-rag-security-questionnaire-responder/eval/) |
| 2 | [Prior Authorization Packet Builder](projects/02-multi-agent-prior-authorization-builder/README.md) | Healthcare administration | Multi-agent: plan, parallel, judge, failures | Incomplete requests, and the staff time spent assembling them | Typical packet in under 15 minutes, with higher first-pass completeness | [Pipeline with a judge and 15 labelled requests](projects/02-multi-agent-prior-authorization-builder/poc/) |
| 3 | [Personal Data Removal Agent](projects/03-personal-data-removal-agent/README.md) | Consumer privacy | Browser agent: goal, navigate, done | The hours it takes to find and opt out of data-broker listings | Most found listings removed within 45 days, with no wrong-person submissions | [Agent against a local mock-broker sandbox](projects/03-personal-data-removal-agent/poc/), [live demo](https://kglatt.github.io/ai-systems-projects/) |

My payments and API work is in a separate repo: [API and Endpoints Projects](https://github.com/kglatt/api-and-endpoints-projects).

## How I'd roll these out

None of these should go from spec to full automation in one step. Each follows the same path:

1. **Measure the current process first.** Time per item, error rate and rework, so improvement is real and not assumed.
2. **Pilot with a person approving everything.** Start small, on one document type, one health plan or one set of sites.
3. **Check against the gates.** Review accuracy, unsupported claims and wrong-person or wrong-record errors before expanding.
4. **Loosen oversight only where the data supports it.** For example, fast-approve exact matches to previously approved answers, never the high-risk rows.

## Principles used in every project

1. **Rules decide, models draft.** Anything with security, health-administration, financial, compliance or privacy risk is decided by deterministic rules or a person. Models handle language, search and analysis.
2. **Humans approve irreversible actions.** Agents can read, search and draft. Sending, submitting and deleting need a person's approval.
3. **Least privilege.** Read-only by default, scoped credentials, allowlisted sources and time and step budgets.
4. **Evaluate before shipping.** Golden question sets and replays of past cases, with release gates agreed before launch.
5. **Data minimization.** Sensitive data stays out of model context, and each system collects only what its task needs.
6. **Everything is traceable.** Citations, evidence, audit logs and a clear "what the system could not determine."
7. **Outside content is data, not instructions.** Spreadsheets, documents and web pages are tested for injected instructions.

## How these were made

Drafted with AI assistance, then reviewed and edited by me. I own the scoping, the trade-offs and the guardrails.

## About me

I'm Karla Glatt, a product manager focused on payments platforms, APIs and applied AI. [LinkedIn](https://www.linkedin.com/in/karlaglatt)
