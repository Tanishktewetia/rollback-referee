# Production readiness

**Verdict: ready for a staging deployment, not for production.** Everything that can
be proven without a cloud account has been: by tests, by the replayed eval, by a
replicated Docker lab with a simulated Cloud Run region, and by mocked-provider
Terraform tests. What's left can only be proven against a real GCP project, and that
needs a billable project, credentials and an explicit go-ahead.

## What is proven, and how

| Area | Evidence | Where |
|---|---|---|
| Decisions | Replay eval over 30 fixtures: 30/30 outcomes, 0 false rollbacks, diagnosis 25/28 | [eval/results](../eval/results) |
| Safety rules | Policy and recovery are pure functions at 100% branch coverage | `tests/domain` |
| Whole system, replicated, with chaos | 14/14 decision scenarios on the final Phase 8 code with the live model, replicas killed mid-run, all 6 database invariants held. The run before it was 13/14, from a harness bug that has since been fixed. Dashboard e2e 5/5 on a fresh stack | [scenarios-chaos-head-rerun](../sim/results/2026-12-16-scenarios-chaos-head-rerun.md) |
| Interrupted writes | Executor killed right after its write: one write, APPLIED after reconciling. Injected 500 before the write: one retry, one write | [ADR 0013](decisions/0013-interrupted-writes-become-unknown.md) |
| Duplicate and racing input | 1,000 alert keys became 1,000 incidents under replica kills. 40 operators raced 12 proposals with 4,803 decision requests: one decision each, one write per approval | [race](../sim/results/2026-12-16-codex-race.md), [phase8-final](../sim/results/2026-12-16-phase8-final.md) |
| Load on Cloud Run's shape | 3 replicas each at 1 CPU / 512 MB, Postgres at 60 connections, load from separate k6 machines. Phase 8 code through DB #2 with production defaults: 30 min at 150 reads/s with 0 errors, 0 drops, no restarts and memory under the 25% growth limit. A ramp with the lab-only read limiter on held 1,014 reads/s error-free, then shed the excess with 503. Production doesn't enable that limiter, so this shows the limiter working, not production capacity | [phase8-final](../sim/results/2026-12-16-phase8-final.md), [perf-full](../sim/results/2026-12-16-codex-perf-full.md) |
| Infrastructure boundary | `terraform test` with a mocked Google provider (least privilege, private worker and executor, OIDC, dead-lettering, budget, connection budget), and a Trivy scan with 0 findings | `infra/tests` |

## What is not proven

These need a real project. Each one is a staging gate, not a guess:

1. **The Google adapters against real APIs.** Cloud Monitoring, Cloud Logging and the
   Run Admin API are tested only against mocks and the simulator. Run the
   `@pytest.mark.live` tests against staging.
2. **Identity between services.** OIDC from Pub/Sub, Cloud Tasks and Cloud Scheduler to
   the private worker and executor, and Supabase JWTs at the API.
3. **Database limits.** Every service's worst case must fit the database's connection
   budget (checked by `terraform test`). Use a direct connection or Supabase's *session*
   pooler. The transaction pooler (port 6543) breaks asyncpg's prepared statements.
   Every session sends its statement, lock and idle-in-transaction timeouts as startup
   parameters. Confirm the chosen connection accepts them; if a pooler rejects them, set
   them on the role instead (`ALTER ROLE ... SET statement_timeout = '30s'`).
4. **Real latency.** Model latency and quota with Azure OpenAI, telemetry ingestion
   delay, and cold starts with `min_instance_count = 0`.
5. **Recovery on live traffic.** One deliberate bad canary on a staging checkout service,
   rolled back by the referee and verified by real probes.
6. **Operations.** Backup and restore of Postgres, alerting on the referee itself (dead
   letters, stuck UNKNOWN actions, failed jobs), the release and rollback process for the
   referee, and a security review of the data the model sees.

## Known limits that stay open

- Thin same-window evidence at a 100% deploy, and a quiet service reported as missing
  telemetry ([lab README](../sim/README.md#what-the-lab-found)).
- The lab's throughput numbers come from one shared laptop. They show the relative
  effect of changes, not production capacity.
- An automated review produced 255 edge-case leads; [the register](edge-cases.md) tracks
  each one. Every critical and high lead is fixed, holds or is a documented limit, except
  EC-POL-019 (a 5xx point that arrives late reads as zero errors). 64 medium and low leads
  are open and 22 are unchecked.

## Path to production

1. Create the staging project and billing account, then `terraform apply` with the
   variables in [infra/README.md](../infra/README.md).
2. Pass the six staging gates above, and record each result in `sim/results/`.
3. Run the lab's soak and race scenarios against staging at the expected traffic.
4. Only then add a production workspace, with its own project, budget and on-call.
