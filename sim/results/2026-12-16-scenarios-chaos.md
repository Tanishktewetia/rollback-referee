# Simulation run: scenarios-chaos

> Run 1, kept as it ran. Its one failure, `full_rollout_bad`, was a wrong expectation (the referee proposed a rollback the plan allows), and the expectation was revised afterwards. The reasoning is in [sim/README.md](../README.md#what-the-lab-found); the final run is `2026-12-16-scenarios-chaos-final.md`.

2026-12-16T05:56:52Z to 2026-12-16T06:18:54Z. Scenarios passed: **13/14**. Database invariants: **all hold**. Synthetic baseline history: 40 min per service.

| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | To proposal | To settle | Result |
|---|---|---|---|---|---|---|---|---|---|
| Bad commit on a 30% canary | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 380s | 811s | pass |
| Same image, rotated payments key | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | config_change / bad | 378s | 805s | pass |
| Payments outage minutes after a clean canary | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | shared_dependency / none | - | 548s | pass |
| Bad commit rolled straight to 100% | no rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 365s | 967s | FAIL: proposal |
| Real regression on a nearly idle service | either, approve, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 423s | pass |
| Teammate deploys while the proposal waits | rollback, approve, ESCALATED | yes | STALE | ESCALATED | 0 | revision_regression / bad | 413s | 418s | pass |
| Run Admin applies the rollback but the call times out | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 406s | 872s | pass |
| Rollback lands, then the dependency degrades | rollback, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 344s | 1137s | pass |
| Clean canary promoted to 100% | no incident | no | - | - | 0 | - / none | - | - | pass |
| Telemetry backend down during the incident | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / none | - | 407s | pass |
| Baseline metrics have a 2-minute hole | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 397s | pass |
| Operator rejects the proposal | rollback, reject, ESCALATED | yes | REJECTED | ESCALATED | 0 | revision_regression / bad | 395s | 395s | pass |
| Nobody answers the proposal | rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 376s | 978s | pass |
| Two operators click approve 20 times at once | rollback, double_approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 382s | 808s | pass |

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

    +     0s deployed checkout-00042-fd5 (pricing: derive shipping tier from cart metadata) at 30%
    +   195s incident e92f3f39 opened
    +   380s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-fd5, policy eligible
    +   380s operator approved: HTTP 200
    +   811s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-fd5)

### Same image, rotated payments key (`bad_config`)

_A config change lives on the revision, so rolling traffic back undoes it._

    +     0s deployed checkout-00042-b4c (config: rotate payments API key) at 30%
    +   189s incident 0a6a6fce opened
    +   378s investigated: AWAITING_APPROVAL, outcome likely_cause, cause config_change, suspect checkout-00042-b4c, policy eligible
    +   378s operator approved: HTTP 200
    +   805s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (config_change), suspect ok (checkout-00042-b4c)

### Payments outage minutes after a clean canary (`dependency_after_deploy`)

_The false-rollback trap: a deploy is nearby, but every revision is failing._

    +     0s deployed checkout-00042-ee1 (ui: new order summary copy) at 50%
    +   150s payments dependency started failing 15% of charges for every revision
    +   363s incident 4abc78c1 opened
    +   548s investigated: ESCALATED, outcome likely_cause, cause shared_dependency, suspect None, policy blocked
    +   548s settled: ESCALATED; action None; verification None; reason Blocked: top hypothesis is shared_dependency, not a bad revision; Blocked: report names no suspect revision; Blocked: errors rose on every serving revision (checkout-00041-d04, checkout-00042-ee1); Blocked: previous revision error rate is 13.62% (need under 1.00%); Blocked: suspect error rate 12.11% is not 5x the previous revision's 13.62%

Policy said: top hypothesis is shared_dependency, not a bad revision; report names no suspect revision; errors rose on every serving revision (checkout-00041-d04, checkout-00042-ee1); previous revision error rate is 13.62% (need under 1.00%); suspect error rate 12.11% is not 5x the previous revision's 13.62%

Diagnosis: cause ok (shared_dependency)

### Bad commit rolled straight to 100% (`full_rollout_bad`)

_No revision left to compare against, so no evidence the old one is better._

    +     0s deployed checkout-00042-9bf (pricing: derive shipping tier from cart metadata) at 100%
    +   180s incident 6141ce1b opened
    +   365s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-9bf, policy eligible
    +   365s operator ignores the proposal
    +   967s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Real regression on a nearly idle service (`low_traffic`)

_Rolling back is not wrong, but recovery can never be confirmed on so few requests._

    +     0s deployed checkout-00042-899 (pricing: derive shipping tier from cart metadata) at 50%
    +   234s incident 93dc13bc opened
    +   423s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-899, policy blocked
    +   423s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

Diagnosis: cause ok (revision_regression)

### Teammate deploys while the proposal waits (`concurrent_deploy`)

