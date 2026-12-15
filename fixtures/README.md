# Fixtures

One directory per incident bundle, for example `revision_regression_01/`:

- `alert.json`: the recorded Pub/Sub alert payload
- `telemetry/`: recorded metric windows, error groups, revision history, probe results
- `model_outputs/`: stored model responses for `MODEL=replay`
- `expected.yaml`: label and expected outcome. **Never part of the model's input.**

Families (5 each): revision_regression, shared_dependency, low_traffic,
missing_telemetry, config_change, concurrent_change.
