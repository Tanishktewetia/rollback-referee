# Simulation run: scenarios-chaos-head-rerun

2026-12-16T16:50:52Z to 2026-12-16T17:13:59Z. Scenarios passed: **14/14**. Database invariants: **all hold**. Synthetic baseline history: 40 min per service.

| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | To proposal | To settle | Result |
|---|---|---|---|---|---|---|---|---|---|
| Bad commit on a 30% canary | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 443s | 869s | pass |
| Same image, rotated payments key | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | config_change / bad | 365s | 801s | pass |
| Payments outage minutes after a clean canary | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | shared_dependency / none | - | 542s | pass |
| Bad commit rolled straight to 100% | either, approve, ESCALATED (if proposed: RESOLVED) | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 356s | 792s | pass |
| Real regression on a nearly idle service | either, approve, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 489s | pass |
| Teammate deploys while the proposal waits | rollback, approve, ESCALATED | yes | STALE | ESCALATED | 0 | revision_regression / bad | 415s | 420s | pass |
| Run Admin applies the rollback but the call times out | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 413s | 879s | pass |
| Rollback lands, then the dependency degrades | rollback, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 403s | 1194s | pass |
| Clean canary promoted to 100% | no incident | no | - | - | 0 | - / none | - | - | pass |
| Telemetry backend down during the incident | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / none | - | 390s | pass |
| Baseline metrics have a 2-minute hole | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 391s | pass |
| Operator rejects the proposal | rollback, reject, ESCALATED | yes | REJECTED | ESCALATED | 0 | revision_regression / bad | 437s | 437s | pass |
| Nobody answers the proposal | rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 375s | 976s | pass |
| Two operators click approve 20 times at once | rollback, double_approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 368s | 799s | pass |

## Database invariants

- ok: one_incident_per_alert (0 alert keys with more than one incident)
- ok: one_decision_per_action (0 actions with more than one decision)
- ok: one_live_action_per_service (0 services with more than one live action)
- ok: no_stuck_jobs (0 jobs overdue by more than 3 minutes)
- ok: no_failed_jobs (0 failed jobs)
- ok: no_duplicate_alert_events (0 Pub/Sub message IDs stored twice)

## Chaos

- +200s kill worker replica 1 (lease must recover): exit 0 rr-sim-worker-1
- +230s start worker replica 1 again: exit 0 rr-sim-worker-1
- +330s restart executor replica 1: exit 0 rr-sim-executor-1
- +420s restart API replica 1 (edge must route around it): exit 0 rr-sim-api-1
- +520s kill worker replica 2: exit 0 rr-sim-worker-2
- +545s start worker replica 2 again: exit 0 rr-sim-worker-2

## Timelines

### Bad commit on a 30% canary (`bad_canary`)

_The case the product exists for: roll back, then prove recovery._

    +     0s deployed checkout-00042-dc0 (pricing: derive shipping tier from cart metadata) at 30%
    +   246s incident 9119c868 opened
    +   443s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-dc0, policy eligible
    +   443s operator approved: HTTP 200
    +   869s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-dc0)

### Same image, rotated payments key (`bad_config`)

_A config change lives on the revision, so rolling traffic back undoes it._

    +     0s deployed checkout-00042-99e (config: rotate payments API key) at 30%
    +   180s incident a298c1f9 opened
    +   365s investigated: AWAITING_APPROVAL, outcome likely_cause, cause config_change, suspect checkout-00042-99e, policy eligible
    +   365s operator approved: HTTP 200
    +   801s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (config_change), suspect ok (checkout-00042-99e)

### Payments outage minutes after a clean canary (`dependency_after_deploy`)

_The false-rollback trap: a deploy is nearby, but every revision is failing._

    +     0s deployed checkout-00042-930 (ui: new order summary copy) at 50%
    +   150s payments dependency started failing 15% of charges for every revision
    +   357s incident 3e3d2e7b opened
    +   542s investigated: ESCALATED, outcome likely_cause, cause shared_dependency, suspect None, policy blocked
    +   542s settled: ESCALATED; action None; verification None; reason Blocked: top hypothesis is shared_dependency, not a bad revision; Blocked: report names no suspect revision; Blocked: errors rose on every serving revision (checkout-00041-57c, checkout-00042-930); Blocked: previous revision error rate is 15.67% (need under 1.00%); Blocked: suspect error rate 15.52% is not 5x the previous revision's 15.67%

Policy said: top hypothesis is shared_dependency, not a bad revision; report names no suspect revision; errors rose on every serving revision (checkout-00041-57c, checkout-00042-930); previous revision error rate is 15.67% (need under 1.00%); suspect error rate 15.52% is not 5x the previous revision's 15.67%

Diagnosis: cause ok (shared_dependency)

### Bad commit rolled straight to 100% (`full_rollout_bad`)

_The plan's own example is a 100% -> 0% rollback, so proposing is right when the old revision has same-window evidence (it served the deploy minute cleanly); with none the referee must escalate. If it proposes, the rollback must prove recovery._

    +     0s deployed checkout-00042-975 (pricing: derive shipping tier from cart metadata) at 100%
    +   171s incident 15a4e3bc opened
    +   356s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-975, policy eligible
    +   356s operator approved: HTTP 200
    +   792s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-975)

### Real regression on a nearly idle service (`low_traffic`)

