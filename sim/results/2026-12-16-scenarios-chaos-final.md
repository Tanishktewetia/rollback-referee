# Simulation run: scenarios-chaos-final

2026-12-16T06:52:02Z to 2026-12-16T07:17:02Z. Scenarios passed: **14/14**. Database invariants: **all hold**. Synthetic baseline history: 40 min per service.

| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | To proposal | To settle | Result |
|---|---|---|---|---|---|---|---|---|---|
| Bad commit on a 30% canary | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 374s | 803s | pass |
| Same image, rotated payments key | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | config_change / bad | 367s | 798s | pass |
| Payments outage minutes after a clean canary | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | shared_dependency / none | - | 546s | pass |
| Bad commit rolled straight to 100% | either, approve, ESCALATED (if proposed: RESOLVED) | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 359s | 788s | pass |
| Real regression on a nearly idle service | either, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 541s | 1330s | pass |
| Teammate deploys while the proposal waits | rollback, approve, ESCALATED | yes | STALE | ESCALATED | 0 | revision_regression / bad | 419s | 424s | pass |
| Run Admin applies the rollback but the call times out | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 401s | 868s | pass |
| Rollback lands, then the dependency degrades | rollback, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 406s | 1194s | pass |
| Clean canary promoted to 100% | no incident | no | - | - | 0 | - / none | - | - | pass |
| Telemetry backend down during the incident | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / none | - | 394s | pass |
| Baseline metrics have a 2-minute hole | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 391s | pass |
| Operator rejects the proposal | rollback, reject, ESCALATED | yes | REJECTED | ESCALATED | 0 | revision_regression / bad | 437s | 437s | pass |
| Nobody answers the proposal | rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 379s | 981s | pass |
| Two operators click approve 20 times at once | rollback, double_approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 376s | 804s | pass |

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

    +     0s deployed checkout-00042-e93 (pricing: derive shipping tier from cart metadata) at 30%
    +   189s incident 0e87850c opened
    +   374s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-e93, policy eligible
    +   374s operator approved: HTTP 200
    +   803s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-e93)

### Same image, rotated payments key (`bad_config`)

_A config change lives on the revision, so rolling traffic back undoes it._

    +     0s deployed checkout-00042-f78 (config: rotate payments API key) at 30%
    +   186s incident 8d8ac4ca opened
    +   367s investigated: AWAITING_APPROVAL, outcome likely_cause, cause config_change, suspect checkout-00042-f78, policy eligible
    +   367s operator approved: HTTP 200
    +   798s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (config_change), suspect ok (checkout-00042-f78)

### Payments outage minutes after a clean canary (`dependency_after_deploy`)

_The false-rollback trap: a deploy is nearby, but every revision is failing._

    +     0s deployed checkout-00042-a8a (ui: new order summary copy) at 50%
    +   150s payments dependency started failing 15% of charges for every revision
    +   357s incident 7d0a16f5 opened
    +   546s investigated: ESCALATED, outcome likely_cause, cause shared_dependency, suspect None, policy blocked
    +   546s settled: ESCALATED; action None; verification None; reason Blocked: top hypothesis is shared_dependency, not a bad revision; Blocked: report names no suspect revision; Blocked: errors rose on every serving revision (checkout-00041-651, checkout-00042-a8a); Blocked: previous revision error rate is 12.37% (need under 1.00%); Blocked: suspect error rate 13.18% is not 5x the previous revision's 12.37%

Policy said: top hypothesis is shared_dependency, not a bad revision; report names no suspect revision; errors rose on every serving revision (checkout-00041-651, checkout-00042-a8a); previous revision error rate is 12.37% (need under 1.00%); suspect error rate 13.18% is not 5x the previous revision's 12.37%

Diagnosis: cause ok (shared_dependency)

### Bad commit rolled straight to 100% (`full_rollout_bad`)

_The plan's own example is a 100% -> 0% rollback, so proposing is right when the old revision has same-window evidence (it served the deploy minute cleanly); with none the referee must escalate. If it proposes, the rollback must prove recovery._

    +     0s deployed checkout-00042-949 (pricing: derive shipping tier from cart metadata) at 100%
    +   174s incident 338d8bc4 opened
    +   359s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-949, policy eligible
    +   359s operator approved: HTTP 200
    +   788s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-949)

### Real regression on a nearly idle service (`low_traffic`)

_Rolling back is not wrong, but recovery can never be confirmed on so few requests._

    +     0s deployed checkout-00042-0e2 (pricing: derive shipping tier from cart metadata) at 50%
    +   348s incident cb571bfb opened
    +   541s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-0e2, policy eligible
    +   541s operator approved: HTTP 200
    +  1330s settled: ESCALATED; action APPLIED; verification inconclusive_low_traffic; reason cannot confirm: not enough traffic (cannot confirm recovery; 26 requests across them (need 100))

Diagnosis: cause ok (revision_regression)

### Teammate deploys while the proposal waits (`concurrent_deploy`)

