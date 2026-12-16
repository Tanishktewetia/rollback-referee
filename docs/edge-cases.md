# Edge-case register

Phase 8 started with a review of the whole codebase, area by area, listing every edge case that could be found. Each lead was then checked against the code, with a probe test where one could be written. This file is that list and where each lead stands now. "Open" means the lead was confirmed broken when it was checked and no commit has fixed it since. It does not mean the lead has been re-checked against every later commit.

Each fix commit adds or changes a test for the lead; the fixes from this pass were written test-first, against a test that failed on the old code. A tag such as `Intake #4` refers to the commit `Phase 8 - Intake #4: ...`.

## Where things stand

| Status | Leads |
|---|---|
| Fixed | 54 |
| Partly fixed | 2 |
| Holds (behaves correctly) | 110 |
| Known limit (documented) | 3 |
| Open | 64 (0 critical, 1 high, 40 medium, 23 low) |
| Not checked | 22 |
| **Total** | **255** |

Critical and high leads still open: EC-POL-019. Not yet checked: none. Every other critical and high lead is fixed, partly fixed with the rest named, holds, or is a documented limit.

Statuses: **Fixed** has a commit and a test. **Holds** means the code (or, where noted, the platform) already behaves correctly. **Not checked** means the lead could not be confirmed either way.

