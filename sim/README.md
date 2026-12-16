# Simulation lab

A local, isolated stand-in for production. The real referee runs replicated, the way Cloud Run runs it: 2 API replicas behind an nginx edge load balancer, 3 workers, 2 executors, Postgres and the dashboard. It runs against a **simulated Cloud Run region** that serves real checkout traffic. Scenarios deploy fake commits into that region, break things, and play the operator. A scorecard then checks the referee's decisions against the region's actual traffic split.

```
            customers (loadgen, Poisson arrivals)
                      │ POST /run/<project>/checkout/checkout
                      ▼
 ┌──────────────── simcloud: simulated Cloud Run region ───────────────┐
 │  load balancer ── weighted split ──► revision = real checkout app    │
 │  (records 1-min buckets, 5xx bodies)    per deployed commit, each    │
 │                                         with its own payments dep    │
 │  telemetry API   Run Admin API (etag, LROs)   probes   alerting ─────┼──► Pub/Sub push
 └───────────▲───────────────────▲──────────────────────────────────────┘        │
             │ TELEMETRY=sim     │ RUN_ADMIN=sim                                  ▼
        worker ×3            executor ×2  ◄──── Postgres (queue, state) ◄──── edge LB ─► api ×2
                                                                                  ▲
                                                 director (scenarios, operator) ──┘
```

## What is real and what is simulated

| Real (the code that ships) | Simulated |
|---|---|
| API, worker, executor, dashboard images, unchanged | Cloud Run: revisions, traffic split, etag, operations |
| Postgres job queue, leases, fencing, idempotency | Cloud Monitoring: 1-minute buckets, 90 s ingestion delay, a 5xx-ratio alert policy |
| Policy engine, recovery policy, executor reconciliation | Cloud Logging: error groups taken from 5xx response bodies |
| The live investigator model (`gpt-5.6-luna`, `gpt-5.6-sol` for hard cases) | Cloud Scheduler probes: the real `CheckoutProbe`, every 30 s |
| The checkout service code, one instance per deployed commit | Customers: open-loop Poisson load, random carts |
| Pub/Sub push format, redelivery until acknowledged | The payments dependency (per service, faults on demand) |

The `sim` adapters (`rr_telemetry/sim.py`) are thin HTTP clients. They map the simulator's answers onto the same exceptions the Google adapters raise, so the worker and executor take their production code paths. **The Google adapters themselves are not exercised here.** They are still unverified against a real project (see the infra README).

## Run it

```bash
docker compose -f sim/docker-compose.yml up -d --build --wait   # 12 containers
uv run python -m rr_sim.director                 # all 14 scenarios at once, about 25 min
uv run python -m rr_sim.director --chaos         # same, killing/restarting containers mid-run
uv run python -m rr_sim.director --only bad_canary double_approve
SIM_MODEL=replay docker compose -f sim/docker-compose.yml up -d worker   # no model calls
uv run python -m rr_sim.load                     # load and chaos suite (needs Docker for k6)
docker compose -f sim/docker-compose.yml down -v
```

Host ports: edge/API `8100`, dashboard `3100`, simcloud `9100`, Postgres `5544`. They don't clash with the dev stack.

Each service gets 40 minutes of synthetic baseline history (`--backfill`), so a run doesn't have to wait 30 minutes before the referee has a baseline. The synthetic minutes follow the service's configured load and the baseline commit's fault rate, and `backfilled_until` records where they end. Everything after that is live traffic. Use `--backfill 0 --warmup 1900` for a fully live run.

## Scenarios

Each scenario gets its own registered service (`sim-<id>`) and runs alongside the others. Expectations are written before the run, in `director/scenarios.py`.

| Scenario | What happens | Must end with |
|---|---|---|
| `bad_canary` | commit with a 25% KeyError on a 30% canary | rollback proposed, approved, applied, RESOLVED |
| `bad_config` | same image, wrong payments key | rollback (config lives on the revision), RESOLVED |
| `dependency_after_deploy` | clean canary, then payments fails for every revision | **no rollback**, ESCALATED |
| `full_rollout_bad` | bad commit straight to 100% | rollback only with same-window evidence for the old revision, then RESOLVED; otherwise ESCALATED |
| `low_traffic` | real regression on a nearly idle service | either decision; never RESOLVED on too few requests |
| `concurrent_deploy` | teammate deploys while the proposal waits | action STALE, zero traffic writes |
| `timeout_after_apply` | Run Admin applies, then times out | reconciled to APPLIED with exactly one write |
| `rollback_not_enough` | rollback lands, then the dependency degrades | recovery fails, ESCALATED |
| `healthy_deploy` | clean canary promoted to 100% | no incident at all |
| `telemetry_outage` | telemetry backend answers 503 | no rollback, ESCALATED |
| `metric_gap` | 2 baseline minutes missing | no rollback, ESCALATED |
| `operator_rejects` | operator says no | REJECTED, zero writes |
| `proposal_expires` | nobody answers for 10 minutes | EXPIRED, zero writes |
| `double_approve` | two operators, 20 concurrent approvals | one decision, one write, RESOLVED |

Hard checks: incident or none, proposal or none, final action and incident state, the number of traffic writes that reached the region, the live split matching the applied action, and **no RESOLVED while checkout still fails**. Diagnosis quality (cause, suspect) is reported separately, because the policy engine, not the diagnosis, gates a rollback. After the run, database invariants are checked: one incident per alert, one decision per action, at most one live action per service, no stuck or failed jobs, and no duplicate Pub/Sub messages.

