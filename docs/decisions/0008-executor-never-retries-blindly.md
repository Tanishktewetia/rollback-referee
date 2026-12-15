# 0008: The executor never retries a traffic change blindly

**Context.** `UpdateService` can time out after it succeeded. Retrying a rollback
whose outcome is unknown can undo a deploy that landed in between, or apply a change to
a service that no longer looks like the one the operator approved.

**Decision.**
- Only `sa-executor` can change checkout's traffic (a resource-level IAM binding), and
  only the executor service runs as it.
- Before writing, the executor reads the service and requires the proposal's etag and
  traffic split. A mismatch is STALE: the incident escalates, nothing is written.
- The write carries the etag. A timeout or 5xx marks the action UNKNOWN, and a
  reconcile job runs 30 seconds later. It reads before acting:
  - the split already equals the approved one → APPLIED, verify;
  - unchanged, with the same etag → the write never landed: retry once;
  - anything else → STALE, escalate;
  - a failed operation → FAILED, escalate.
- The sweep queues reconciliation for any action UNKNOWN for over 2 minutes.

**Alternatives rejected.** Retrying with backoff: the second write is exactly the
dangerous case. Treating a timeout as failure: it would escalate a rollback that worked
and leave checkout in a state nobody recorded.

**Consequences.** Every path out of UNKNOWN is decided by what the service looks like
now, and every one is tested against the fake Run Admin, which can apply a write and
then time out.
