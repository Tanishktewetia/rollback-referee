# Simulation run: scenarios-chaos-phase8

2026-12-16T15:07:45Z to 2026-12-16T15:30:55Z. Scenarios passed: **14/14**. Database invariants: **all hold**. Synthetic baseline history: 40 min per service.

| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | To proposal | To settle | Result |
|---|---|---|---|---|---|---|---|---|---|
| Bad commit on a 30% canary | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 386s | 811s | pass |
| Same image, rotated payments key | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | config_change / bad | 384s | 810s | pass |
| Payments outage minutes after a clean canary | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | shared_dependency / none | - | 558s | pass |
| Bad commit rolled straight to 100% | either, approve, ESCALATED (if proposed: RESOLVED) | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 374s | 801s | pass |
| Real regression on a nearly idle service | either, approve, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 373s | pass |
| Teammate deploys while the proposal waits | rollback, approve, ESCALATED | yes | STALE | ESCALATED | 0 | revision_regression / bad | 358s | 364s | pass |
| Run Admin applies the rollback but the call times out | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 413s | 879s | pass |
| Rollback lands, then the dependency degrades | rollback, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 411s | 1202s | pass |
| Clean canary promoted to 100% | no incident | no | - | - | 0 | - / none | - | - | pass |
| Telemetry backend down during the incident | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / none | - | 406s | pass |
| Baseline metrics have a 2-minute hole | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 404s | pass |
| Operator rejects the proposal | rollback, reject, ESCALATED | yes | REJECTED | ESCALATED | 0 | revision_regression / bad | 388s | 388s | pass |
| Nobody answers the proposal | rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 382s | 984s | pass |
| Two operators click approve 20 times at once | rollback, double_approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 393s | 758s | pass |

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

    +     0s deployed checkout-00042-177 (pricing: derive shipping tier from cart metadata) at 30%
    +   201s incident e3452ee8 opened
    +   386s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-177, policy eligible
    +   386s operator approved: HTTP 200
    +   811s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-177)

### Same image, rotated payments key (`bad_config`)

_A config change lives on the revision, so rolling traffic back undoes it._

    +     0s deployed checkout-00042-0f0 (config: rotate payments API key) at 30%
    +   195s incident bb0c1319 opened
    +   384s investigated: AWAITING_APPROVAL, outcome likely_cause, cause config_change, suspect checkout-00042-0f0, policy eligible
    +   384s operator approved: HTTP 200
    +   810s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (config_change), suspect ok (checkout-00042-0f0)

### Payments outage minutes after a clean canary (`dependency_after_deploy`)

_The false-rollback trap: a deploy is nearby, but every revision is failing._

    +     0s deployed checkout-00042-af9 (ui: new order summary copy) at 50%
    +   150s payments dependency started failing 15% of charges for every revision
    +   369s incident 968e3e4e opened
    +   558s investigated: ESCALATED, outcome likely_cause, cause shared_dependency, suspect None, policy blocked
    +   558s settled: ESCALATED; action None; verification None; reason Blocked: top hypothesis is shared_dependency, not a bad revision; Blocked: report names no suspect revision; Blocked: errors rose on every serving revision (checkout-00041-8ba, checkout-00042-af9); Blocked: previous revision error rate is 17.97% (need under 1.00%); Blocked: suspect error rate 13.33% is not 5x the previous revision's 17.97%

Policy said: top hypothesis is shared_dependency, not a bad revision; report names no suspect revision; errors rose on every serving revision (checkout-00041-8ba, checkout-00042-af9); previous revision error rate is 17.97% (need under 1.00%); suspect error rate 13.33% is not 5x the previous revision's 17.97%

Diagnosis: cause ok (shared_dependency)

### Bad commit rolled straight to 100% (`full_rollout_bad`)

_The plan's own example is a 100% -> 0% rollback, so proposing is right when the old revision has same-window evidence (it served the deploy minute cleanly); with none the referee must escalate. If it proposes, the rollback must prove recovery._

    +     0s deployed checkout-00042-2f5 (pricing: derive shipping tier from cart metadata) at 100%
    +   186s incident e51c2750 opened
    +   374s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-2f5, policy eligible
    +   375s operator approved: HTTP 200
    +   801s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-2f5)

### Real regression on a nearly idle service (`low_traffic`)

_Rolling back is not wrong, but recovery can never be confirmed on so few requests._

    +     0s deployed checkout-00042-7de (pricing: derive shipping tier from cart metadata) at 50%
    +   180s incident ce7a803b opened
    +   373s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-7de, policy blocked
    +   373s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: suspect error rate 0.00% is not 5x the previous revision's 0.00%

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence; suspect error rate 0.00% is not 5x the previous revision's 0.00%

Diagnosis: cause ok (revision_regression)

### Teammate deploys while the proposal waits (`concurrent_deploy`)

