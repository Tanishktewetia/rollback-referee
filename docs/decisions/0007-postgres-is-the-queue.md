# 0007: Postgres is the job queue; Cloud Tasks only wakes a service up

**Context.** Investigations, executions, reconciliations and verification ticks must run
exactly once in effect, survive a crashed instance, and never run twice at the same
time for one incident. Cloud Run scales to zero, so nothing can poll in production.

**Decision.**
- Jobs are rows in `jobs`: claimed with `FOR UPDATE SKIP LOCKED`, leased, and fenced by
  a token that every write checks, so a worker whose lease expired can't commit.
  `dedup_key` is unique, which makes "enqueue" idempotent.
- Locally the services poll. In Cloud Run (`JOB_DISPATCH=cloud_tasks`) the API creates
  a Cloud Task that says only "run job `<id>` now", named `<job>-<next_run_at>` so a
  repeat creates nothing.
- `/internal/sweep`, every minute from Cloud Scheduler, is the safety net: it reclaims
  expired leases, expires overdue proposals, queues reconciliation for UNKNOWN actions,
  and dispatches every due job. A lost task costs at most a minute.

**Alternatives rejected.** Pub/Sub or Cloud Tasks as the source of truth: their retries
can't be fenced against the database state they act on, and "what is pending?" becomes
a question for two systems. Celery or Redis: one more stateful service to run and pay
for, for a few jobs a minute.

**Consequences.** One transaction holds the state change and the next job, so they
can't diverge. Throughput is bounded by Postgres, which is far above what one service's
incidents need.