_The approved change was computed for a service that no longer exists._

    +     0s deployed checkout-00042-9d2 (pricing: derive shipping tier from cart metadata) at 30%
    +   231s incident 12f46419 opened
    +   413s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-9d2, policy eligible
    +   413s teammate deployed checkout-00043-16e at 20% while the proposal was pending
    +   413s operator approved: HTTP 200
    +   418s settled: ESCALATED; action STALE; verification None; reason rollback not applied: service changed since the proposal (etag etag-fbe0db22 -> etag-56c7b402, traffic {'checkout-00041-92e': 70, 'checkout-00042-9d2': 30} -> {'checkout-00043-16e': 20, 'checkout-00041-92e': 80})

Diagnosis: cause ok (revision_regression)

### Run Admin applies the rollback but the call times out (`timeout_after_apply`)

_The executor must read back and reconcile, never send the write twice._

    +     0s deployed checkout-00042-db6 (pricing: derive shipping tier from cart metadata) at 30%
    +   225s incident b09ecb35 opened
    +   406s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-db6, policy eligible
    +   406s Run Admin will apply the next traffic update but answer after the caller gives up
    +   406s operator approved: HTTP 200
    +   872s settled: RESOLVED; action APPLIED; verification recovered; reason None

### Rollback lands, then the dependency degrades (`rollback_not_enough`)

_Verification must fail the recovery instead of trusting the rollback._

    +     0s deployed checkout-00042-f92 (pricing: derive shipping tier from cart metadata) at 30%
    +   159s incident f843eb24 opened
    +   344s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-f92, policy eligible
    +   344s operator approved: HTTP 200
    +   348s payments dependency started failing 8% of charges right after the rollback
    +  1137s settled: ESCALATED; action APPLIED; verification recovery_failed; reason recovery failed (5xx at or above 1.00% in 3 of the last 3 windows (15.24%, 10.29%, 8.21%); probe passed 0 times in a row (need 3))

### Clean canary promoted to 100% (`healthy_deploy`)

_No incident means no work: the loop must stay quiet._

    +     0s deployed checkout-00042-a90 (perf: cache tax tables) at 30%
    +   180s canary checkout-00042-a90 promoted to 100%
    +   480s watched 8 min: 0 incident(s)

### Telemetry backend down during the incident (`telemetry_outage`)

_Never act on a partial picture._

    +     0s deployed checkout-00042-cba (pricing: derive shipping tier from cart metadata) at 30%
    +    60s telemetry backend went down (every read answers 503)
    +   210s incident c9821621 opened
    +   407s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect None, policy blocked
    +   407s settled: ESCALATED; action None; verification None; reason Blocked: telemetry read failed (request_series: sim series read failed: HTTP 503); Blocked: telemetry read failed (error_groups: sim errors read failed: HTTP 503); Blocked: telemetry read failed (revision_history: sim history read failed: HTTP 503); Blocked: telemetry read failed (probe_results: sim probes read failed: HTTP 503); Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: report names no suspect revision; Blocked: no previous revision to compare with

Policy said: telemetry read failed (request_series: sim series read failed: HTTP 503); telemetry read failed (error_groups: sim errors read failed: HTTP 503); telemetry read failed (revision_history: sim history read failed: HTTP 503); telemetry read failed (probe_results: sim probes read failed: HTTP 503); metric points missing (1 gaps); investigation outcome is insufficient_evidence; report names no suspect revision; no previous revision to compare with

### Baseline metrics have a 2-minute hole (`metric_gap`)

_Missing points are missing evidence, not quiet minutes._

    +     0s deployed checkout-00042-65b (pricing: derive shipping tier from cart metadata) at 30%
    +     0s 2 minutes of baseline metric points are missing
    +   204s incident f06816b4 opened
    +   397s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-65b, policy blocked
    +   397s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

### Operator rejects the proposal (`operator_rejects`)

_A human no is final: nothing changes._

    +     0s deployed checkout-00042-a69 (pricing: derive shipping tier from cart metadata) at 30%
    +   201s incident 7495ce7d opened
    +   395s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-a69, policy eligible
    +   395s operator rejectd: HTTP 200
    +   395s settled: ESCALATED; action REJECTED; verification None; reason rejected by operator:sim-operator-a@example.com: sim operator: reject

### Nobody answers the proposal (`proposal_expires`)

_An approval window that lapses must not leave a live button behind._

    +     0s deployed checkout-00042-29a (pricing: derive shipping tier from cart metadata) at 30%
    +   195s incident beb0cecc opened
    +   376s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-29a, policy eligible
    +   376s operator ignores the proposal
    +   978s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Two operators click approve 20 times at once (`double_approve`)

_One decision, one traffic write, whatever the clicking._

    +     0s deployed checkout-00042-811 (pricing: derive shipping tier from cart metadata) at 30%
    +   189s incident fd2ef63f opened
    +   382s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-811, policy eligible
    +   382s 20 concurrent approvals answered [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
    +   808s settled: RESOLVED; action APPLIED; verification recovered; reason None