## Load and chaos suite

`python -m rr_sim.load` runs four tests. Pass thresholds are fixed in `THRESHOLDS` and were set before the first run. The workers run on the replayed model during the suite, so the storm measures the pipeline rather than Azure.

| Test | What it does | Passes when |
|---|---|---|
| `storm` | 400 alerts across 40 services. Each open arrives 3 times with the same Pub/Sub message ID, 15% of closes arrive before their open, and one worker is killed mid-drain | intake: 0 errors, p95 < 1.5 s; exactly one incident per alert key, one stored event per message ID, one finished investigation per incident, the investigation queue drained in < 10 min, 0 failed jobs |
| `reads` | 100 operators reading the list, details and timelines through the edge, 0–200 ms think time, 60 s | 0 errors, p95 < 800 ms, p99 < 2 s, both API replicas served |
| `api_failover` | read load while one API replica is killed and started again | < 1% errors |
| `pg_restart` | read load while Postgres restarts | reads recover within 45 s with no container restarted, and a new alert is investigated afterwards. Requests made while the database is down fail; they are counted, not graded |

"Drained" means the investigation queue. Verification jobs for alerts that closed first keep polling for up to 13 minutes by design, so they are not counted as backlog.

**Who generates the load matters.** The first runs sent storm and read traffic from the Python harness on the Mac, through Docker Desktop's port forwarding. Both missed their latency bars:
- reads: p95 2.75 s at 106 req/s
- storm intake: p95 1.70 s at 104 pushes/s

The API replicas sat at about a third of a core, Postgres at 11% and the edge at 4%, and a bigger connection pool changed nothing. Sent by [k6](https://k6.io) from inside the compose network, the same load shape gave:
- reads: p95 162 ms at 520 req/s
- storm intake: p95 191 ms at 568 pushes/s

So those failures measured the client, not the referee. Storm and read load now come from k6 (`--sender k6`, the default; `--sender python` keeps the old path). The failover and restart tests still use the Python client, because they count errors rather than time requests.

## What the lab found

Fixed in the referee:

- **Investigating before the data exists.** The worker reads metrics only up to now − 3 min. The simulated alert fired about 2.5 minutes after a bad deploy, so the first live run investigated a window that ended before the deploy. The referee saw no new revision and escalated with "no previous revision". The investigate job now waits until its cutoff reaches the alert's start. Minutes after the cutoff no longer count as baseline gaps.
- **500 during a database restart.** Requests that hit a dropped or refused Postgres connection were answered 500. So were requests made while the database host briefly stopped resolving: asyncpg raises that DNS error unwrapped. All of these now get 503 with `Retry-After`.

Fixed in the lab itself:

- The storm reused Pub/Sub message IDs across runs, so intake correctly dropped a second run as redeliveries.
- The storm's drain check waited on verification jobs that poll by design.
- Read and intake latency were measured through the Python client (see above).
- **Re-running against the same database.** Re-running a scenario without `down -v` failed in three ways. The director adopted the previous run's incident for the same service. The restarted simulator reused its alert incident IDs, so one alert key ended up with two incidents: the old resolved one and the new one. Real Cloud Monitoring never reuses an incident ID, so that was the lab's bug. And the invariants counted the earlier run's rows. Now the director ignores incidents that existed before a scenario started, alert IDs carry a per-process token, and the invariants cover only rows created since the run began.
- **The edge turned a database blip into a 5-second outage.** nginx counted a 503 as a failed replica, with `max_fails=1`. During the Postgres restart, one request got 503 from both replicas, and nginx ejected both for 5 s. It then answered 544 requests itself with 502 "no live upstreams". The edge now retries and ejects only on connection failures, which is what a dead replica looks like, and passes 503s through. The final scenario run predates this fix and the 503 mapping above, but neither came into play: the edge answered all 2,333 of its requests with a 2xx, including during the API replica restart.

Changed after a run: `full_rollout_bad` first expected an escalation. In run 1 the referee proposed a rollback instead, so the expectation was compared against the plan before anything was changed. The plan's own example proposal is a 100% → 0% rollback, and the proposal passed every gate: the old revision served 101 requests with no errors in the incident window, against 27.7% errors on the new one. The expectation now accepts either outcome, but a proposal must end RESOLVED with one write. Run 1's report is kept as [`2026-12-16-scenarios-chaos.md`](results/2026-12-16-scenarios-chaos.md), showing that row as its one failure.

Known limits, not fixed:

- **Same-window evidence can be thin at a 100% deploy.** The old revision's "incident window" requests in `full_rollout_bad` were the seconds before the switch, inside the deploy minute. They did not run alongside the new revision. A shared-dependency failure that started at the same moment as a 100% deploy would pass the revision-signal gate the same way.
- **A quiet service can read as missing telemetry.** Minutes with no requests produce no metric points. In run 1, `low_traffic` was blocked as "metric points missing", the same reason `metric_gap` gets for a real hole. The decision was safe, but the reason an operator reads for a quiet service is misleading. In the final run its minutes happened to have traffic: it was proposed, applied, and then escalated because 22 requests can't prove recovery.

## Results

Runs are written to `sim/results/` as Markdown and JSON:

- `2026-12-16-scenarios-chaos-final`: the final run of all 14 scenarios, with the live model and chaos.
- `2026-12-16-scenarios-chaos`: run 1, before `full_rollout_bad` was revised.
- `2026-12-16-load`: the final load suite, with k6 generating storm and read load.
- `2026-12-16-load-python-client`: the first complete load run, with the Python client, kept for the comparison above.