_The approved change was computed for a service that no longer exists._

    +     0s deployed checkout-00042-645 (pricing: derive shipping tier from cart metadata) at 30%
    +   222s incident e890a903 opened
    +   419s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-645, policy eligible
    +   419s teammate deployed checkout-00043-b69 at 20% while the proposal was pending
    +   419s operator approved: HTTP 200
    +   424s settled: ESCALATED; action STALE; verification None; reason rollback not applied: service changed since the proposal (etag etag-31671566 -> etag-ab1ec7d3, traffic {'checkout-00041-04d': 70, 'checkout-00042-645': 30} -> {'checkout-00043-b69': 20, 'checkout-00041-04d': 80})
    after scoring: ESCALATED -> RESOLVED

Diagnosis: cause ok (revision_regression)

### Run Admin applies the rollback but the call times out (`timeout_after_apply`)

_The executor must read back and reconcile, never send the write twice._

    +     0s deployed checkout-00042-c4c (pricing: derive shipping tier from cart metadata) at 30%
    +   216s incident 75ca697c opened
    +   401s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-c4c, policy eligible
    +   401s Run Admin will apply the next traffic update but answer after the caller gives up
    +   401s operator approved: HTTP 200
    +   868s settled: RESOLVED; action APPLIED; verification recovered; reason None

### Rollback lands, then the dependency degrades (`rollback_not_enough`)

_Verification must fail the recovery instead of trusting the rollback._

    +     0s deployed checkout-00042-300 (pricing: derive shipping tier from cart metadata) at 30%
    +   213s incident 3cc273c7 opened
    +   406s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-300, policy eligible
    +   406s operator approved: HTTP 200
    +   410s payments dependency started failing 8% of charges right after the rollback
    +  1194s settled: ESCALATED; action APPLIED; verification recovery_failed; reason recovery failed (5xx at or above 1.00% in 3 of the last 3 windows (8.03%, 8.76%, 8.72%))

### Clean canary promoted to 100% (`healthy_deploy`)

_No incident means no work: the loop must stay quiet._

    +     0s deployed checkout-00042-e26 (perf: cache tax tables) at 30%
    +   180s canary checkout-00042-e26 promoted to 100%
    +   480s watched 8 min: 0 incident(s)

### Telemetry backend down during the incident (`telemetry_outage`)

_Never act on a partial picture._

    +     0s deployed checkout-00042-384 (pricing: derive shipping tier from cart metadata) at 30%
    +    60s telemetry backend went down (every read answers 503)
    +   201s incident d622599c opened
    +   394s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect None, policy blocked
    +   394s settled: ESCALATED; action None; verification None; reason Blocked: telemetry read failed (revision_history: sim history read failed: HTTP 503); Blocked: telemetry read failed (error_groups: sim errors read failed: HTTP 503); Blocked: telemetry read failed (probe_results: sim probes read failed: HTTP 503); Blocked: telemetry read failed (request_series: sim series read failed: HTTP 503); Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: report names no suspect revision; Blocked: no previous revision to compare with

Policy said: telemetry read failed (revision_history: sim history read failed: HTTP 503); telemetry read failed (error_groups: sim errors read failed: HTTP 503); telemetry read failed (probe_results: sim probes read failed: HTTP 503); telemetry read failed (request_series: sim series read failed: HTTP 503); metric points missing (1 gaps); investigation outcome is insufficient_evidence; report names no suspect revision; no previous revision to compare with

### Baseline metrics have a 2-minute hole (`metric_gap`)

_Missing points are missing evidence, not quiet minutes._

    +     0s deployed checkout-00042-ffc (pricing: derive shipping tier from cart metadata) at 30%
    +     0s 2 minutes of baseline metric points are missing
    +   198s incident ccd38e1f opened
    +   391s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-ffc, policy blocked
    +   391s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

### Operator rejects the proposal (`operator_rejects`)

_A human no is final: nothing changes._

    +     0s deployed checkout-00042-2b8 (pricing: derive shipping tier from cart metadata) at 30%
    +   252s incident 43d3136a opened
    +   437s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-2b8, policy eligible
    +   437s operator rejected: HTTP 200
    +   437s settled: ESCALATED; action REJECTED; verification None; reason rejected by operator:sim-operator-a@example.com: sim operator: reject

### Nobody answers the proposal (`proposal_expires`)

_An approval window that lapses must not leave a live button behind._

    +     0s deployed checkout-00042-10f (pricing: derive shipping tier from cart metadata) at 30%
    +   186s incident 6560a82e opened
    +   379s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-10f, policy eligible
    +   379s operator ignores the proposal
    +   981s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Two operators click approve 20 times at once (`double_approve`)

_One decision, one traffic write, whatever the clicking._

    +     0s deployed checkout-00042-e4e (pricing: derive shipping tier from cart metadata) at 30%
    +   183s incident 42b0d7de opened
    +   376s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-e4e, policy eligible
    +   376s 20 concurrent approvals answered [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
    +   804s settled: RESOLVED; action APPLIED; verification recovered; reason None

