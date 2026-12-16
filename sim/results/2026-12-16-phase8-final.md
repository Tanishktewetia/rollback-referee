# High-traffic suite: phase8-final

2026-12-16T15:32:08Z to 2026-12-16T16:05:37Z.
Passed: **2/2**.

Thresholds (fixed before the run): `{'saturate_floor_rps': 200.0, 'saturate_p95_ms': 800.0, 'saturate_error_rate': 0.01, 'saturate_recovery_s': 60.0, 'race_decision_p95_ms': 2000.0, 'mixed_read_error_rate': 0.01, 'soak_memory_growth': 0.25, 'soak_error_rate': 0.0, 'db_connection_limit': 60.0}`

## mixed: pass

- alert_keys: `1000`
- incidents: `1000`
- duplicate_incident_keys: `0`
- pushes: `3162`
- push_failed_rate: `0.0`
- push_p95_ms: `230.2`
- reads: `25648`
- read_error_rate: `0.0`
- read_server_errors_non_503: `0`
- read_p95_ms: `4.3`
- chaos: `["kill rr-sim-api-1", "kill rr-sim-worker-2", "start rr-sim-api-1", "start rr-sim-worker-2"]`
- peak_cpu_pct_by_service: `{"api": 98.7, "dashboard": 2.6, "edge": 7.1, "executor": 2.0, "loadgen": 1.4, "postgres": 132.2, "simcloud": 43.2, "worker": 78.4}`
- peak_db_connections: `49`
- peak_jobs_due: `791`

## soak: pass

- minutes: `30.0`
- target_read_rps: `150.0`
- clients: `2`
- errors: `0`
- p95_ms: `4.0`
- dropped_iterations: `0`
- missing_memory_samples: `[]`
- requests: `269998`
- error_rate: `0.0`
- p95_ms_median_window: `3.6`
- p95_ms_worst_window: `2810.9`
- memory_growth_after_warmup: `{"rr-sim-api-3": 0.2148, "rr-sim-api-2": 0.1808, "rr-sim-api-1": 0.1493, "rr-sim-simcloud-1": 0.1286, "rr-sim-postgres-1": 0.063, "rr-sim-worker-2": 0.0036, "rr-sim-dashboard-1": 0.0004, "rr-sim-worker-1": 0.0003, "rr-sim-worker-3": 0.0001, "rr-sim-executor-2": 0.0, "rr-sim-executor-3": 0.0, "rr-sim-loadgen-1": 0.0, "rr-sim-executor-1": -0.0036, "rr-sim-edge-1": -0.0119}`
- restarted_containers: `[]`
- peak_cpu_pct_by_service: `{"api": 135.4, "dashboard": 4.9, "edge": 27.2, "executor": 38.1, "loadgen": 0.6, "postgres": 281.3, "simcloud": 159.2, "worker": 37.7}`
- peak_db_connections: `52`
- peak_jobs_due: `147`
