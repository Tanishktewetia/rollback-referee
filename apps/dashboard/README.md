# Dashboard

The operator UI for Rollback Referee: React 19, Vite, Tailwind 4 and TanStack Query.

```bash
npm install
npm run dev     # http://localhost:5173; /v1 is proxied to API_PROXY_TARGET (default http://localhost:8000)
npm test        # component tests (Vitest + Testing Library)
npm run lint    # oxlint
npm run build   # type-check and build to dist/
```

Screens: incident list, incident detail (diagnosis with Supports / Contradicts / Missing
evidence, revision chart, verification), approval panel, timeline. The detail and
timeline poll every 5 s while the incident is active.

Sign-in: with `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` set, operators sign in
with Google through Supabase. Without them the app uses the API's dev-only session
route, which exists only when the API runs with `AUTH_MODE=dev` locally.

The production image (`Dockerfile`) is the static build served by unprivileged nginx,
which also proxies `/v1` to `API_UPSTREAM`, so the browser talks to one origin.
