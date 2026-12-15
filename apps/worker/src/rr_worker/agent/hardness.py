"""Which investigations go to the stronger (and pricier) model.

Most alerts are clear once the features are computed: one revision fails, the other is
clean. Those run on the default deployment. A case is hard when the numbers alone
can't separate the hypotheses, which is where a wrong diagnosis is likeliest:

- telemetry is missing (a read failed, or metric points have gaps)
- there is no previous revision to compare with, or it served under 50 requests
- errors rose on every revision right after a deploy (a red herring is in play)

A report that failed validation is also retried on the stronger model.
"""

from __future__ import annotations

from rr_domain.features import Features

LOW_SAMPLE = 50
RECENT_SHIFT_MIN = 15.0


def hard_reasons(f: Features) -> list[str]:
    reasons: list[str] = []
    if f.telemetry_failures:
        reasons.append("telemetry_read_failed")
    if f.data_gaps:
        reasons.append("metric_gaps")
    if f.previous_revision is None:
        reasons.append("no_previous_revision")
    elif f.requests(f.previous_revision, "incident") < LOW_SAMPLE:
        reasons.append("previous_revision_low_sample")
    shift = f.minutes_from_shift_to_first_bad
    if f.spike_on_all_revisions and shift is not None and shift <= RECENT_SHIFT_MIN:
        reasons.append("shared_spike_after_deploy")
    return reasons
