# Load and chaos suite

> Kept for comparison. The storm and read load here were sent by the Python harness through Docker Desktop's port forwarding, which measured the client rather than the API. The final run, with k6 inside the network, is `2026-12-16-load.md`.

Thresholds (fixed before the run): `{'storm_intake_error_rate': 0.0, 'storm_intake_p95_ms': 1500.0, 'storm_drain_s': 600.0, 'reads_error_rate': 0.0, 'reads_p95_ms': 800.0, 'reads_p99_ms': 2000.0, 'failover_error_rate': 0.01, 'pg_recovery_s': 45.0}`

## storm: FAIL

- pushes: 1271
- unique_messages: 471
- alert_keys: 400
- closed_before_open: 71
- intake_seconds: 12.3
- intake: {'requests': 1271, 'rps': 103.5, 'errors': 0, 'error_rate': 0.0, 'p50_ms': 377.8, 'p95_ms': 1697.3, 'p99_ms': 2514.4, 'max_ms': 4715.4, 'mean_ms': 604.1, 'codes': {204: 1271}}
- drain_seconds: 53.1
- incidents: 400
- duplicate_incident_keys: 0
- alert_events: 471
- investigations: 400
- unfinished_investigations: 0
- failed_jobs: 0
- pending_jobs_at_end: 0
- note: killed rr-sim-worker-3 mid-drain: rr-sim-worker-3
- note: started it again: rr-sim-worker-3

## reads: FAIL

- users: 100
- requests: 6471
- rps: 105.7
- errors: 0
- error_rate: 0.0
- p50_ms: 441.6
- p95_ms: 2752.9
- p99_ms: 4196.3
- max_ms: 5428.0
- mean_ms: 798.0
- codes: {200: 6471}
- replicas: {'172.19.0.7:8080': 3929, '172.19.0.4:8080': 3929}

## api_failover: pass

- requests: 6893
- rps: 171.5
- errors: 0
- error_rate: 0.0
- p50_ms: 10.6
- p95_ms: 32.7
- p99_ms: 92.4
- max_ms: 240.0
- mean_ms: 14.9
- codes: {200: 6893}
- note: +10s docker kill rr-sim-api-1: rr-sim-api-1
- note: +25s docker start rr-sim-api-1: rr-sim-api-1

## pg_restart: pass

- requests: 5133
- rps: 85.3
- errors: 31
- error_rate: 0.006
- p50_ms: 8.5
- p95_ms: 25.3
- p99_ms: 148.1
- max_ms: 1043.4
- mean_ms: 15.6
- codes: {200: 5102, 500: 31}
- recovery_seconds: 0.5
- post_restart_investigation: 1
- note: +10s docker restart rr-sim-postgres-1: rr-sim-postgres-1
- note: fresh alert after restart answered HTTP 204
- note: container restart counts: /rr-sim-api-1 0; /rr-sim-api-2 0; /rr-sim-worker-1 0; /rr-sim-executor-1 0
