# Infra: hosted staging on Google Cloud

One project, one region (`us-central1`), everything scale-to-zero. `terraform validate`
runs in CI; nothing here has been applied from this repository yet, so treat the first
apply as a bring-up, not a redeploy.

| File | What it creates |
|---|---|
| `run.tf` | Cloud Run services `rr-api` (public, auth in the app), `rr-worker` and `rr-executor` (internal ingress, reachable from Cloud Tasks only), `rr-dashboard` (nginx serving the built UI and proxying `/v1` to `rr-api`, under a service account with no roles), the demo `checkout` and `payments-stub`, and the `rr-probe` job |
| `iam.tf` | One service account per job. `sa-worker` can only read telemetry. `sa-executor` holds `run.developer` **on the checkout service only** (a resource-level binding), so it is the one identity that can change checkout's traffic. `sa-invoker` signs the OIDC tokens on every Google-originated call. |
| `alerting.tf` | The `checkout_requests` log-based counter (labels `status_class`, `revision`), the "5xx ratio above 2% for 2 minutes" alert policy, and Monitoring -> Pub/Sub -> push subscription (OIDC) -> `/internal/alerts/pubsub`, with a dead-letter topic after 10 attempts |
| `jobs.tf` | The Cloud Tasks queue that wakes the worker and executor, and Cloud Scheduler for the sweep and the business probe (every minute) |
| `services.tf` | APIs, Artifact Registry, and Secret Manager containers for `rr-database-url` and `rr-azure-openai-key` (values are added by hand, never through Terraform state) |
| `github.tf` | Workload Identity Federation for GitHub Actions: only `main` of this repository can impersonate `sa-deployer`. No JSON key exists. |
| `budget.tf` | A billing budget alert (default $25/month) when `billing_account` is set |

## Bring-up

```bash
gcloud config set project <project>
gsutil mb -l us-central1 gs://<project>-tfstate
cd infra
cp staging.tfvars.example staging.tfvars   # fill in
terraform init -backend-config="bucket=<project>-tfstate"
terraform apply -var-file=staging.tfvars -var=image_tag=<sha already pushed>
printf %s "$DATABASE_URL"         | gcloud secrets versions add rr-database-url --data-file=-
printf %s "$AZURE_OPENAI_API_KEY" | gcloud secrets versions add rr-azure-openai-key --data-file=-
```

Then set the GitHub repository variables `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER` and
`GCP_DEPLOYER_SA` from `terraform output`, plus `SUPABASE_URL`, `SUPABASE_ANON_KEY` and
`SUPABASE_JWKS_URL` from the Supabase project (the URL and anon key are public values that
get compiled into the dashboard bundle). From then on `.github/workflows/deploy.yml`
builds the images, runs the migrations as a Cloud Run job and applies Terraform after
every green CI run on `main`.

## Known gaps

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
