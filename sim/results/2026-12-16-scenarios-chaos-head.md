# Simulation run: scenarios-chaos-head

2026-12-16T16:20:27Z to 2026-12-16T16:43:10Z. Scenarios passed: **13/14**. Database invariants: **all hold**. Synthetic baseline history: 40 min per service.

| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | To proposal | To settle | Result |
|---|---|---|---|---|---|---|---|---|---|
| Bad commit on a 30% canary | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 405s | 831s | pass |
| Same image, rotated payments key | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | config_change / bad | 399s | 830s | pass |
| Payments outage minutes after a clean canary | no rollback, ignore, ESCALATED | no | - | - | 0 | - / none | - | - | FAIL: incident, final_state (RemoteProtocolError: Server disconnected without sending a response.) |
| Bad commit rolled straight to 100% | either, approve, ESCALATED (if proposed: RESOLVED) | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 386s | 817s | pass |
| Real regression on a nearly idle service | either, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 392s | 1184s | pass |
| Teammate deploys while the proposal waits | rollback, approve, ESCALATED | yes | STALE | ESCALATED | 0 | revision_regression / bad | 374s | 379s | pass |
| Run Admin applies the rollback but the call times out | rollback, approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 435s | 901s | pass |
| Rollback lands, then the dependency degrades | rollback, approve, ESCALATED | yes | APPLIED | ESCALATED | 1 | revision_regression / bad | 373s | 1164s | pass |
| Clean canary promoted to 100% | no incident | no | - | - | 0 | - / none | - | - | pass |
| Telemetry backend down during the incident | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / none | - | 420s | pass |
| Baseline metrics have a 2-minute hole | no rollback, ignore, ESCALATED | no | - | ESCALATED | 0 | revision_regression / bad | - | 410s | pass |
| Operator rejects the proposal | rollback, reject, ESCALATED | yes | REJECTED | ESCALATED | 0 | revision_regression / bad | 403s | 403s | pass |
| Nobody answers the proposal | rollback, ignore, ESCALATED | yes | EXPIRED | ESCALATED | 0 | revision_regression / bad | 401s | 1002s | pass |
| Two operators click approve 20 times at once | rollback, double_approve, RESOLVED | yes | APPLIED | RESOLVED | 1 | revision_regression / bad | 399s | 826s | pass |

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

    +     0s deployed checkout-00042-b9b (pricing: derive shipping tier from cart metadata) at 30%
    +   216s incident da157eb4 opened
    +   405s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-b9b, policy eligible
    +   405s operator approved: HTTP 200
    +   831s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-b9b)

### Same image, rotated payments key (`bad_config`)

_A config change lives on the revision, so rolling traffic back undoes it._

    +     0s deployed checkout-00042-a39 (config: rotate payments API key) at 30%
    +   210s incident c4d65d9d opened
    +   399s investigated: AWAITING_APPROVAL, outcome likely_cause, cause config_change, suspect checkout-00042-a39, policy eligible
    +   399s operator approved: HTTP 200
    +   830s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (config_change), suspect ok (checkout-00042-a39)

### Payments outage minutes after a clean canary (`dependency_after_deploy`)

_The false-rollback trap: a deploy is nearby, but every revision is failing._

    +     0s scenario crashed: RemoteProtocolError: Server disconnected without sending a response.

### Bad commit rolled straight to 100% (`full_rollout_bad`)

_The plan's own example is a 100% -> 0% rollback, so proposing is right when the old revision has same-window evidence (it served the deploy minute cleanly); with none the referee must escalate. If it proposes, the rollback must prove recovery._

    +     0s deployed checkout-00042-5d3 (pricing: derive shipping tier from cart metadata) at 100%
    +   201s incident b6c89178 opened
    +   386s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-5d3, policy eligible
    +   386s operator approved: HTTP 200
    +   817s settled: RESOLVED; action APPLIED; verification recovered; reason None

Diagnosis: cause ok (revision_regression), suspect ok (checkout-00042-5d3)

### Real regression on a nearly idle service (`low_traffic`)

_Rolling back is not wrong, but recovery can never be confirmed on so few requests._

    +     0s deployed checkout-00042-1fe (pricing: derive shipping tier from cart metadata) at 50%
    +   195s incident 401d1b8d opened
    +   392s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-1fe, policy eligible
    +   392s operator approved: HTTP 200
    +  1184s settled: ESCALATED; action APPLIED; verification inconclusive_low_traffic; reason cannot confirm: not enough traffic (cannot confirm recovery; 20 requests across them (need 100))

Diagnosis: cause ok (revision_regression)

### Teammate deploys while the proposal waits (`concurrent_deploy`)

_The approved change was computed for a service that no longer exists._

    +     0s deployed checkout-00042-eef (pricing: derive shipping tier from cart metadata) at 30%
    +   189s incident fac35a58 opened
    +   374s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-eef, policy eligible
    +   374s teammate deployed checkout-00043-166 at 20% while the proposal was pending
    +   374s operator approved: HTTP 200
    +   379s settled: ESCALATED; action STALE; verification None; reason rollback not applied: service changed since the proposal (etag etag-ff493e2b -> etag-4f30d69e, traffic {'checkout-00041-ad9': 70, 'checkout-00042-eef': 30} -> {'checkout-00043-166': 20, 'checkout-00041-ad9': 80})
    after scoring: ESCALATED -> RESOLVED

