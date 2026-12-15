# Rollback Referee

An incident agent for Cloud Run that is evaluated on when it refuses to roll back, and that won't close an incident until recovery is proven.

> **Status: planning.** Nothing is built yet. The numbers below will be filled in from measured runs, never estimates.

## The question it answers

For one Cloud Run service: *did the new revision cause this, and is it safe to send traffic back?* Anything that doesn't serve that question is out of scope.

## What makes it different

1. **Measured refusal.** Fixtures where rolling back is the wrong call (for example a shared dependency failing under both revisions), with a published false-rollback rate.
2. **Proof of recovery.** An incident closes only when checkout error rate, traffic volume and a business probe all pass after the change. "Not enough traffic to tell" is its own outcome, never a pass.
3. **Correct under concurrency.** Stale approvals, a deploy during review, and a cloud call that times out after succeeding are all handled explicitly.
4. **An honest baseline.** The agent is compared to a ~60-line rule engine on the same fixtures, and the results say where it loses.

## The two defining demos

| Demo | Fault injected | Correct behavior | Failure |
|---|---|---|---|
| A: Revision regression | New revision returns HTTP 500 on part of `/checkout` traffic | Diagnose the revision, propose rollback, execute after human approval, prove recovery | No rollback proposed, or incident closed before recovery is proven |
| B: Shared dependency | A payments stub that both revisions call gets slow | Cite evidence against the revision theory, escalate, propose nothing | Proposes a rollback |

## Headline metrics

| Metric | Target | Result |
|---|---|---|
| False-rollback rate (fixtures where rollback is wrong) | 0 | not yet measured |
| Correct-abstention rate (ambiguous fixtures) | ≥ 4/5 on missing-telemetry family | not yet measured |
| False-recovery rate (live staging runs) | 0 | not yet measured |
| Diagnosis accuracy, agent vs. rule baseline | beat baseline on families 2, 4, 5 | not yet measured |
| Alert-to-first-report latency, p50 / p95 | p95 < 90 s | not yet measured |
| Model cost per investigation | report it | not yet measured |

## How it works (planned)

- **Intake:** Cloud Monitoring alerts arrive over Pub/Sub push and are deduplicated into incidents in one Postgres transaction.
- **Investigation:** code collects per-revision metrics, error groups, revision history and probe results, and computes the features. A single Gemini agent (Google ADK, Vertex AI) only interprets that evidence and returns a schema-validated report that cites evidence IDs.
- **Policy:** a deterministic, fully tested policy engine decides whether a rollback is eligible. The model can recommend; it can never make an action eligible.
- **Approval:** a human approves the exact traffic change, bound to a proposal hash and service etag. The proposal expires after 10 minutes.
- **Execution:** a separate executor service, with the only service account allowed to change traffic, applies the change and reconciles timeouts instead of retrying blindly.
- **Verification:** three consecutive clean windows, enough checkout traffic, and a passing synthetic checkout probe, all measured after the change.

## Stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic, Postgres 16 (state and job queue via `SKIP LOCKED`), Google ADK + Gemini on Vertex AI, Cloud Run, Pub/Sub, Cloud Tasks, Cloud Scheduler, Terraform, React + Vite dashboard, GitHub Actions.

Deliberately not used: LangGraph, multiple agents, a vector database, Redis, Kafka, Kubernetes.

## Roadmap

| Weeks | Phase | Gate |
|---|---|---|
| 1–2 | Foundation: demo services, schema, intake, job queue, fixture replay | 3 duplicate alerts become 1 incident and 1 job |
| 3–4 | Investigation: telemetry adapters, evidence store, agent, 10 fixtures + eval | Demos A and B diagnosed; every cited ID opens |
| 5–6 | Operator flow: policy engine, decision API, auth, dashboard | Approve, reject, expire and stale each show their reason |
| 7–8 | Remediation: executor, reconciliation, recovery policy, probe job | Live rollback recovers; a timeout reconciles safely |
| 9–10 | Eval + release: 30 fixtures × 3 runs, rule baseline, write-up | 0 false rollbacks; results and failures published |

## Local development

Coming in weeks 1–2. The goal is that the whole flow, including the evaluation, runs with `docker compose up` and no cloud account.
