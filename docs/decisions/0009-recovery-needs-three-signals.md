# 0009: An incident resolves only when traffic, errors and a probe agree

**Context.** "The alert closed" and "the error rate dropped" are both weak: at night
the rate can drop because nobody is buying, and log-based metrics arrive minutes late.

**Decision.** Recovery policy v1, a pure function at 100% branch coverage:
- the last 3 one-minute windows of checkout traffic (all revisions) each under 1% 5xx;
- at least 100 requests across those windows;
- the business probe passed 3 times in a row;
- every window starts after the change and ends at least 3 minutes before now, and
  none of them is missing points;
- each of those windows was read with the same counts at least a minute earlier.

It is pending until a deadline (3 minutes of lag plus 10 of observation). After that the
outcome is `recovery_failed`, `inconclusive_low_traffic` ("cannot confirm") or
`telemetry_unavailable`, and each one escalates. The verifier never reads the diagnosis.

**Why the second read.** The counter writes a point per status class per minute, and
none for a class with no requests. A clean minute has no 5xx point, so a 5xx point that
arrives late looks exactly like a clean minute until it lands (EC-POL-019). The verifier
already reads every minute, so it keeps each window's counts and their first read time
on the verification run, and a window counts toward a pass only once a read a minute
later agrees. Errors need no second read: a 5xx point that has arrived is real, so the
failure outcomes still use the newest windows, and errors in a window not yet confirmed
block a pass. A pass takes one more minute. If the deadline comes before the clean
windows are confirmed, the outcome is `telemetry_unavailable`, never a pass.

A point that arrives after both reads still slips through, and the probe streak is the
backstop. The fix at the source would be a log-based distribution metric on the HTTP
status, which carries total and 5xx counts in one point; that changes the Terraform
metric, the alert policy and the adapter, and needs GCP to validate.

**Alternatives rejected.** Closing on the alert's close notification: it says the
threshold stopped being crossed, not that orders succeed. Error rate alone: it passes
on zero traffic. A longer ingestion lag for every window: it delays every outcome and
still never confirms anything.

**Consequences.** Some real recoveries are reported as "cannot confirm" (the eval's
night-time fixture is one). That is the intended trade: a human looks, instead of a
false "resolved".