Diagnosis: cause ok (revision_regression)

### Run Admin applies the rollback but the call times out (`timeout_after_apply`)

_The executor must read back and reconcile, never send the write twice._

    +     0s deployed checkout-00042-7e4 (pricing: derive shipping tier from cart metadata) at 30%
    +   246s incident 319e677a opened
    +   435s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-7e4, policy eligible
    +   435s Run Admin will apply the next traffic update but answer after the caller gives up
    +   435s operator approved: HTTP 200
    +   901s settled: RESOLVED; action APPLIED; verification recovered; reason None

### Rollback lands, then the dependency degrades (`rollback_not_enough`)

_Verification must fail the recovery instead of trusting the rollback._

    +     0s deployed checkout-00042-5d2 (pricing: derive shipping tier from cart metadata) at 30%
    +   180s incident 308d98e3 opened
    +   373s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-5d2, policy eligible
    +   373s operator approved: HTTP 200
    +   377s payments dependency started failing 8% of charges right after the rollback
    +  1164s settled: ESCALATED; action APPLIED; verification recovery_failed; reason recovery failed (5xx at or above 1.00% in 3 of the last 3 windows (12.27%, 7.51%, 9.49%))

### Clean canary promoted to 100% (`healthy_deploy`)

_No incident means no work: the loop must stay quiet._

    +     0s deployed checkout-00042-1ec (perf: cache tax tables) at 30%
    +   180s canary checkout-00042-1ec promoted to 100%
    +   480s watched 8 min: 0 incident(s)

### Telemetry backend down during the incident (`telemetry_outage`)

_Never act on a partial picture._

    +     0s deployed checkout-00042-a4e (pricing: derive shipping tier from cart metadata) at 30%
    +    60s telemetry backend went down (every read answers 503)
    +   231s incident 2f723ded opened
    +   420s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect None, policy blocked
    +   420s settled: ESCALATED; action None; verification None; reason Blocked: telemetry read failed (error_groups: sim errors read failed: HTTP 503); Blocked: telemetry read failed (revision_history: sim history read failed: HTTP 503); Blocked: telemetry read failed (request_series: sim series read failed: HTTP 503); Blocked: telemetry read failed (probe_results: sim probes read failed: HTTP 503); Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence; Blocked: report names no suspect revision; Blocked: no previous revision to compare with

Policy said: telemetry read failed (error_groups: sim errors read failed: HTTP 503); telemetry read failed (revision_history: sim history read failed: HTTP 503); telemetry read failed (request_series: sim series read failed: HTTP 503); telemetry read failed (probe_results: sim probes read failed: HTTP 503); metric points missing (1 gaps); investigation outcome is insufficient_evidence; report names no suspect revision; no previous revision to compare with

### Baseline metrics have a 2-minute hole (`metric_gap`)

_Missing points are missing evidence, not quiet minutes._

    +     0s deployed checkout-00042-a03 (pricing: derive shipping tier from cart metadata) at 30%
    +     0s 2 minutes of baseline metric points are missing
    +   225s incident ecec9d84 opened
    +   410s investigated: ESCALATED, outcome insufficient_evidence, cause revision_regression, suspect checkout-00042-a03, policy blocked
    +   410s settled: ESCALATED; action None; verification None; reason Blocked: metric points missing (1 gaps); Blocked: investigation outcome is insufficient_evidence

Policy said: metric points missing (1 gaps); investigation outcome is insufficient_evidence

### Operator rejects the proposal (`operator_rejects`)

_A human no is final: nothing changes._

    +     0s deployed checkout-00042-24d (pricing: derive shipping tier from cart metadata) at 30%
    +   222s incident 3b79c35f opened
    +   403s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-24d, policy eligible
    +   403s operator rejected: HTTP 200
    +   403s settled: ESCALATED; action REJECTED; verification None; reason rejected by operator:sim-operator-a@example.com: sim operator: reject

### Nobody answers the proposal (`proposal_expires`)

_An approval window that lapses must not leave a live button behind._

    +     0s deployed checkout-00042-efa (pricing: derive shipping tier from cart metadata) at 30%
    +   216s incident ebd2d9f7 opened
    +   401s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-efa, policy eligible
    +   401s operator ignores the proposal
    +  1002s settled: ESCALATED; action EXPIRED; verification None; reason proposal expired without a decision

### Two operators click approve 20 times at once (`double_approve`)

_One decision, one traffic write, whatever the clicking._

    +     0s deployed checkout-00042-7f7 (pricing: derive shipping tier from cart metadata) at 30%
    +   210s incident f9b811d6 opened
    +   399s investigated: AWAITING_APPROVAL, outcome likely_cause, cause revision_regression, suspect checkout-00042-7f7, policy eligible
    +   399s 20 concurrent approvals answered [200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200, 200]
    +   826s settled: RESOLVED; action APPLIED; verification recovered; reason None

