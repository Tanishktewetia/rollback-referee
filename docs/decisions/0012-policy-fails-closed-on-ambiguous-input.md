# 0012: The policy fails closed on ambiguous input

**Context.** A review of the edge cases found three places where the deterministic
policy and the recovery check gave an answer the data didn't support:
- The 5x revision gate divided two error rates that were already rounded, so an exact
  fivefold jump (5/105 against 1/105) came out as 4.999999999999999 and failed the gate.
- Only the target revision's `migration-blocks-rollback` label was read, and only the
  value `"true"` blocked. A migration shipped *with* the bad revision can make the old
  one unsafe too, and `"TRUE"`, `"yes"` or `"unknown"` all read as "no migration".
- A verification minute with points but zero requests has no error rate, so it could
  fill one of the three clean windows that recovery needs (ADR 0009).

**Decision.**
- The ratio is one division of integer cross-products:
  `(errors_new × requests_old) / (errors_old × requests_new)`. No threshold changed.
- Either revision blocks a rollback unless its marker is absent or exactly `"false"`.
  The reason names the revision that carries the marker.
- A window with zero requests is a problem, never a clean window. Verification keeps
  waiting and ends `inconclusive_low_traffic` at the deadline instead of resolving.

**Alternatives rejected.** Rounding the ratio, or comparing with a small epsilon: both
move the boundary by an arbitrary amount instead of computing it exactly. Parsing
marker values loosely (`yes`, `1`, `True`): a typo in a safety label should stop the
rollback and bring in a human, not be guessed at.

**Consequences.** All three changes can only turn an automatic outcome into an
escalation, never the other way round. The replay eval is unchanged at 30/30 outcomes
with 0 false rollbacks, and policy and recovery keep 100% branch coverage. A service
that labels revisions carelessly will see more escalations. Each one says which label
blocked it.
