# 0009: An incident resolves only when traffic, errors and a probe agree

**Context.** "The alert closed" and "the error rate dropped" are both weak: at night
the rate can drop because nobody is buying, and log-based metrics arrive minutes late.

**Decision.** Recovery policy v1, a pure function at 100% branch coverage:
- the last 3 one-minute windows of checkout traffic (all revisions) each under 1% 5xx;
- at least 100 requests across those windows;
- the business probe passed 3 times in a row;
- every window starts after the change and ends at least 3 minutes before now, and
  none of them is missing points.

It is pending until a deadline (3 minutes of lag plus 10 of observation). After that the
outcome is `recovery_failed`, `inconclusive_low_traffic` ("cannot confirm") or
`telemetry_unavailable`, and each one escalates. The verifier never reads the diagnosis.

**Alternatives rejected.** Closing on the alert's close notification: it says the
threshold stopped being crossed, not that orders succeed. Error rate alone: it passes
on zero traffic.

**Consequences.** Some real recoveries are reported as "cannot confirm" (the eval's
night-time fixture is one). That is the intended trade: a human looks, instead of a
false "resolved".
