# 0013: An interrupted or ambiguous traffic write becomes UNKNOWN

**Context.** ADR 0008 made a timed-out write UNKNOWN and reconciled it before any
retry. Fault injection in the Docker lab found three gaps:
- A 500, a 502 or a dropped connection on `update_traffic` was reported as a plain
  failure, even though Cloud Run can accept the write before the reply is lost.
- An executor that crashed, or lost its lease, between EXECUTING and the result left the
  action in EXECUTING. No job ever looked at it again.
- Reconcile treated a provider operation that was still running as finished.

**Decision.**
- Any 5xx, lost connection or unreadable reply to a traffic *write* raises
  `RunAdminTimeout`, the same as a timeout. Failed reads still raise `RunAdminError`.
- When the execute job that entered EXECUTING is claimed again, it moves the action to
  UNKNOWN and queues the usual reconcile. Ownership comes from the execution audit event,
  which commits in the same transaction as the state change. Any other job leaves the
  action alone, because its write may still be in flight.
- Reconcile reschedules itself while the operation is running. The sweep never queues a
  second reconcile for an action that already has one pending or running, and sweeps
  take an advisory lock so replicas don't overlap.

**Alternatives rejected.** Retrying the write after a crash: the first write may have
landed, and a second one could undo a teammate's change made in between. Treating every
EXECUTING action as stale after a timeout: a slow provider call would then be abandoned
while it can still change traffic.

**Consequences.** It is still at most one write per action, or two only after
reconciliation shows the first did nothing (ADR 0008). In the lab, an executor was
killed right after its write: the action went UNKNOWN about 153 s later and APPLIED
about 31 s after that, with one write. An injected 500 before the write reached APPLIED
in about 33 s with exactly one write.

If Run Admin's reads keep failing, the action stays UNKNOWN, because nobody knows whether
the rollback is live. After 10 minutes the incident is escalated once, with a reason that
says to check the split by hand. From then on reconcile only records what happened: if it
later finds the write never landed, the action is FAILED, never retried, because the
incident now belongs to a human.
