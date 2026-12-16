# Browser tests

Playwright drives the production build (nginx) against the real API, worker and
executor. They need a running stack with two replayed incidents:

```bash
docker compose up -d --build --wait
docker compose exec -T api python -m rr_api.cli seed
uv run python -m rr_eval.replay revision_regression_01   # eligible rollback
uv run python -m rr_eval.replay shared_dependency_01     # blocked by policy
npx --prefix apps/dashboard playwright install chromium
npm --prefix apps/dashboard run e2e
```

`make e2e` does the replays and the run against `make up`; CI runs the same steps in the
`e2e` job. The approval test approves one incident, so it runs last in its own project,
after the read-only tests on desktop and mobile. Replay `revision_regression_01` again
before running the suite a second time on the same stack.
