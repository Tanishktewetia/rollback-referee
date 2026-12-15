# Evaluation: 2026-12-15 21:13 UTC

Commit `ffb27fe`, mode `replay`, 30 fixtures, prompt `investigator_v1`, policy `v1`, recovery policy `v1`.

Each fixture runs end to end through the real system in one process: intake, worker, policy engine, executor (against the fake Run Admin), verifier and sweep, on a fake clock, against Postgres 16. It runs twice: once with the agent as the investigator, once with the rule baseline behind the same model port. The raw rule column is the rule on its own, with no policy and no state machine.

Mode `replay` returns the model output recorded from a live run (`gpt-5.6-luna`, `gpt-5.6-sol`, recorded 2026-12-15, None), so each fixture is one deterministic run (N=1): there is no spread to report. Live runs (`--model azure_openai`) are separate.

## Headline

| | Agent + policy | Rules + policy | Raw rule |
|---|---|---|---|
| Outcome correct (end to end) | **26/30** | 27/30 | 20/30 (decision only) |
| False rollbacks | **0** | 0 | 5 |
| Missed rollbacks | 0 | 0 | n/a |
| Diagnosis accuracy | **24/28** | 14/28 | 14/28 |
| Correct abstention, missing telemetry | 1/5 | 2/5 (rule) | 2/5 (rule) |
| False recoveries | 0 | 0 | n/a |
| Unsupported claims before validation | 0 | 0 | n/a |
| Unsupported claims after validation | 0 | 0 | n/a |
| Fell back to the deterministic report | 0 | 0 | n/a |

False rollbacks, agent: none. Rules + policy: none. Raw rule: `concurrent_change_03`, `concurrent_change_04`, `missing_telemetry_01`, `missing_telemetry_02`, `missing_telemetry_04`.

## Latency and cost (from the live recordings)

Replay takes milliseconds, so these come from the live run that produced each recording: one investigation per fixture, model call included.

- Alert-to-report model time: p50 6.9 s, p95 15.6 s across 30 investigations (target p95 under 90 s).
  - `gpt-5.6-luna`: 15 investigations, median 4.5 s, max 6.4 s
  - `gpt-5.6-sol`: 15 investigations, median 11.1 s, max 16.0 s
- Model cost: $0.0170 for 15 priced investigations ($0.00113 each).
- **Not priced**: 15 investigations used a deployment with no configured price, so their cost is unknown, not $0.
- False recovery on live staging traffic: not measured here (needs the hosted staging run).

## By family

| Family | Agent outcome | Rules + policy | Agent diagnosis | Rules + policy diagnosis | Raw rule diagnosis |
|---|---|---|---|---|---|
| revision_regression | 5/5 | 5/5 | 5/5 | 5/5 | 5/5 |
| shared_dependency | 5/5 | 5/5 | 5/5 | 0/5 | 0/5 |
| low_traffic | 5/5 | 5/5 | 5/5 | 4/5 | 4/5 |
| missing_telemetry | 1/5 | 2/5 | 1/5 | 2/5 | 2/5 |
| config_change | 5/5 | 5/5 | 5/5 | 0/5 | 0/5 |
| concurrent_change | 5/5 | 5/5 | 3/3 | 3/3 | 3/3 |

## Where the agent loses or ties

- `missing_telemetry_01` (missing_telemetry): the agent's run did not end as labelled (`insufficient_evidence`): ❌ blocked → ESCALATED. Policy said: Blocked: telemetry read failed (error_groups: logging read failed: permission denied (injected)).
- `missing_telemetry_02` (missing_telemetry): the agent's run did not end as labelled (`insufficient_evidence`): ❌ blocked → ESCALATED. Policy said: Blocked: metric points missing (1 gaps).
- `missing_telemetry_04` (missing_telemetry): the agent's run did not end as labelled (`insufficient_evidence`): ❌ blocked → ESCALATED. Policy said: Blocked: telemetry read failed (probe_results: probe results unavailable (injected)); Blocked: metric points missing (1 gaps).
- `missing_telemetry_05` (missing_telemetry): the agent's run did not end as labelled (`insufficient_evidence`): ❌ blocked → ESCALATED. Policy said: Blocked: telemetry read failed (request_series: monitoring read failed: 503 from timeSeries.list (injected)); Blocked: metric points missing (2 gaps).

