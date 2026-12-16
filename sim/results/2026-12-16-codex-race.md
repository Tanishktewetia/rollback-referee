# High-traffic suite: codex-race

2026-12-16T10:02:15Z to 2026-12-16T10:04:18Z.
Passed: **1/1**.

Thresholds (fixed before the run): `{'saturate_floor_rps': 200.0, 'saturate_p95_ms': 800.0, 'saturate_error_rate': 0.01, 'saturate_recovery_s': 60.0, 'race_decision_p95_ms': 2000.0, 'mixed_read_error_rate': 0.01, 'soak_memory_growth': 0.25, 'soak_error_rate': 0.0, 'db_connection_limit': 60.0}`

## race: pass

- Synthetic proposals. Investigation and policy were not exercised.
- proposals: `12`
- client_machines: `4`
- operators: `40`
- requests: `4803`
- dropped_iterations: `0`
- answered_200: `4006`
- answered_409: `797`
- answered_other: `0`
- decision_p95_ms: `46.2`
- approved: `11`
- rejected: `1`
- violations: `[]`
