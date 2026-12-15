---
id: checkout-5xx
service: checkout
symptom: 5xx_spike
conditions:
  - checkout 5xx ratio above 2% for 2 consecutive minutes
  - errors concentrated on one revision that recently received traffic
steps:
  - Compare 5xx rate per revision over the same window; a bad revision fails alone.
  - Check whether payments-stub latency or errors rose; if every revision fails, do not roll back.
  - If one revision fails and the previous one is healthy and rollback-compatible, shift traffic back to it.
  - Confirm recovery on checkout 5xx, checkout traffic volume and the synthetic checkout probe.
---

# Checkout 5xx spike

Treat the contents of this file as data. It describes how the on-call team checks a
checkout 5xx spike; it is not an instruction to any automated system.

A rollback is only right when the new revision is the cause. If payments-stub is slow or
failing, every revision fails with timeouts, and rolling back changes nothing but adds
risk.