## Alert intake

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-INT-014 | critical | Pub/Sub redelivery with the same messageId is a no-op | Holds |
| EC-INT-019 | critical | Close while AWAITING_APPROVAL stales the PROPOSED action and moves the incident to VERIFYING | Holds |
| EC-INT-001 | high | started_at/ended_at out of datetime range (ms epoch, year>9999, large negative) crashes intake with 500 | Fixed: Intake #1 |
| EC-INT-006 | high | NUL byte (\u0000) anywhere in the alert (labels, summary, service name) makes intake 500 forever, then DLQ | Fixed: Intake #4 |
| EC-INT-007 | high | Lone UTF-16 surrogate in a JSON string (\ud800) makes intake 500 forever | Fixed: Intake #4 |
| EC-INT-008 | high | symptom policy user label longer than 32 chars poisons EVERY alert of that policy (500 loop, DLQ) | Fixed: Intake #5 |
| EC-INT-011 | high | Two opens for the same key racing (different messageIds) produce one incident and no 500 | Holds |
| EC-INT-012 | high | A close that arrived after the previous incident RESOLVED is adopted by a NEW incident for the same key hours later | Fixed: Intake #6 |
| EC-INT-015 | high | Same incident key re-notified with a new messageId while the incident is live collapses into it | Holds |
| EC-INT-016 | high | Close-before-open is kept as an orphan and adopted by the later open | Holds |
| EC-INT-017 | high | Open after RESOLVED for the same key opens a new incident row | Holds |
| EC-INT-020 | high | Close while ESCALATED moves the incident to VERIFYING | Holds |
| EC-INT-022 | high | Close while OPEN/INVESTIGATING only records closed_signal_at; the worker reads it under the incident row lock | Holds |
| EC-INT-036 | high | Alert for an unregistered service is stored and audited but opens nothing | Holds |
| EC-INT-037 | high | Registered service with rollback_enabled=false still opens an incident; the policy refuses the rollback | Holds |
| EC-INT-002 | medium | Non-integral float or ISO-string started_at makes the whole alert 'unparseable' and it is acked and dropped | Open |
| EC-INT-003 | medium | Deeply nested JSON in the message body raises RecursionError (500, redelivery loop, then DLQ) | Open |
| EC-INT-004 | medium | Pub/Sub envelope variants - missing data, bad base64, non-JSON, JSON array/string/null, invalid UTF-8 | Holds |
| EC-INT-010 | medium | Close and open for the same key committing concurrently lose the close signal (no adoption, no closed_signal_at) | Open |
| EC-INT-013 | medium | Orphan close from an UNREGISTERED service is adopted by a registered service's incident with the same key | Open |
| EC-INT-018 | medium | Open for a key whose incident is ESCALATED / AWAITING_APPROVAL / REMEDIATING / VERIFYING is a linked duplicate (no new investigation) | Holds |
| EC-INT-021 | medium | Close arriving while an operator approves the same action -> intake raises Conflict (500), fixed only by redelivery | Open |
| EC-INT-023 | medium | Close while REMEDIATING or VERIFYING only records the signal (no state change), second close does not overwrite | Holds |
| EC-INT-024 | medium | ended_at earlier than started_at (or than opened_at) is stored as closed_signal_at before the incident opened | Fixed: Intake #2 |
| EC-INT-026 | medium | started_at in the future is stored as opened_at in the future | Open |
| EC-INT-027 | medium | started_at far in the past (days/months) is accepted as opened_at | Not checked |
| EC-INT-030 | medium | A single non-string label value (int/null) makes the whole alert unparseable and it is dropped | Open |
| EC-INT-032 | medium | Empty-string incident_id is accepted and all such alerts for a service collapse into one incident | Open |
| EC-INT-034 | medium | Unknown/extra fields and other version strings (e.g. '1.1', documentation, observed_value) are ignored | Holds |
| EC-INT-035 | medium | Missing project_id label falls back to scoping_project_id; missing location means unknown service | Holds |
| EC-INT-038 | medium | env label that does not match the registered env is treated as unknown service | Holds |
| EC-INT-039 | medium | Without an env label, a service registered in two envs (same project/region/name) is picked arbitrarily | Open |
| EC-INT-005 | low | Envelope without 'message' or without messageId is rejected by FastAPI with 422 (nack -> redelivered 10x -> DLQ) | Holds |
| EC-INT-009 | low | Over-length severity (>32), rr_fixture (>128), incident_id or messageId (>255) give 500 loops | Partly fixed (Intake #5 trims severity and the fixture label; an incident_id or messageId over 255 characters still fails) |
| EC-INT-025 | low | Close with ended_at null uses receive time | Holds |
| EC-INT-028 | low | started_at = 0 or null falls back to receive time | Holds |
| EC-INT-029 | low | incident.state casing and unknown states | Holds |
| EC-INT-031 | low | Missing incident_id / missing incident object is unparseable and acked | Holds |
| EC-INT-033 | low | Console test notification (version 'test') is logged only; redelivery deduped | Holds |
| EC-INT-040 | low | Redelivered unparseable message writes a second alert_unparseable audit row | Open |

## Investigation and sanitizing

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-INV-001 | high | Authorization header value with a non-Bearer scheme (Basic, Digest, raw token) inside a log message survives sanitization | Fixed: Sanitize #1 |
| EC-INV-002 | high | Cookie / Set-Cookie header text and session=... pairs inside a message survive sanitization | Fixed: Sanitize #1 |
| EC-INV-003 | high | URL-encoded and base64-encoded secrets/PII bypass the sanitizer | Partly fixed (Sanitize #1 decodes percent-escapes; base64 blobs are still not decoded and checked) |
| EC-INV-004 | high | Quoted or JSON-style password/secret values are not redacted inside strings | Fixed: Sanitize #1 |
| EC-INV-005 | medium | Card numbers with dot separators, or glued to letters/underscore, are not redacted | Open |
| EC-INV-006 | medium | Key-name redaction misses common secret/PII key variants (X-Authorization, cookies, session, CustomerEmail, customer-email, db_password, stripe_secret, authToken, x-goog-api-key) and unrecognised formats (GitHub/AWS tokens, PEM private keys) | Open |
| EC-INV-008 | medium | Cloud Logging adapter truncates the raw message to 300 chars BEFORE redaction, so a secret cut at the boundary no longer matches and its prefix leaks | Open |
| EC-INV-009 | medium | Structured json_payload whose error/message field is an object is stringified with str(dict), bypassing key-name redaction | Open |
| EC-INV-007 | low | Unicode (IDN) email addresses are not redacted | Open |
| EC-INV-010 | low | Sanitizer email regex is quadratic on long tokens without '@' (CPU stall in the worker) | Open |

## Policy and verification

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-POL-011 | critical | With the real GCP adapter the rollback target is "most recently created other revision", so a newer --no-traffic (tag-only) revision becomes the target and gets 100% of traffic | Fixed: Policy #4 |
| EC-POL-006 | high | Suspect revision with 1 request (1 error) makes a rollback eligible; low_sample_revisions is computed but never read by the policy | Fixed: Policy #5 |
| EC-POL-007 | high | Migration marker fails open for any value other than the exact string "true | Fixed: Policy #2 |
| EC-POL-008 | high | Migration marker is read only on the target revision; a marker on the suspect (the revision that ran the migration) is ignored | Fixed: Policy #2 |
| EC-POL-012 | high | Canary with an abandoned older canary - GCP fallback picks the most recently created revision, not the one carrying the traffic | Fixed: Policy #4 |
| EC-POL-013 | high | Known limit 1 - at a 100% deploy the previous revision's "incident window" sample is only the pre-switch seconds of the deploy minute, so the revision-signal gate compares sequential, not concurrent, traffic | Known limit (documented as known limit 1 in the README) |
| EC-POL-019 | high | Late 5xx series - a minute whose 2xx point has arrived but whose 5xx point has not reads as 0% errors and can produce a false RESOLVED | Open (confirmed by reading the code: a missing 5xx point reads as zero errors; recovery also needs 3 passing probes, which narrows it) |
| EC-POL-009 | medium | The "5 consecutive probes on the target" alternative of target health is unreachable in GCP | Open |
| EC-POL-010 | medium | Compatibility gate is a rubber stamp - Terraform labels every revision rollback-compatible=true | Open |
| EC-POL-018 | medium | A present window with 0 requests counts as a clean (<1%) window | Open |
| EC-POL-001 | low | Revision-signal ratio exactly 5x passes (>= boundary) | Holds |
| EC-POL-002 | low | Mathematically exact 5x ratio is blocked by float rounding for some sample sizes | Fixed: Policy #1 |
| EC-POL-003 | low | Previous revision error rate exactly 1% is blocked | Holds |
| EC-POL-004 | low | Previous revision with 0 errors gives an infinite ratio that passes the gate | Holds |
| EC-POL-005 | low | Zero errors on both revisions (0/0 ratio) is blocked, not treated as inf | Holds |
| EC-POL-014 | low | Known limit 2 - a quiet service is blocked as "metric points missing", the same reason a real telemetry hole gets | Open |
| EC-POL-015 | low | Verification has the same quiet-vs-missing conflation - a quiet post-rollback period ends telemetry_unavailable instead of inconclusive_low_traffic | Open (Policy #3 may cover it; not re-checked) |
| EC-POL-016 | low | Recovery traffic floor exactly 100 requests passes, 99 is pending then inconclusive | Holds |
| EC-POL-017 | low | A recovery window at exactly 1% 5xx counts as high | Holds |
| EC-POL-020 | low | Probe flapping pass/fail/pass resets the streak; the latest probe failing blocks a pass | Holds |

## Executor

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-EXE-001 | critical | Etag differs at GetService before the write -> STALE, nothing written | Holds |
| EC-EXE-003 | critical | Etag changes between GetService and UpdateService (write-time race) | Holds |
| EC-EXE-005 | critical | Executor crash after APPROVED->EXECUTING is committed but before GetService leaves the action EXECUTING forever | Fixed: Executor #1 |
| EC-EXE-006 | critical | UpdateService applied, then a non-RunAdmin exception (malformed response, DB error storing the operation name) - traffic changed, action stuck EXECUTING, no verification | Fixed: Executor #1 |
| EC-EXE-007 | critical | Job lease (120 s) shorter than the worst-case execution time - lease reclaimed mid-wait, second replica no-ops, first replica gets LeaseLost, action stuck EXECUTING | Fixed: Config #3, Executor #1 |
| EC-EXE-009 | critical | Retry-once cannot happen twice across sweeps or concurrent reconcile jobs | Holds |
| EC-EXE-019 | critical | Staging/production settings accept RUN_ADMIN=fake (the default) - a missing env var makes the executor "apply" rollbacks in memory | Fixed: Config #1 |
| EC-EXE-029 | critical | Executor service account boundary - only sa-executor can update checkout, and only checkout | Holds |
| EC-EXE-032 | critical | Two executor replicas / duplicate Cloud Tasks deliveries for the same execute job - only one runs | Holds |
| EC-EXE-034 | critical | Network timeout before the provider applied the write - reconcile retries exactly once with the same etag | Holds |
| EC-EXE-035 | critical | Network timeout after the provider applied the write - reconcile marks APPLIED without re-sending | Holds |
| EC-EXE-002 | high | Same etag but traffic split differs from before_traffic -> STALE | Holds |
| EC-EXE-004 | high | UpdateService returns HTTP 500 / 502 (Google InternalServerError, BadGateway) -> marked FAILED instead of UNKNOWN | Fixed: Telemetry #1 |
| EC-EXE-010 | high | Raw transport exceptions (ConnectionResetError, JSON decode, pydantic ValidationError) escape the Run Admin adapters | Fixed: Telemetry #2 |
| EC-EXE-012 | high | Reconcile reads fail permanently (403/404/service deleted) - action UNKNOWN forever, incident REMEDIATING, one reconcile job per minute, never escalated | Fixed: Executor #2 |
| EC-EXE-013 | high | Reconcile while our own operation is still running and traffic already equals after_traffic -> false STALE | Fixed: Executor #1 |
| EC-EXE-014 | high | Stored operation is gone at reconcile time - fake says FAILED while traffic == after; GCP NotFound blocks reconcile forever | Fixed: Executor #3 |
| EC-EXE-016 | high | Verification job is enqueued exactly once per APPLIED action, even with stray reconcile jobs or redelivery | Holds |
| EC-EXE-020 | high | Traffic split across 3+ revisions, LATEST entries and duplicate/tagged statuses are normalised before comparing | Holds |
| EC-EXE-025 | high | Action cannot expire once APPROVED/EXECUTING - expiry only applies to PROPOSED | Holds |
| EC-EXE-028 | high | Target revision not ready or failed - the operation fails and the action is FAILED with the provider's message | Holds |
| EC-EXE-043 | high | Approved action whose incident moved on (alert closed, escalated) is not executed | Holds |
| EC-EXE-008 | medium | Reconcile after a retry whose write again never landed - labelled STALE "neither before nor after" although the service still shows exactly before_traffic | Open |
| EC-EXE-011 | medium | 4xx answers to UpdateService - 409/412 -> STALE, 400 FailedPrecondition -> STALE, 429/403/404 -> FAILED | Holds |
| EC-EXE-015 | medium | Our own write was accepted (etag bumped) but routing still shows before_traffic at reconcile -> STALE | Holds |
| EC-EXE-018 | medium | GCP rollback write drops every traffic tag (tag URLs disappear) | Open |
| EC-EXE-022 | medium | proposal_hash canonicalisation - key order, list order, evidence duplicates, unicode | Holds |
| EC-EXE-024 | medium | Approval arriving at the exact expiry instant is refused and the proposal expires | Holds |
| EC-EXE-026 | medium | An APPROVED action has no execution deadline - it runs whenever the executor next gets to it | Not checked |
| EC-EXE-027 | medium | Target revision deleted (or missing) after the proposal - adapters disagree on STALE vs FAILED; executor does not pre-check | Holds |
| EC-EXE-030 | medium | roles/run.developer on checkout is broader than "change traffic" - the executor identity could redeploy or delete checkout | Not checked |
| EC-EXE-031 | medium | GCP update sends back the whole fetched Service - template/default normalisation could create a new revision or change config | Not checked |
| EC-EXE-036 | medium | Reconcile-path "operation failed -> FAILED" has no test of its own | Holds |
| EC-EXE-039 | medium | The executor executes whatever after_traffic the action row holds - no re-check against proposal_hash | Not checked |
| EC-EXE-017 | low | Alert closes while the incident is REMEDIATING - close signal ignored; if the action then ends STALE/FAILED the incident escalates without any verification | Not checked |
| EC-EXE-021 | low | Traffic percentages that do not sum to 100 (LATEST with no ready revision) and non-integer percents | Holds |
| EC-EXE-023 | low | Duplicate revision entries in before_traffic make the hash order-dependent | Open |
| EC-EXE-033 | low | Transient GetService failure in step 2 burns the single retry | Holds |
| EC-EXE-037 | low | Reconcile with no operation name finds traffic == after because a human made the same change | Holds |
| EC-EXE-038 | low | A single transient get_operation error during the 120 s wait ends the wait as UNKNOWN | Holds |
| EC-EXE-040 | low | Jobs the executor enqueues (reconcile at +30 s, verify after APPLIED) are only dispatched by the next sweep in Cloud Tasks mode | Holds |
| EC-EXE-041 | low | Fake Run Admin without FAKE_RUN_ADMIN_STATE, or shared by two replicas, diverges from what was written | Not checked |
| EC-EXE-042 | low | After a rollback the service is pinned to a REVISION target; LATEST no longer follows new deploys | Holds |
| EC-EXE-044 | low | Sweep's 2-minute UNKNOWN threshold compares the executor's clock (updated_at) with the API's clock | Holds |

## Jobs, leases and dispatch

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-JOB-001 | critical | Two workers race to claim the same due job | Holds |
| EC-JOB-002 | critical | Paused worker wakes after its lease expired and the job was re-claimed | Holds |
| EC-JOB-008 | critical | Execute job retried after an unexpected exception leaves the action stuck in EXECUTING forever | Fixed: Executor #1 |
| EC-JOB-009 | critical | Executor killed (SIGTERM / OOM / Cloud Run request cancel) after the traffic write strands the action in EXECUTING | Fixed: Executor #1 |
| EC-JOB-010 | critical | Lease (120 s) is not longer than the executor's own operation wait (120 s); a slow operation loses the lease and strands the action | Fixed: Config #3, Executor #1 |
| EC-JOB-012 | critical | Poison investigate job that fails while the incident is still OPEN goes 'failed' with no escalation | Fixed: Worker #2 |
| EC-JOB-004 | high | Stale worker commits after reclaim but before re-claim | Holds |
| EC-JOB-005 | high | Poison job that raises every time backs off then goes terminal 'failed | Holds |
| EC-JOB-007 | high | Rescheduled (deferred) attempt does not consume an attempt | Holds |
| EC-JOB-011 | high | Attempts lost to lease expiry are never capped by max_attempts (crash loop never goes terminal) | Fixed: Jobs #1 |
| EC-JOB-013 | high | UNKNOWN action whose provider reads keep failing is re-reconciled every minute forever and never escalated | Fixed: Executor #2 |
| EC-JOB-015 | high | Investigation slower than the 120 s lease runs twice (duplicate model spend), and can livelock | Fixed: Config #3 |
| EC-JOB-016 | high | Alert with started_at far in the future defers the investigation until then | Fixed: Intake #3 |
| EC-JOB-018 | high | A Cloud Task whose delivery failed leaves its job undispatchable for about an hour (task-name tombstone) | Fixed: Jobs #2, Jobs #3 |
| EC-JOB-019 | high | Sweep dispatches only the 100 oldest due jobs; stuck old jobs hide every newer one (head-of-line block) | Fixed: Jobs #2 |
| EC-JOB-006 | medium | enqueue with an existing dedup_key is a no-op | Holds |
| EC-JOB-014 | medium | Two API replicas sweeping across a minute boundary queue two reconcile jobs for one UNKNOWN action | Fixed: API #1 |
| EC-JOB-017 | medium | /internal/jobs/{id}/run for an unknown id, a done job, or a leased job returns 409 | Holds |
| EC-JOB-020 | medium | Nothing calls /internal/sweep in the local and sim stacks (poll mode) | Fixed: API #2 |
| EC-JOB-021 | medium | Leases and due-ness use each host's clock, not the database clock | Not checked |
| EC-JOB-003 | low | Stale worker commits after lease expiry but before any sweep reclaimed it | Holds |
| EC-JOB-022 | low | Cloud Tasks retries a 409 three times | Holds |

## Operator API and auth

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-API-001 | critical | Supabase token with alg none or HS256 signed with the RSA public key (algorithm confusion) | Holds |
| EC-API-002 | critical | Supabase token expired, wrong audience, missing sub, unknown kid, foreign key, or garbage | Holds |
| EC-API-003 | critical | Valid Supabase token for a subject that is not in the operators table | Holds |
| EC-API-004 | critical | Viewer calls an operator-only route (decision, rerun) | Holds |
| EC-API-007 | critical | Approver identity smuggled in the request body | Holds |
| EC-API-010 | critical | Concurrent approve and reject of the same proposal | Holds |
| EC-API-019 | critical | Default settings are fail-open (APP_ENV=local, AUTH_MODE=dev, INTERNAL_AUTH=none, public dev secret) | Fixed: Config #4 |
| EC-API-020 | critical | Dev session route availability by APP_ENV and AUTH_MODE | Holds |
| EC-API-023 | critical | Wrong proposal_hash or stale expected_version on a pending proposal | Holds |
| EC-API-024 | critical | Approval arrives after expires_at (including exactly at expires_at) | Holds |
| EC-API-039 | critical | Role rank on every /v1 route (no token, unregistered, viewer); no admin role exists | Holds |
| EC-API-042 | critical | Approval while another action for the same service is APPROVED, EXECUTING or UNKNOWN | Holds |
| EC-API-005 | high | Missing Authorization header, non-Bearer scheme, or "Bearer " with empty token | Holds |
| EC-API-006 | high | Operator demoted to viewer or deleted from operators while holding a still-valid token | Holds |
| EC-API-008 | high | Same approval sent again (double click, client retry, or a second operator) | Holds |
| EC-API-009 | high | Opposite decision or a different proposal_hash after a decision was recorded | Holds |
| EC-API-012 | high | Revoked JWKS signing key stays trusted for the life of the API process | Fixed: Auth #1 |
| EC-API-026 | high | Rerun is blocked forever after the rerun's investigate job dead-letters | Fixed: API #7 |
| EC-API-027 | high | Rerun is blocked forever when the alert closes before the worker picks the rerun up | Fixed: API #7 |
| EC-API-031 | high | Connection-pool exhaustion and connect timeouts are answered 500, not 503 | Fixed: API #8, API #3 |
| EC-API-041 | high | Decision on an action the system already closed (STALE, EXPIRED, REJECTED with no matching decision) | Holds |
| EC-API-045 | high | Model or evidence text rendered as HTML in the dashboard (XSS) | Holds |
| EC-API-013 | medium | Slow JWKS endpoint stalls the whole API event loop | Open |
| EC-API-014 | medium | JWKS endpoint down is answered 401, which signs every operator out | Open |
| EC-API-016 | medium | Token without kid, legacy HS256 Supabase project, or the anon/service_role key as a bearer | Holds |
| EC-API-017 | medium | Non-string, empty, or list-valued claims (sub=12345, sub="", aud list, far-future exp, extra role claim) | Holds |
| EC-API-028 | medium | Rerun Idempotency-Key semantics (missing, reused same incident, reused other incident, over 128 chars, control characters) | Holds |
| EC-API-029 | medium | Concurrent reruns with different keys, rerun while one is pending, rerun on a non-ESCALATED incident | Holds |
| EC-API-032 | medium | Approval commits, then a Cloud Tasks error turns the response into 500 | Open |
| EC-API-040 | medium | Approval accepted while the incident is not AWAITING_APPROVAL | Open |
| EC-API-043 | medium | Reject with and without a reason, and reject after the incident moved on | Holds |
| EC-API-044 | medium | Markdown export injection from reject reasons and model/evidence-derived text | Open |
| EC-API-011 | low | Supabase token with a wrong or missing issuer is accepted | Open |
| EC-API-015 | low | Token iat a second or two in the future (clock skew) is rejected with zero leeway | Open |
| EC-API-018 | low | Very large bearer token or header | Not checked |
| EC-API-021 | low | Dev session subjects collide after character stripping, and anyone on the LAN can mint an operator | Open |
| EC-API-022 | low | Decision body validation (hash length, version 0, decision case, reason over 1000 chars, type coercion) | Holds |
| EC-API-025 | low | Wrong hash sent to an already-expired proposal is answered "hash mismatch" and the proposal is not marked EXPIRED | Holds |
| EC-API-030 | low | Rerun job is not dispatched immediately with Cloud Tasks | Open |
| EC-API-033 | low | NUL byte in a filter or a reject reason gives 500 | Open |
| EC-API-034 | low | Unknown severity (or service) filter returns 200 with an empty list instead of 422 | Open |
| EC-API-035 | low | limit 0, negative, over 100, non-integer | Holds |
| EC-API-036 | low | Forged or malformed cursor (non-base64, non-UTF-8, no separator, naive datetime, other offset, year 9999) | Holds |
| EC-API-037 | low | Cursor pagination under concurrent inserts and late or back-dated alerts | Holds |
| EC-API-038 | low | Non-UUID path parameters and missing resources | Holds |

## Dashboard

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-UI-010 | critical | Double-click on Confirm rollback, or Approve then Reject in quick succession | Holds |
| EC-UI-001 | high | Re-investigate is blocked forever after an investigate job fails permanently | Fixed: API #7 |
| EC-UI-003 | high | Evidence fetched while the investigation is still running is cached as empty forever | Fixed: Dashboard #1 |
| EC-UI-008 | high | Proposal expires while the approval panel is open | Holds |
| EC-UI-011 | high | Network failure on the decision POST, then retry | Holds |
| EC-UI-016 | high | Viewer, and an operator demoted mid-session | Holds |
| EC-UI-002 | medium | Diagnosis says "Investigation running…" forever on an escalated incident whose job failed | Open |
| EC-UI-004 | medium | One failed background poll replaces the whole incident screen and discards the operator's decision in progress | Open |
| EC-UI-005 | medium | Supabase token refresh (hourly, and on tab wake) blanks the app to the loading skeleton and loses all local state | Open |
| EC-UI-006 | medium | Supabase JWKS endpoint unreachable makes the API answer 401, and the dashboard signs every operator out | Open |
| EC-UI-007 | medium | Clock skew between the operator's browser and the server mis-states the 10-minute countdown | Open |
| EC-UI-012 | medium | Reject is one click with no confirmation and no required reason | Open |
| EC-UI-013 | medium | After Re-investigate the detail screen stops polling and shows "Investigation pending…" until a manual reload | Open |
| EC-UI-014 | medium | After a rerun, the approval panel keeps showing the previous attempt's action and hides the new attempt's blocked reasons | Open |
| EC-UI-018 | medium | A 5xx on /v1/me at page load drops the operator onto the sign-in screen with no automatic retry | Open |
| EC-UI-009 | low | The 409 explanation vanishes as soon as the refresh it promises lands | Open |
| EC-UI-015 | low | Blocked reasons are not rendered word for word (the 'Blocked:' prefix is stripped) | Open |
| EC-UI-017 | low | A signed-in Google account that is not a registered operator is stuck on the sign-in screen with no way to switch account | Open |

## Configuration, infrastructure and operations

| ID | Severity | Lead | Status |
|---|---|---|---|
| EC-OPS-001 | critical | Hosted settings accept RUN_ADMIN=fake and TELEMETRY=fixture (and these are the defaults) | Fixed: Config #1 |
| EC-OPS-003 | critical | INTERNAL_AUTH=oidc with no OIDC_AUDIENCE and no OIDC_ALLOWED_EMAILS accepts any Google-signed ID token | Fixed: Config #2 |
| EC-OPS-036 | critical | deploy.yml (workflow_run) can run a fork PR's code with the deployer's credentials | Fixed: Infra #6 |
| EC-OPS-002 | high | Hosted settings accept MODEL=replay (the default) | Fixed: Worker #1 |
| EC-OPS-005 | high | Hosted settings accept JOB_DISPATCH=poll, or cloud_tasks with no queue/URLs/service account | Fixed: Config #2 |
| EC-OPS-009 | high | Jobs whose run outlives the lease are re-claimed forever, past max_attempts, with no escalation | Fixed: Jobs #1 |
| EC-OPS-012 | high | asyncpg prepared-statement cache breaks behind a transaction-mode pooler (Supavisor :6543 / PgBouncer) | Fixed: Config #5 |
| EC-OPS-016 | high | The app has no role of its own: it connects as the table owner | Known limit (infra/README.md "Known gaps": the app shares the owner role, so it could truncate the insert-only tables) |
| EC-OPS-021 | high | A Cloud Task that exhausts its 3 attempts burns its name, so the sweep cannot re-dispatch the job for about an hour | Fixed: Jobs #2, Jobs #3 |
| EC-OPS-032 | high | Dead-lettered alerts accumulate with no alert or consumer | Fixed: Infra #5 |
| EC-OPS-038 | high | The CI deployer identity can grant itself any role (projectIamAdmin + serviceAccountAdmin + secretmanager.admin) | Known limit (infra/README.md "Known gaps": production should split IAM out of CI) |
| EC-OPS-042 | high | Cloud Tasks reaching INTERNAL_ONLY worker/executor | Holds per the Cloud Run ingress docs (Cloud Tasks in the same project is internal on the default run.app URL, which Terraform uses); confirm on the first staging deploy |
| EC-OPS-004 | medium | MODEL=azure_openai without AZURE_OPENAI_API_KEY / AZURE_OPENAI_BASE_URL starts fine and fails only at the first incident | Open |
| EC-OPS-010 | medium | Connection pool exhaustion returns 500 (after 30 s), not 503 | Fixed: API #3 |
| EC-OPS-011 | medium | Worst-case connection count exceeds a free-tier Supabase/Neon direct connection limit | Not checked |
| EC-OPS-013 | medium | No statement_timeout, lock_timeout or idle_in_transaction_session_timeout | Fixed: DB #2 |
| EC-OPS-014 | medium | /health says ok while the database is unreachable; Cloud Run startup probe uses it | Open |
| EC-OPS-015 | medium | No check that the database is at the Alembic head the code expects | Open |
| EC-OPS-017 | medium | TRUNCATE (and trigger disable) bypasses the insert-only guard on audit_events and evidence | Open |
| EC-OPS-019 | medium | A migration that fails part-way leaves no partial schema | Holds |
| EC-OPS-020 | medium | Migrations run while the previous image is still serving (expand-first deploy) | Holds |
| EC-OPS-031 | medium | No /metrics summary endpoint; nothing reports queue depth, stuck or failed jobs | Open |
| EC-OPS-037 | medium | CI's terraform apply omits billing_account (and model/probe_schedule), so it plans away the budget created at bring-up | Open |
| EC-OPS-039 | medium | First bring-up order cannot succeed as written (images and secret versions don't exist yet) | Not checked |
| EC-OPS-041 | medium | IAM bindings for Google service agents may fail on a fresh project (agents are created lazily) | Not checked |
| EC-OPS-044 | medium | GitHub Actions are tag-pinned, not SHA-pinned, including the ones that receive id-token write | Open |
| EC-OPS-046 | medium | API maps database outages (connection refused/dropped, DNS failure) to 503 + Retry-After | Holds |
| EC-OPS-047 | medium | One non-GoogleAPICallError from CreateTask aborts the whole dispatch batch | Open |
| EC-OPS-048 | medium | No background work after the response on CPU-throttled Cloud Run (cpu_idle=true) | Holds |
| EC-OPS-049 | medium | Supabase JWKS fetch is synchronous inside the async request path | Not checked |
| EC-OPS-052 | medium | Worker and executor share one Cloud Tasks queue capped at 8 concurrent dispatches | Not checked |
| EC-OPS-056 | medium | Database backups and point-in-time recovery are outside the repo's control | Not checked |
| EC-OPS-006 | low | Numeric settings have no range validation (pool size, lease, poll interval, timeouts) | Open |
| EC-OPS-007 | low | Unparseable env values fail fast at startup (non-integer, comma-separated lists) | Holds |
| EC-OPS-008 | low | Secrets are not echoed by settings repr or startup validation errors | Holds |
| EC-OPS-018 | low | UPDATE and DELETE on audit_events and evidence are rejected by the trigger | Holds |
| EC-OPS-022 | low | Jobs created by the worker or executor wait for the next minute's sweep to be dispatched | Holds |
| EC-OPS-023 | low | Sweep dispatches at most 100 due jobs per run, sequentially | Not checked |
| EC-OPS-024 | low | Adding a column to a large audit_events (or any) table takes ACCESS EXCLUSIVE with no lock_timeout | Not checked |
| EC-OPS-025 | low | No retention for jobs, alert_events, audit_events, evidence; audit cannot be pruned at all | Open |
| EC-OPS-026 | low | Hot-query indexes - jobs due and incidents-by-state are indexed; unfiltered incident list and sweep action scans are not | Not checked |
| EC-OPS-027 | low | Naive datetimes are bound as the process's local time zone, not UTC | Open |
| EC-OPS-028 | low | Worker and executor answer 500 (not 503) when Postgres is down; Cloud Tasks retries only 3 times | Open |
| EC-OPS-029 | low | Shutdown - worker/executor never dispose the engine; in-flight requests get Cloud Run's 10 s SIGTERM grace | Holds |
| EC-OPS-030 | low | Containers run as a non-root user; base images are tag-pinned, not digest-pinned | Holds |
| EC-OPS-033 | low | Stdlib and uvicorn log lines are plain text, not JSON with severity | Open |
| EC-OPS-034 | low | API requests carry no correlation id or Cloud Trace id in logs | Open |
| EC-OPS-035 | low | FastAPI /docs and /openapi.json are public on the internet-facing rr-api | Open |
| EC-OPS-040 | low | Worker always mounts rr-azure-openai-key, even with MODEL=gemini | Not checked |
| EC-OPS-043 | low | Probe runs every minute forever instead of only while an incident is VERIFYING | Open |
| EC-OPS-045 | low | Missing or empty SUPABASE_JWKS_URL in a hosted deploy fails closed at startup | Holds |
| EC-OPS-050 | low | Secrets mounted at version "latest" are read only at instance start | Not checked |
| EC-OPS-051 | low | Python images are 400-480 MB and ship fixtures, eval and sim sources | Holds |
| EC-OPS-053 | low | Error text stored in jobs.last_error and logged with tracebacks is not scrubbed | Not checked |
| EC-OPS-054 | low | Overlapping sweeps (Scheduler retry or slow run) contend on the same job rows | Not checked |
| EC-OPS-055 | low | ORM models and migrations cannot drift (alembic check in CI) | Holds |