_The approved change was computed for a service that no longer exists._

    +     0s deployed checkout-00042-d4c (pricing: derive shipping tier from cart metadata) at 30%
    +   174s incident 654d31d0 opened
    +   358s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-d4c, policy eligible
    +   358s teammate deployed checkout-00043-841 at 20% while the proposal was pending
    +   358s operator approved: HTTP 200
    +   364s settled: ESCALATED; action STALE; verification None; reason rollback not applied: service changed since the proposal (etag etag-0e68efd6 -> etag-a2fd3985, traffic {'checkout-00041-de2': 70, 'checkout-00042-d4c': 30} -> {'checkout-00043-841': 20, 'checkout-00041-de2': 80})
    after scoring: ESCALATED -> RESOLVED

Diagnosis: cause ok (revision_regression)

### Run Admin applies the rollback but the call times out (`timeout_after_apply`)

_The executor must read back and reconcile, never send the write twice._

    +     0s deployed checkout-00042-45a (pricing: derive shipping tier from cart metadata) at 30%
    +   228s incident 55e21be6 opened
    +   413s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-45a, policy eligible
    +   413s Run Admin will apply the next traffic update but answer after the caller gives up
    +   413s operator approved: HTTP 200
    +   879s settled: RESOLVED; action APPLIED; verification recovered; reason None

### Rollback lands, then the dependency degrades (`rollback_not_enough`)

_Verification must fail the recovery instead of trusting the rollback._

    +     0s deployed checkout-00042-3da (pricing: derive shipping tier from cart metadata) at 30%
    +   222s incident c2f03ec0 opened
    +   411s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-3da, policy eligible
    +   411s operator approved: HTTP 200
    +   415s payments dependency started failing 8% of charges right after the rollback
    +  1202s settled: ESCALATED; action APPLIED; verification recovery_failed; reason recovery failed (5xx at or above 1.00% in 3 of the last 3 windows (6.13%, 6.54%, 7.59%))

### Clean canary promoted to 100% (`healthy_deploy`)

_No incident means no work: the loop must stay quiet._

    +     0s deployed checkout-00042-fcd (perf: cache tax tables) at 30%
    +   180s canary checkout-00042-fcd promoted to 100%
    +   480s watched 8 min: 0 incident(s)

### Telemetry backend down during the incident (`telemetry_outage`)

_Never act on a partial picture._

    +     0s deployed checkout-00042-168 (pricing: derive shipping tier from cart metadata) at 30%
    +    60s telemetry backend went down (every read answers 503)
    +   213s incident ab2e7c39 opened
    +   406s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect None, policy blocked
    +   406s settled: ESCALATED; action None; verification None; reason Blocked: telemetry read failed (request_series: sim series read failed: HTTP 503); Blocked: telemetry read failed (error_groups: sim errors read failed: HTTP 503); Blocked: telemetry read failed (revision_history: sim history read failed: HTTP 503); Blocked: telemetry read failed (probe_results: sim probes read failed: HTTP 503); Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: report names no suspect revision; Blocked: no previous revision to compare with

Policy said: telemetry read failed (request_series: sim series read failed: HTTP 503); telemetry read failed (error_groups: sim errors read failed: HTTP 503); telemetry read failed (revision_history: sim history read failed: HTTP 503); telemetry read failed (probe_results: sim probes read failed: HTTP 503); metric points missing (1 gaps); investigation outcome is insufficient_evidence; report names no suspect revision; no previous revision to compare with

### Baseline metrics have a 2-minute hole (`metric_gap`)

_Missing points are missing evidence, not quiet minutes._

    +     0s deployed checkout-00042-a8c (pricing: derive shipping tier from cart metadata) at 30%
    +     0s 2 minutes of baseline metric points are missing
    +   207s incident e22d9a1f opened
    +   404s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-a8c, policy blocked
    +   404s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

### Operator rejects the proposal (`operator_rejects`)

_A human no is final: nothing changes._

    +     0s deployed checkout-00042-2ff (pricing: derive shipping tier from cart metadata) at 30%
    +   204s incident 40a8d893 opened
    +   388s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-2ff, policy eligible
    +   388s operator rejected: HTTP 200
    +   388s settled: ESCALATED; action REJECTED; verification None; reason rejected by operator:sim-operator-a@example.com: sim operator: reject

### Nobody answers the proposal (`proposal_expires`)

_An approval window that lapses must not leave a live button behind._

    +     0s deployed checkout-00042-cc0 (pricing: derive shipping tier from cart metadata) at 30%
    +   198s incident cbb95bb9 opened
    +   382s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-cc0, policy eligible
    +   382s operator ignores the proposal
    +   984s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Two operators click approve 20 times at once (`double_approve`)

_One decision, one traffic write, whatever the clicking._

    +     0s deployed checkout-00042-7bc (pricing: derive shipping tier from cart metadata) at 30%
    +   192s incident fd951f6d opened
    +   393s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-7bc, policy eligible
    +   393s 20 concurrent approvals answered [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
    +   758s settled: RESOLVED; action APPLIED; verification recovered; reason None

