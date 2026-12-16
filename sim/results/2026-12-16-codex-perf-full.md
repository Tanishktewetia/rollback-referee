# High-traffic suite: codex-perf-full

2026-12-16T12:47:57Z to 2026-12-16T13:23:28Z.
Passed: **2/2**.

Thresholds (fixed before the run): `{'saturate_floor_rps': 200.0, 'saturate_p95_ms': 800.0, 'saturate_error_rate': 0.01, 'saturate_recovery_s': 60.0, 'race_decision_p95_ms': 2000.0, 'mixed_read_error_rate': 0.01, 'soak_memory_growth': 0.25, 'soak_error_rate': 0.0, 'db_connection_limit': 60.0}`

## saturate: pass

- 4 machines targeted 1200 reads/s after a 240s ramp and held that target for 60s.
- The verdict grades the floor and recovery. Check successful reads and drops for capacity.
- clients: `4`
- requested_peak_rps: `1200`
- best_healthy_rps: `1014.1`
- knee_rps: `888.2`
- knee_p95_ms: `1755.0`
- knee_error_rate: `0.0599`
- requests: `215399`
- successful_requests: `191414`
- http_503: `23985`
- transport_errors: `0`
- errors: `23985`
- server_errors_non_503: `0`
- dropped_iterations: `1557`
- recovery_s: `5.8`
- restarted_containers: `[]`
- peak_cpu_pct_by_service: `{"api": 108.2, "dashboard": 3.6, "edge": 38.1, "executor": 1.3, "loadgen": 1.2, "postgres": 95.6, "simcloud": 45.8, "worker": 26.1}`
- peak_db_connections: `25`
- peak_jobs_due: `20`
- at_knee: `{"busiest_containers_cpu_pct": {"rr-perf-dec16-api-2": 104.98, "rr-perf-dec16-api-1": 104.86, "rr-perf-dec16-api-3": 104.7, "rr-perf-dec16-postgres-1": 93.75}, "db_connections": 22, "jobs_due": 0}`

| t (s) | reads/s | successful reads/s | p95 ms | error rate |
|---|---|---|---|---|
| 0 | 2 | 2 | 113.1 | 0.0 |
| 3 | 41 | 41 | 8.4 | 0.0 |
| 13 | 91 | 91 | 5.1 | 0.0 |
| 23 | 141 | 141 | 4.7 | 0.0 |
| 33 | 190 | 190 | 4.8 | 0.0 |
| 43 | 240 | 240 | 4.2 | 0.0 |
| 53 | 290 | 290 | 4.4 | 0.0 |
| 63 | 339 | 339 | 5.0 | 0.0 |
| 73 | 389 | 389 | 4.8 | 0.0 |
| 83 | 439 | 439 | 5.1 | 0.0 |
| 93 | 488 | 488 | 4.5 | 0.0 |
| 103 | 538 | 538 | 24.9 | 0.0 |
| 113 | 588 | 588 | 20.2 | 0.0 |
| 123 | 637 | 637 | 23.6 | 0.0 |
| 133 | 687 | 687 | 32.5 | 0.0 |
| 143 | 737 | 737 | 46.0 | 0.0 |
| 153 | 786 | 786 | 64.0 | 0.0 |
| 163 | 834 | 834 | 77.7 | 0.0 |
| 173 | 887 | 887 | 115.2 | 0.0 |
| 183 | 936 | 936 | 154.7 | 0.0 |
| 193 | 977 | 977 | 358.9 | 0.0 |
| 203 | 1014 | 1014 | 307.1 | 0.0 |
| 213 | 888 | 835 | 1755.0 | 0.0599 |
| 223 | 1126 | 883 | 1953.7 | 0.2158 |
| 233 | 1181 | 834 | 2389.2 | 0.2937 |
| 243 | 1199 | 838 | 1864.7 | 0.3017 |
| 253 | 1162 | 708 | 2405.5 | 0.3908 |
| 263 | 1196 | 918 | 2174.0 | 0.2321 |
| 273 | 1208 | 1046 | 1391.6 | 0.1338 |
| 283 | 1192 | 940 | 1591.0 | 0.2115 |
| 293 | 1115 | 867 | 1631.9 | 0.2226 |

## soak: pass

- minutes: `30.0`
- target_read_rps: `150.0`
- clients: `2`
- errors: `0`
- p95_ms: `10.6`
- dropped_iterations: `0`
- missing_memory_samples: `[]`
- requests: `269998`
- error_rate: `0.0`
- p95_ms_median_window: `5.7`
- p95_ms_worst_window: `2347.3`
- memory_growth_after_warmup: `{"rr-perf-dec16-api-1": 0.1489, "rr-perf-dec16-api-2": 0.0532, "rr-perf-dec16-executor-1": 0.0039, "rr-perf-dec16-executor-2": 0.0, "rr-perf-dec16-executor-3": 0.0, "rr-perf-dec16-loadgen-1": 0.0, "rr-perf-dec16-worker-1": -0.003, "rr-perf-dec16-worker-3": -0.0065, "rr-perf-dec16-api-3": -0.0199, "rr-perf-dec16-postgres-1": -0.0209, "rr-perf-dec16-simcloud-1": -0.0343, "rr-perf-dec16-edge-1": -0.0794, "rr-perf-dec16-dashboard-1": -0.0962, "rr-perf-dec16-worker-2": -0.3563}`
- restarted_containers: `[]`
- peak_cpu_pct_by_service: `{"api": 131.8, "dashboard": 6.6, "edge": 50.0, "executor": 21.4, "loadgen": 29.2, "postgres": 91.4, "simcloud": 112.1, "worker": 19.2}`
- peak_db_connections: `23`
- peak_jobs_due: `0`
