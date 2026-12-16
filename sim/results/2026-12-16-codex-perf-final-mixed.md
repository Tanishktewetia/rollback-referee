# High-traffic suite: codex-perf-final-mixed

2026-12-16T13:23:38Z to 2026-12-16T13:26:55Z.
Passed: **1/1**.

Thresholds (fixed before the run): `{'saturate_floor_rps': 200.0, 'saturate_p95_ms': 800.0, 'saturate_error_rate': 0.01, 'saturate_recovery_s': 60.0, 'race_decision_p95_ms': 2000.0, 'mixed_read_error_rate': 0.01, 'soak_memory_growth': 0.25, 'soak_error_rate': 0.0, 'db_connection_limit': 60.0}`

## mixed: pass

- alert_keys: `1000`
- incidents: `1000`
- duplicate_incident_keys: `0`
- pushes: `3148`
- push_failed_rate: `0.0`
- push_p95_ms: `294.0`
- reads: `25648`
- read_error_rate: `0.0`
- read_server_errors_non_503: `0`
- read_p95_ms: `5.4`
- chaos: `["kill rr-perf-dec16-api-1", "kill rr-perf-dec16-worker-2", "start rr-perf-dec16-api-1", "start rr-perf-dec16-worker-2"]`
- peak_cpu_pct_by_service: `{"api": 95.9, "dashboard": 2.1, "edge": 7.5, "executor": 0.8, "loadgen": 0.3, "postgres": 109.0, "simcloud": 49.0, "worker": 78.0}`
- peak_db_connections: `50`
- peak_jobs_due: `900`