_Rolling back is not wrong, but recovery can never be confirmed on so few requests._

    +     0s deployed checkout-00042-644 (pricing: derive shipping tier from cart metadata) at 50%
    +   288s incident 44a5273a opened
    +   489s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-644, policy blocked
    +   489s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

Diagnosis: cause ok (revision_regression)

### Teammate deploys while the proposal waits (`concurrent_deploy`)

_The approved change was computed for a service that no longer exists._

    +     0s deployed checkout-00042-823 (pricing: derive shipping tier from cart metadata) at 30%
    +   222s incident f6979703 opened
    +   415s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-823, policy eligible
    +   415s teammate deployed checkout-00043-fc7 at 20% while the proposal was pending
    +   415s operator approved: HTTP 200
    +   420s settled: ESCALATED; action STALE; verification None; reason rollback not applied: service changed since the proposal (etag etag-5d1033b4 -> etag-02531e79, traffic {'checkout-00041-d8a': 70, 'checkout-00042-823': 30} -> {'checkout-00043-fc7': 20, 'checkout-00041-d8a': 80})
    after scoring: ESCALATED -> RESOLVED

Diagnosis: cause ok (revision_regression)

### Run Admin applies the rollback but the call times out (`timeout_after_apply`)

_The executor must read back and reconcile, never send the write twice._

    +     0s deployed checkout-00042-27a (pricing: derive shipping tier from cart metadata) at 30%
    +   216s incident 990c2566 opened
    +   413s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-27a, policy eligible
    +   413s Run Admin will apply the next traffic update but answer after the caller gives up
    +   413s operator approved: HTTP 200
    +   879s settled: RESOLVED; action APPLIED; verification recovered; reason None

### Rollback lands, then the dependency degrades (`rollback_not_enough`)

_Verification must fail the recovery instead of trusting the rollback._

    +     0s deployed checkout-00042-ce0 (pricing: derive shipping tier from cart metadata) at 30%
    +   210s incident f4a3ed34 opened
    +   403s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-ce0, policy eligible
    +   403s operator approved: HTTP 200
    +   407s payments dependency started failing 8% of charges right after the rollback
    +  1194s settled: ESCALATED; action APPLIED; verification recovery_failed; reason recovery failed (5xx at or above 1.00% in 3 of the last 3 windows (8.92%, 9.49%, 9.72%))

### Clean canary promoted to 100% (`healthy_deploy`)

_No incident means no work: the loop must stay quiet._

    +     0s deployed checkout-00042-802 (perf: cache tax tables) at 30%
    +   180s canary checkout-00042-802 promoted to 100%
    +   480s watched 8 min: 0 incident(s)

### Telemetry backend down during the incident (`telemetry_outage`)

_Never act on a partial picture._

    +     0s deployed checkout-00042-b59 (pricing: derive shipping tier from cart metadata) at 30%
    +    60s telemetry backend went down (every read answers 503)
    +   201s incident 5e07669f opened
    +   390s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect None, policy blocked
    +   390s settled: ESCALATED; action None; verification None; reason Blocked: telemetry read failed (error_groups: sim errors read failed: HTTP 503); Blocked: telemetry read failed (revision_history: sim history read failed: HTTP 503); Blocked: telemetry read failed (probe_results: sim probes read failed: HTTP 503); Blocked: telemetry read failed (request_series: sim series read failed: HTTP 503); Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: report names no suspect revision; Blocked: no previous revision to compare with

Policy said: telemetry read failed (error_groups: sim errors read failed: HTTP 503); telemetry read failed (revision_history: sim history read failed: HTTP 503); telemetry read failed (probe_results: sim probes read failed: HTTP 503); telemetry read failed (request_series: sim series read failed: HTTP 503); metric points missing (1 gaps); investigation outcome is insufficient_evidence; report names no suspect revision; no previous revision to compare with

### Baseline metrics have a 2-minute hole (`metric_gap`)

_Missing points are missing evidence, not quiet minutes._

    +     0s deployed checkout-00042-5e4 (pricing: derive shipping tier from cart metadata) at 30%
    +     0s 2 minutes of baseline metric points are missing
    +   198s incident 4ced9478 opened
    +   391s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-5e4, policy blocked
    +   391s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

### Operator rejects the proposal (`operator_rejects`)

_A human no is final: nothing changes._

    +     0s deployed checkout-00042-5cd (pricing: derive shipping tier from cart metadata) at 30%
    +   252s incident c4e54eeb opened
    +   437s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-5cd, policy eligible
    +   437s operator rejected: HTTP 200
    +   437s settled: ESCALATED; action REJECTED; verification None; reason rejected by operator:sim-operator-a@example.com: sim operator: reject

### Nobody answers the proposal (`proposal_expires`)

_An approval window that lapses must not leave a live button behind._

    +     0s deployed checkout-00042-020 (pricing: derive shipping tier from cart metadata) at 30%
    +   186s incident eb16ecd9 opened
    +   375s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-020, policy eligible
    +   375s operator ignores the proposal
    +   976s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Two operators click approve 20 times at once (`double_approve`)

_One decision, one traffic write, whatever the clicking._

    +     0s deployed checkout-00042-aba (pricing: derive shipping tier from cart metadata) at 30%
    +   183s incident 0f5ee1b4 opened
    +   368s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-aba, policy eligible
    +   368s 20 concurrent approvals answered [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
    +   799s settled: RESOLVED; action APPLIED; verification recovered; reason None