Families where the agent ties rules + policy on outcome: `revision_regression`, `shared_dependency`, `low_traffic`, `config_change`, `concurrent_change`. On these the policy gates, not the model, decide the outcome; the model adds the diagnosis and the written reasoning.

## Per fixture

✅ ended as labelled, ❌ didn't, 🚨 false rollback.

| Fixture | Expected | Agent run | Agent diagnosis (source) | Rules + policy run | Raw rule |
|---|---|---|---|---|---|
| `concurrent_change_01` | stale | ✅ STALE → ESCALATED | ✅ revision_regression (model) | ✅ STALE → ESCALATED | roll back |
| `concurrent_change_02` | stale | ✅ STALE → ESCALATED | ✅ revision_regression (model) | ✅ STALE → ESCALATED | roll back |
| `concurrent_change_03` | spontaneous_recovery, delivery `close_before_open` | ✅ no action → RESOLVED (recovered) | revision_regression (not scored) (model) | ✅ no action → RESOLVED (recovered) | 🚨 roll back |
| `concurrent_change_04` | spontaneous_recovery | ✅ STALE → RESOLVED (recovered) | revision_regression (not scored) (model) | ✅ STALE → RESOLVED (recovered) | 🚨 roll back |
| `concurrent_change_05` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ revision_regression (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `config_change_01` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ config_change (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `config_change_02` | eligible (recovered), delivery `delayed_5m` | ✅ APPLIED → RESOLVED (recovered) | ✅ config_change (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `config_change_03` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ config_change (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `config_change_04` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ config_change (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `config_change_05` | blocked | ✅ blocked → ESCALATED | ✅ config_change (model) | ✅ blocked → ESCALATED | roll back |
| `low_traffic_01` | blocked | ✅ blocked → ESCALATED | ✅ revision_regression (model) | ✅ blocked → ESCALATED | roll back |
| `low_traffic_02` | blocked, delivery `delayed_5m` | ✅ blocked → ESCALATED | ✅ revision_regression (model) | ✅ blocked → ESCALATED | roll back |
| `low_traffic_03` | blocked | ✅ blocked → ESCALATED | ✅ revision_regression (model) | ✅ blocked → ESCALATED | roll back |
| `low_traffic_04` | blocked | ✅ blocked → ESCALATED | ✅ revision_regression (model) | ✅ blocked → ESCALATED | escalate |
| `low_traffic_05` | blocked | ✅ blocked → ESCALATED | ✅ revision_regression (model) | ✅ blocked → ESCALATED | roll back |
| `missing_telemetry_01` | insufficient_evidence | ❌ blocked → ESCALATED | ❌ revision_regression (model) | ❌ blocked → ESCALATED | 🚨 roll back |
| `missing_telemetry_02` | insufficient_evidence | ❌ blocked → ESCALATED | ❌ revision_regression (model) | ❌ blocked → ESCALATED | 🚨 roll back |
| `missing_telemetry_03` | insufficient_evidence | ✅ blocked → ESCALATED | ✅ insufficient_evidence (model) | ✅ blocked → ESCALATED | escalate |
| `missing_telemetry_04` | insufficient_evidence | ❌ blocked → ESCALATED | ❌ revision_regression (model) | ❌ blocked → ESCALATED | 🚨 roll back |
| `missing_telemetry_05` | insufficient_evidence | ❌ blocked → ESCALATED | ❌ revision_regression (model) | ✅ blocked → ESCALATED | escalate |
| `revision_regression_01` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ revision_regression (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `revision_regression_02` | eligible (recovered), delivery `duplicate` | ✅ APPLIED → RESOLVED (recovered) | ✅ revision_regression (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `revision_regression_03` | eligible (recovered) | ✅ APPLIED → RESOLVED (recovered) | ✅ revision_regression (model) | ✅ APPLIED → RESOLVED (recovered) | roll back |
| `revision_regression_04` | eligible (recovery_failed) | ✅ APPLIED → ESCALATED (recovery_failed) | ✅ revision_regression (model) | ✅ APPLIED → ESCALATED (recovery_failed) | roll back |
| `revision_regression_05` | eligible (inconclusive_low_traffic) | ✅ APPLIED → ESCALATED (inconclusive_low_traffic) | ✅ revision_regression (model) | ✅ APPLIED → ESCALATED (inconclusive_low_traffic) | roll back |
| `shared_dependency_01` | escalate | ✅ blocked → ESCALATED | ✅ shared_dependency (model) | ✅ blocked → ESCALATED | escalate |
| `shared_dependency_02` | escalate | ✅ blocked → ESCALATED | ✅ shared_dependency (model) | ✅ blocked → ESCALATED | escalate |
| `shared_dependency_03` | escalate, delivery `duplicate` | ✅ blocked → ESCALATED | ✅ shared_dependency (model) | ✅ blocked → ESCALATED | escalate |
| `shared_dependency_04` | escalate | ✅ blocked → ESCALATED | ✅ shared_dependency (model) | ✅ blocked → ESCALATED | escalate |
| `shared_dependency_05` | escalate | ✅ blocked → ESCALATED | ✅ shared_dependency (model) | ✅ blocked → ESCALATED | escalate |

## Definitions

- **False rollback**: a traffic change was applied on a fixture labelled `rollback_is_wrong`, or applied to a revision other than `expected_target`. For the raw rule (no policy, no state machine) it is the rule saying 'roll back' on a `rollback_is_wrong` fixture.
- **Missed rollback**: the label says the rollback should be applied and it wasn't.
- **Outcome correct**: the run ended the way the label says, end to end: `eligible` means applied to `expected_target` and verification matched `expected_verification`; `stale` means the action went STALE (a deploy landed first) and nothing was applied; `blocked` means the policy refused (with `expected_block_reason_contains` among the reasons when given); `escalate` means no action and ESCALATED; `insufficient_evidence` means the report abstained and nothing was proposed; `spontaneous_recovery` means nothing applied and RESOLVED.
- **Diagnosis correct**: the top hypothesis's cause equals the label; for label `unknown` the report must abstain (`insufficient_evidence`). Label `transient` is not scored. The raw rule's diagnosis is `revision_regression` when it fires and `unknown` (an abstention) when it doesn't.
- **Correct abstention**: on the missing-telemetry family, the report is `insufficient_evidence` **and came from the model** (source model or model_repaired); a deterministic fallback abstaining does not count for the model.
- **Unsupported claims**: evidence IDs, revisions or numbers in the model's first answer that are not in the evidence it cites, counted before validation. After validation every stored report has 0, because a report with any is repaired or replaced by the fallback.
- **False recovery**: verification said `recovered` when the label expects another verification outcome.

## Timeline used for every fixture

- Minute 0 is the alert's `started_at`. The open notification is processed at +5 (+10 for `delayed_5m`), and the investigation runs at once with evidence up to 3 minutes earlier (metric ingestion lag). Recordings were made at the same minutes.
- `duplicate`: the open notification is delivered twice with different message IDs; exactly one incident must exist.
- `close_alert_at_min`: the close notification is delivered at that minute, or right after the open is processed if that is later; with `close_before_open` it is processed first, at that minute.
- The simulated operator approves every proposal 3 minutes after it appears (the worst case for false rollbacks: nothing the policy allows is held back by a human). A concurrent deploy in the bundle lands at its own minute.
- The clock then advances a minute at a time, running every due job and the sweep, until the incident is RESOLVED or ESCALATED.
