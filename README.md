# Rollback Referee

An incident agent for Cloud Run. It is scored on when it refuses to roll back, and it won't close an incident until recovery is proven.

For one service it answers a single question: *did the new revision cause this, and is it safe to send traffic back?* A model reads the evidence and writes the diagnosis. A deterministic policy decides whether a rollback is even allowed. A human approves the exact traffic change, a separate executor applies it, and a verifier watches until errors, traffic and a synthetic checkout all agree that it worked.

[![ci](https://github.com/Tanishktewetia/rollback-referee/actions/workflows/ci.yml/badge.svg)](https://github.com/Tanishktewetia/rollback-referee/actions/workflows/ci.yml)

## Results

The 30 labelled fixtures were run end to end through the real system: intake, worker, policy, executor, verifier and sweep, on Postgres 16 with a fake clock. The agent runs on `gpt-5.6-luna`, with `gpt-5.6-sol` for hard cases. It was compared with a rule baseline that sits behind the same model port, so both go through the same policy and state machine.

| | Agent + policy | Rules + policy | Raw rule |
|---|---|---|---|
| Incident ended as labelled | **30/30** | 27/30 | 20/30 (decision only) |
| False rollbacks | **0** | 0 | 5 |
| Diagnosis correct | **25/28** | 14/28 | 14/28 |
| Abstained correctly when telemetry was missing | **5/5** | 2/5 | 2/5 |
| False recoveries | 0 | 0 | n/a |

These numbers come from [the recorded run](eval/results/2026-12-16-investigator_v2.md), which CI replays on every push. In [three repeated live runs](eval/results/2026-12-16-investigator_v2-live-x3.md):

- Every run ended 30/30 with 0 false rollbacks and 5/5 correct abstentions.
- Diagnosis landed between 24 and 26 of 28.
- Model time per investigation was p50 5.3–6.3 s and p95 13.8–16.8 s, against a 90 s budget.
- On luna, an investigation cost about $0.0011. Sol has no configured price, so the report lists those runs as unpriced rather than $0.

What the numbers mean:

- **The policy does the refusing.** Rules + policy also has 0 false rollbacks. The model's value is in the diagnosis: it is right on 25 fixtures where the rules get 14. It also knows when not to answer: missing telemetry makes the rules guess, while prompt v2 abstains.
- **Where it loses.** All three misses in the recorded run are over-abstention: `low_traffic_01`, `low_traffic_04` and `shared_dependency_02` came back `insufficient_evidence` where a cause was knowable. Across the three live runs, `low_traffic_04` abstained every time, and `low_traffic_01`, `shared_dependency_02` and `shared_dependency_03` flipped between the right cause and abstaining; none named a wrong cause. Every miss is listed in each report.
- **Not measured yet.** False recovery on real staging traffic needs the hosted deployment ([infra/](infra/)). Until then, the "0" above comes from fixtures, not production.

Prompt v1 reached 26/30, abstaining correctly on only 1 of 5 fixtures with missing telemetry ([report](eval/results/2026-12-16-investigator_v1.md)). Rule 7 in v2 fixed that ([ADR 0011](docs/decisions/0011-prompt-v2-abstains-on-gaps.md)).

## Simulation lab

Fixtures prove the decisions; the [simulation lab](sim/) asks whether the whole system holds up when it runs replicated, under load, with parts failing. It runs locally and fully isolated in Docker:
- the referee's production images, replicated: 2 API replicas behind an nginx load balancer, 3 workers and 2 executors
- a simulated Cloud Run region serving real checkout traffic, with each fake commit deployed as a real build of the checkout service
- a director that deploys bad commits, breaks dependencies, plays the operator and scores every decision against the region's actual traffic split

Latest run, on the final Phase 8 code with the live model and chaos (worker, executor and API replicas killed and restarted mid-run): **14 of 14 scenarios passed, and all 6 database invariants held** ([report](sim/results/2026-12-16-scenarios-chaos-head-rerun.md); earlier runs are listed in the [lab README](sim/README.md#results)).
- **Rolled back and proven:** bad canary, bad config, bad commit at 100%, Run Admin timing out after applying, and two operators approving 20 times at once. Each made exactly one traffic write, and the live split matched the approved change.
- **Escalated, no write:** dependency outage after a clean deploy, telemetry down, a hole in baseline metrics, a teammate deploying while the proposal waited (STALE), rejection, and expiry.
- **Refused to resolve:** a rollback that didn't fix things. The nearly idle service, which may go either way, was escalated before any proposal this time: its empty minutes read as missing telemetry, which is the known limit below.

Load suite, with thresholds fixed before the first run ([report](sim/results/2026-12-16-load.md)):
- **Alert storm.** 400 alerts became exactly 400 incidents, with 400 finished investigations. The alerts went out as 1,271 Pub/Sub pushes, each open delivered 3 times and 71 closes arriving before their open, at 568 pushes/s with p95 191 ms and 0 errors. The queue drained in 63 s with a worker killed mid-drain.
- **Operator reads.** 100 concurrent operators through the load balancer: 520 req/s, p95 162 ms, p99 258 ms, 0 errors.
- **API replica killed under load.** 0 errors in 7,087 requests.
- **Postgres restarted under load.** 24 requests were answered 503 while it was down, and reads recovered in 0.4 s with no container restarted.

A production-shaped variant gives every service Cloud Run's limits (1 CPU, 512 MB, three replicas, Postgres capped at 60 connections) and sends load from separate k6 "client machines". It passed intake under replica kills, a 40-operator approval race with one write per approval, a ramp to 1,200 reads/s (floor 1,014 reads/s error-free, then load shed with 503 rather than errors), and 30 minutes at 150 reads/s with 0 errors ([high-traffic suite](sim/README.md#high-traffic-suite-production-shaped)). Where it stands against production is in [docs/production-readiness.md](docs/production-readiness.md).

The lab found and fixed three problems in the referee:
- the worker investigated before its metrics window covered the alert
- a database outage was answered 500 instead of 503
- the database host briefly not resolving during a restart was also answered 500

It also found problems in its own harness, including a load client that measured itself rather than the API. All of these are listed in the [lab's README](sim/README.md#what-the-lab-found).

What the lab does not prove:
- **The Google adapters.** The sim adapters stand in for Cloud Monitoring, Logging and Run Admin, so the Google adapters are still unverified against a real project.
- **Real scale.** Throughput numbers come from one laptop, with the workers on the replayed model during the load suite.
- **Two known policy limits.** They are written up as [known limits](sim/README.md#what-the-lab-found): thin same-window evidence at a 100% deploy, and a quiet service being reported as missing telemetry.

## How it works

```mermaid
flowchart LR
  A[Cloud Monitoring alert] -->|Pub/Sub push, OIDC| API
  API -->|one transaction:<br/>incident + job| PG[(Postgres<br/>state + job queue)]
  PG --> W[Worker]
  W -->|collect evidence,<br/>compute features| W
  W -->|evidence rows only| M[Model<br/>luna / sol]
  M -->|report citing evidence IDs| W
  W -->|validate, then<br/>deterministic policy| PG
  PG --> D[Dashboard]
  D -->|approve: proposal hash<br/>+ expected version| API
  API --> PG
  PG --> X[Executor<br/>only SA allowed to<br/>change traffic]
  X -->|etag-checked<br/>traffic update| CR[Cloud Run]
  PG --> V[Verifier]
  V -->|3 clean windows +<br/>traffic + probe streak| PG
```

- **Intake.** Alerts are deduplicated into incidents and jobs inside one Postgres transaction, so three duplicate alerts become one incident and one job. A close that arrives before its open is still handled.
- **Investigation.** Code collects per-revision metrics, error groups, revision history, probe results and the runbook, and stores each as an evidence row with a stable ID (`ev-revision_metrics-3`). The model sees only those rows. It must return at least two hypotheses, every evidence ID it cites must exist, and every number it states must appear in the rows it cites. It gets one repair attempt; after that a deterministic report takes its place.
- **Policy.** A pure function with 100% branch coverage. The model can recommend a rollback, but it can never make one eligible.
- **Approval.** An operator approves the literal traffic change, bound to a proposal hash and an expected version. Proposals expire after 10 minutes, and one that goes stale is refused with a 409 that gives the reason.
- **Execution.** The change is applied only if the service etag still matches. A timeout leaves the action `UNKNOWN` and triggers a reconcile; it never triggers a blind retry ([ADR 0008](docs/decisions/0008-executor-never-retries-blindly.md)).
- **Verification.** The incident resolves only when the last 3 one-minute windows are each under 1% 5xx, those windows hold at least 100 requests, and 3 synthetic checkouts pass in a row, all measured after the change. A window counts only once a second read a minute later returns the same counts, because a late 5xx point looks just like a clean minute. Low traffic and missing telemetry escalate; neither counts as a pass ([ADR 0009](docs/decisions/0009-recovery-needs-three-signals.md)).

## Dashboard

React 19, Vite, Tailwind and TanStack Query, dark theme. It polls every 5 s while an incident is active and has four screens:

1. **Incidents.** State, service, symptom, opened time and last change, with filters (active, needs approval, escalated, resolved).
2. **Incident detail.** The diagnosis, with evidence in three columns: Supports, Contradicts and Missing. Every evidence ID opens the raw row the model saw, with a per-minute chart where the row has one. Below that are the 5xx rate by revision and the verification windows.
3. **Approval panel.** The literal traffic change, the target revision's probe history, the expiry countdown, the recovery criteria, and Approve/Reject. Approve takes a second confirmation. When the policy blocks a rollback, its reasons replace the buttons.
4. **Timeline.** Alert, investigation, policy, decision, execution and each verification window, with UTC timestamps and the raw audit details.

Locally you sign in through a dev-only route that issues a short-lived token. The route doesn't exist unless `AUTH_MODE=dev` and `APP_ENV` is local or test, and settings refuse `AUTH_MODE=dev` in staging and production. There, operators sign in with Google through Supabase.

## Run it locally

You need Docker, [uv](https://docs.astral.sh/uv/) and Node 22+.

```bash
make install        # Python workspace + dashboard dependencies
make up             # Postgres, API, worker, executor, dashboard, demo checkout + payments
make replay FIXTURE=revision_regression_01    # fire a recorded incident at the stack
open http://localhost:3000                    # the dashboard; sign in with the dev form
```

For dashboard work, `npm --prefix apps/dashboard run dev` serves it with hot reload on :5173. Replay mode needs no model credentials. To run the agent live, copy `.env.example` to `.env`, fill in the Azure OpenAI values, and set `MODEL=azure_openai`.

```bash
make check                          # ruff, mypy, pytest (unit + Postgres integration)
make eval                           # all 30 fixtures end to end, replayed, with the gates
make eval MODEL=azure_openai ARGS="--runs 3 --report out.md --json out.json"
npm --prefix apps/dashboard test    # dashboard component tests
make e2e                            # browser tests (Playwright) against `make up`
make sim-up && make sim             # the simulation lab: 14 scenarios, about 25 min
```

## Repository

```
apps/api          FastAPI: alert intake, operator routes, internal job + sweep endpoints
apps/worker       investigation, policy, verification, proposal expiry
apps/executor     the only code that changes traffic; reconciles timeouts
apps/dashboard    React operator UI
packages/domain   pure logic: state machines, policy, recovery policy, proposal hashing
packages/db       models, repositories, the Postgres job queue and job runner
packages/telemetry  Cloud Monitoring / Logging / Run adapters and the fixture replayer
eval              end-to-end harness, rule baseline, scoring, reports
sim               simulation lab: simulated Cloud Run region, scenario director, load suite
fixtures          30 labelled incidents in 6 families, with recorded model outputs
services          demo checkout service and payments stub
infra             Terraform for hosted staging (Cloud Run, Pub/Sub, Tasks, Scheduler, WIF)
docs/decisions    why things are the way they are
```

## Production notes

- **Least privilege.** Each Cloud Run service has its own service account. Only the executor's can change traffic, and only on the checkout service. Internal routes accept only Google-signed OIDC tokens. Every table has row-level security and the Supabase API roles hold no grants, so the public anon key can't read or write the referee's data through Supabase's Data API.
- **No polling in production.** Postgres is the queue, with `SKIP LOCKED`, leases and fencing tokens. Cloud Tasks carries only "run job X now", and a scheduled sweep reclaims anything that was dropped ([ADR 0007](docs/decisions/0007-postgres-is-the-queue.md)).
- **Connection budget.** Each service's worst case (instances × pool + overflow) is set in Terraform, and `terraform plan` refuses a configuration that could exceed the database's connection budget.
- **Ambiguous writes are never guessed.** A lost or 5xx reply to a traffic change, or a crash mid-write, makes the action UNKNOWN until Run Admin shows what happened. If it can't tell for 10 minutes, a human is told and the executor stops writing ([ADR 0013](docs/decisions/0013-interrupted-writes-become-unknown.md)).
- **Everything is audited.** Each transition writes an audit event with the actor, and approvals and rejections record the operator's reason.
- **Deploys.** CI lints, type-checks, runs the tests and the replayed eval, builds the images and validates Terraform. `deploy.yml` ships to staging through Workload Identity Federation once the GCP variables are set.

## Stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async) with asyncpg, Alembic and Postgres 16. Models are reached through the OpenAI SDK's Responses API on Azure AI Foundry ([ADR 0006](docs/decisions/0006-azure-openai-luna-and-sol.md)). Hosting uses Cloud Run, Pub/Sub, Cloud Tasks and Cloud Scheduler, deployed with Terraform. The dashboard uses React, Vite, Tailwind and TanStack Query. CI runs on GitHub Actions.

Deliberately not used: LangGraph, multiple agents, a vector database, Redis, Kafka, Kubernetes.
