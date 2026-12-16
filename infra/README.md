# Infra: hosted staging on Google Cloud

One project, one region (`us-central1`), everything scale-to-zero. `terraform validate`
runs in CI; nothing here has been applied from this repository yet, so treat the first
apply as a bring-up, not a redeploy.

| File | What it creates |
|---|---|
| `run.tf` | Cloud Run services `rr-api` (public, auth in the app), `rr-worker` and `rr-executor` (internal ingress, reachable from Cloud Tasks only), `rr-dashboard` (nginx serving the built UI and proxying `/v1` to `rr-api`, under a service account with no roles), the demo `checkout` and `payments-stub`, and the `rr-probe` job |
| `iam.tf` | One service account per job. `sa-worker` can only read telemetry. `sa-executor` holds `run.developer` **on the checkout service only** (a resource-level binding), so it is the one identity that can change checkout's traffic. `sa-invoker` signs the OIDC tokens on every Google-originated call. |
| `alerting.tf` | The `checkout_requests` log-based counter (labels `status_class`, `revision`), the "5xx ratio above 2% for 2 minutes" alert policy, and Monitoring -> Pub/Sub -> push subscription (OIDC) -> `/internal/alerts/pubsub`, with a dead-letter topic after 10 attempts. Any message held there raises an alert to `oncall_email` |
| `jobs.tf` | The Cloud Tasks queue that wakes the worker and executor, and Cloud Scheduler for the sweep and the business probe (every minute) |
| `services.tf` | APIs, Artifact Registry, and Secret Manager containers for `rr-database-url` and `rr-azure-openai-key` (values are added by hand, never through Terraform state) |
| `github.tf` | Workload Identity Federation for GitHub Actions: only `main` of this repository can impersonate `sa-deployer`. No JSON key exists. |
| `budget.tf` | A billing budget alert (default 25 a month, in `budget_currency`, which must be the billing account's currency) when `billing_account` is set |

## Testing without a cloud account

Nothing here has been applied, because applying creates billable resources in a real
project and needs that project's credentials. What runs instead, locally and in CI:

```bash
cd infra
terraform init -backend=false && terraform validate
terraform test                       # tests/staging.tftest.hcl, mocked Google provider
docker run --rm -v "$PWD":/w:ro aquasec/trivy:0.77.0 config --severity MEDIUM,HIGH,CRITICAL /w
```

`terraform test` plans and "applies" every resource against a mocked provider, with no
credentials and no network calls to Google. Its 12 runs pin the security boundary:

- only the executor can change checkout's traffic, and only on that one service
- the worker gets read roles only
- the worker and executor take internal traffic only
- exactly four services are public
- each secret reaches only its readers
- every service runs with `APP_ENV=staging` and OIDC on internal routes
- alerts are pushed with OIDC and dead-lettered
- deploys come only from `main` of this repository
- the deployer acts only as the runtime identities it deploys
- the budget alert exists

A mutated copy (a write role added to the worker, the executor opened to the internet)
fails 3 of those runs, so the assertions are not vacuous. A mocked provider can't prove
that Google accepts the configuration; only the first apply can.

Trivy reports no misconfigurations at any severity. Its one finding,
project-wide `iam.serviceAccountUser` on the deployer, was fixed by granting it per
service account.

## Bring-up

```bash
gcloud config set project <project>
# Terraform can't turn on the APIs it needs to read the project and create accounts.
gcloud services enable cloudresourcemanager.googleapis.com iam.googleapis.com
gsutil mb -l us-central1 gs://<project>-tfstate
cd infra
cp staging.tfvars.example staging.tfvars   # fill in
terraform init -backend-config="bucket=<project>-tfstate"
terraform apply -var-file=staging.tfvars -var=image_tag=<sha already pushed>
printf %s "$DATABASE_URL"         | gcloud secrets versions add rr-database-url --data-file=-
printf %s "$AZURE_OPENAI_API_KEY" | gcloud secrets versions add rr-azure-openai-key --data-file=-
```

For Supabase, `DATABASE_URL` is the **session** pooler (`postgresql+asyncpg://...pooler.supabase.com:5432/postgres`):
the direct host is IPv6-only, which Cloud Run can't reach by default, and the transaction
pooler on port 6543 breaks asyncpg's prepared statements, so the services refuse it.

Then set:

- repository variables (the deploy job's `if` reads them before its environment loads):
  `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER` and `GCP_DEPLOYER_SA` from
  `terraform output`; `BUDGET_CURRENCY` and `MONTHLY_BUDGET` as in `staging.tfvars`;
  `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_JWKS_URL` from the Supabase project
  (the URL and anon key are public values compiled into the dashboard bundle)
- repository secrets, which ci.yml passes to the deploy workflow by name (a called
  workflow gets no other secrets, its environment's included): `BILLING_ACCOUNT`,
  `ONCALL_EMAIL` and `AZURE_OPENAI_BASE_URL`. Deploy stops before Terraform if any is empty. Actions logs of
  a public repository are public and only secrets are masked, and Terraform prints the
  email and billing account in its plan. Without `BILLING_ACCOUNT`, CI's apply removes the
  budget; without `ONCALL_EMAIL`, the dead-letter alert has no one to tell.

From then on CI calls `.github/workflows/deploy.yml` after every green run for a push to
`main` (never for a pull request, forks included): it builds the images, runs the
migrations as a Cloud Run job and applies Terraform.

## Operators

Signing in with Google only proves who someone is; the role comes from the `operators`
table, keyed on the Supabase user ID. After a person signs in once (the dashboard then
says the account has no access), give them a role in the Supabase SQL editor:

```sql
INSERT INTO operators (id, subject, email, role)
SELECT gen_random_uuid(), id::text, email, 'operator'   -- or 'viewer'
FROM auth.users WHERE email = 'person@example.com'
ON CONFLICT (subject) DO UPDATE SET role = excluded.role;
```

Delete the row to take the role away; the API sees the change on the next request.

## Replaying dead-lettered alerts

An alert Pub/Sub couldn't deliver in 10 attempts is kept in `rr-alerts-dlq-hold` for 7
days, and the "alerts dead-lettered" policy emails `oncall_email`. Fix the cause first
(check `rr-api` logs for the push errors), then publish the held messages back to the
alerts topic and acknowledge them. A republished message gets a new message ID, but
intake keeps one incident per alert key, so replaying an open for an incident that is
already live only records a duplicate open.

```bash
gcloud pubsub subscriptions pull rr-alerts-dlq-hold --limit=100 --format=json > dlq.json
jq -r '.[].message.data' dlq.json | while read -r data; do
  printf %s "$data" | base64 -d | gcloud pubsub topics publish rr-alerts --message=-
done
gcloud pubsub subscriptions ack rr-alerts-dlq-hold --ack-ids="$(jq -r '[.[].ackId] | join(",")' dlq.json)"
```

## Known gaps

- The deployer holds `resourcemanager.projectIamAdmin` so that `terraform apply` from CI can
  manage the IAM bindings above. That role can grant any role, so whoever can push to `main`
  effectively controls the project's IAM. For production, split it: CI runs `terraform plan`
  only, and a person applies IAM changes, or IAM lives in a separate bootstrap configuration
  applied by hand.
- The API, worker, executor and the `rr-migrate` job all use the one `rr-database-url`,
  so the app connects as the role that owns every table. The insert-only rule on
  `audit_events` and `evidence` is enforced by row triggers, which stop UPDATE and DELETE
  from any role, but the owner can still `TRUNCATE` those tables or disable the triggers.
  For production, give migrations their own owner role and secret, and connect the app as
  a role with SELECT, INSERT and UPDATE on the working tables, SELECT and INSERT only on
  `audit_events` and `evidence`, and USAGE on their sequences (`audit_event_seq`). Run the
  whole test suite as that role before switching, so a missing grant shows up in CI and
  not on the first incident.
- The checkout service's revisions and traffic are owned by deploys and by the executor,
  so Terraform creates it once and ignores later changes to its template and traffic.
- `rr-api`, `rr-dashboard` and the demo services allow unauthenticated invocations at the network level:
  the API checks an operator JWT or an OIDC token on every route, and the demo services
  are deliberately public so a load generator can reach them.
- The probe runs every minute, incident or not. Pausing it outside VERIFYING (as the plan
  suggests) would cut a few dollars a month and is not done yet.
- The dashboard's nginx re-resolves the API host through the nameserver in the
  container's `/etc/resolv.conf`. That is verified under compose (it survives the API
  container being recreated) but not yet on Cloud Run.
