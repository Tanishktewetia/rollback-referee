# High-traffic suite: codex-target-extended

2026-12-16T13:48:09Z to 2026-12-16T13:53:28Z.
Passed: **1/1**.

Thresholds (fixed before the run): `{'saturate_floor_rps': 200.0, 'saturate_p95_ms': 800.0, 'saturate_error_rate': 0.01, 'saturate_recovery_s': 60.0, 'race_decision_p95_ms': 2000.0, 'mixed_read_error_rate': 0.01, 'soak_memory_growth': 0.25, 'soak_error_rate': 0.0, 'db_connection_limit': 60.0}`

## target: pass

- Constant rate. Require every client's full count, zero drops and errors, and p95 below 800 ms in every window, including partial windows.
- clients: `4`
- requested_peak_rps: `1200`
- best_healthy_rps: `1209.9`
- knee_rps: `None`
- knee_p95_ms: `None`
- knee_error_rate: `None`
- requests: `360003`
- successful_requests: `360003`
- http_503: `0`
- transport_errors: `0`
- errors: `0`
- server_errors_non_503: `0`
- dropped_iterations: `0`
- recovery_s: `5.7`
- restarted_containers: `[]`
- peak_cpu_pct_by_service: `{"api": 104.3, "dashboard": 2.5, "edge": 36.0, "executor": 0.8, "loadgen": 0.5, "postgres": 31.7, "simcloud": 43.3, "worker": 1.0}`
- peak_db_connections: `28`
- peak_jobs_due: `0`
- duration_s: `300`
- expected_per_client: `90000`
- iterations_per_client: `[90000, 90001, 90001, 90001]`
- mean_successful_rps: `1200.01`
- p95_ms: `33.55`
- worst_window_p95_ms: `244.63`
- max_ms: `524.03`
- reads_over_budget: `0`

| t (s) | reads/s | successful reads/s | p95 ms | error rate |
|---|---|---|---|---|
| 1 | 1117 | 1117 | 112.5 | 0.0 |
| 11 | 1200 | 1200 | 244.6 | 0.0 |
| 21 | 1190 | 1190 | 91.4 | 0.0 |
| 31 | 1210 | 1210 | 39.9 | 0.0 |
| 41 | 1200 | 1200 | 14.8 | 0.0 |
| 51 | 1200 | 1200 | 16.5 | 0.0 |
| 61 | 1200 | 1200 | 9.1 | 0.0 |
| 71 | 1200 | 1200 | 168.9 | 0.0 |
| 81 | 1200 | 1200 | 5.7 | 0.0 |
| 91 | 1199 | 1199 | 7.5 | 0.0 |
| 101 | 1201 | 1201 | 6.3 | 0.0 |
| 111 | 1200 | 1200 | 17.1 | 0.0 |
| 121 | 1200 | 1200 | 39.6 | 0.0 |
| 131 | 1200 | 1200 | 24.1 | 0.0 |
| 141 | 1199 | 1199 | 75.3 | 0.0 |
| 151 | 1201 | 1201 | 9.4 | 0.0 |
| 161 | 1199 | 1199 | 8.9 | 0.0 |
| 171 | 1201 | 1201 | 7.4 | 0.0 |
| 181 | 1200 | 1200 | 87.6 | 0.0 |
| 191 | 1200 | 1200 | 83.6 | 0.0 |
| 201 | 1199 | 1199 | 119.6 | 0.0 |
| 211 | 1201 | 1201 | 8.6 | 0.0 |
| 221 | 1200 | 1200 | 4.5 | 0.0 |
| 231 | 1200 | 1200 | 9.1 | 0.0 |
| 241 | 1200 | 1200 | 82.3 | 0.0 |
| 251 | 1200 | 1200 | 6.1 | 0.0 |
| 261 | 1200 | 1200 | 6.6 | 0.0 |
| 271 | 1200 | 1200 | 12.2 | 0.0 |
| 281 | 1200 | 1200 | 12.3 | 0.0 |
| 291 | 1200 | 1200 | 17.2 | 0.0 |
| 301 | 84 | 84 | 3.0 | 0.0 |
