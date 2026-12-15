# 0011: Prompt v2 abstains whenever telemetry is missing

**Context.** On the v1 eval the model abstained on 1 of 5 missing-telemetry bundles. In
the other four it listed exactly what was missing and still answered `likely_cause`
with high confidence. The policy blocked all of them, but the report misled the reader.

**Decision.** `investigator_v2` states the rule the policy and the fallback already
apply: any `telemetry_gap` row means `insufficient_evidence`, with hypotheses still
ranked (at most `medium` confidence) and the gap named. Prompts are versioned files; v1
and its recordings are kept, and the version is stored on every investigation.

**Alternatives rejected.** Overriding the outcome in code after the model answers: it
would hide the model's behavior from the eval and make the report say something the
model didn't.

**Consequences.** Abstention went from 1/5 to 5/5 and end-to-end outcomes from 26/30 to
30/30, with no false rollbacks either way. The cost is over-abstention: in three
bundles with no gaps at all (two low-traffic, one shared-dependency) v2 answered
`insufficient_evidence`. Five bundles per family is too few to call the rule general;
held-out bundles are the next step.
