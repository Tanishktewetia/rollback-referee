# `terraform test` against a mocked Google provider: every resource in this directory is
# planned and "applied" in memory, with no credentials and no cloud calls. The assertions
# pin the security boundary the design depends on, so a later edit can't widen it silently.
# Run: terraform init -backend=false && terraform test   (see infra/README.md)

mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "123456789012" }
  }
}

# Each service account gets a distinct, well-formed identity, so "only X may ..." asserts mean something.
override_resource {
  target = google_service_account.api
  values = {
    email = "sa-api@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-api@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.worker
  values = {
    email = "sa-worker@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-worker@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.executor
  values = {
    email = "sa-executor@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-executor@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.invoker
  values = {
    email = "sa-invoker@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-invoker@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.dashboard
  values = {
    email = "sa-dashboard@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-dashboard@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.checkout
  values = {
    email = "sa-checkout@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-checkout@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.probe
  values = {
    email = "sa-probe@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-probe@rr-staging-test.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.deployer
  values = {
    email = "sa-deployer@rr-staging-test.iam.gserviceaccount.com"
    name  = "projects/rr-staging-test/serviceAccounts/sa-deployer@rr-staging-test.iam.gserviceaccount.com"
  }
}

variables {
  supabase_jwks_url = "https://test.example.com/auth/v1/.well-known/jwks.json"
  project_id        = "rr-staging-test"
  billing_account   = "000000-000000-000000"
}

run "executor_is_the_only_identity_that_can_change_checkout" {
  assert {
    condition     = google_cloud_run_v2_service_iam_member.executor_updates_checkout.role == "roles/run.developer"
    error_message = "the executor's write role changed"
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.executor_updates_checkout.name == google_cloud_run_v2_service.checkout.name
    error_message = "run.developer must be bound on the checkout service only, never project-wide"
  }
  assert {
    condition     = google_project_iam_member.executor_read.role == "roles/run.viewer"
    error_message = "the executor's only project-level role must be run.viewer"
  }
  assert {
    condition     = google_artifact_registry_repository_iam_member.executor_reads_checkout_images.role == "roles/artifactregistry.reader"
    error_message = "Cloud Run refuses a traffic update from a caller that cannot read the service's image"
  }
  assert {
    condition     = google_artifact_registry_repository_iam_member.executor_reads_checkout_images.member == "serviceAccount:${google_service_account.executor.email}"
    error_message = "the image read grant belongs to the executor"
  }
}

run "worker_reads_telemetry_and_writes_nothing" {
  assert {
    condition = toset([for m in google_project_iam_member.worker_read : m.role]) == toset([
      "roles/monitoring.viewer", "roles/logging.viewer", "roles/run.viewer",
    ])
    error_message = "with MODEL=azure_openai the worker gets exactly the three viewer roles"
  }
}

run "gemini_adds_only_vertex_user" {
  variables {
    model = "gemini"
  }
  assert {
    condition = toset([for m in google_project_iam_member.worker_read : m.role]) == toset([
      "roles/monitoring.viewer", "roles/logging.viewer", "roles/run.viewer", "roles/aiplatform.user",
    ])
    error_message = "with MODEL=gemini the worker gets the viewer roles plus aiplatform.user, nothing else"
  }
}

run "worker_and_executor_are_not_reachable_from_the_internet" {
  assert {
    condition     = google_cloud_run_v2_service.app["rr-worker"].ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY"
    error_message = "the worker must only accept internal traffic (Cloud Tasks)"
  }
  assert {
    condition     = google_cloud_run_v2_service.app["rr-executor"].ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY"
    error_message = "the executor must only accept internal traffic (Cloud Tasks)"
  }
  assert {
    condition     = alltrue([for k, m in google_cloud_run_v2_service_iam_member.invoker : m.member != "allUsers"])
    error_message = "internal routes are invoked by the invoker service account only"
  }
}

run "public_services_are_exactly_the_intended_ones" {
  assert {
    condition = toset(concat(
      [google_cloud_run_v2_service_iam_member.api_public.name, google_cloud_run_v2_service_iam_member.dashboard_public.name],
      [for m in google_cloud_run_v2_service_iam_member.demo_public : m.name],
      )) == toset([
      "rr-api", google_cloud_run_v2_service.dashboard.name,
      google_cloud_run_v2_service.checkout.name, google_cloud_run_v2_service.payments_stub.name,
    ])
    error_message = "allUsers may invoke only the API (token-checked), the dashboard and the demo services"
  }
}

run "secrets_reach_only_their_readers" {
  assert {
    condition     = google_secret_manager_secret_iam_member.model_key.member == "serviceAccount:${google_service_account.worker.email}"
    error_message = "only the worker may read the model key"
  }
  assert {
    condition     = toset(keys(google_secret_manager_secret_iam_member.db_url)) == toset(["api", "worker", "executor"])
    error_message = "the database URL is readable by api, worker and executor only"
  }
}

run "production_settings_are_not_local_ones" {
  assert {
    condition = alltrue([for s in google_cloud_run_v2_service.app : alltrue([
      for name in ["OIDC_AUDIENCE", "OIDC_ALLOWED_EMAILS", "CLOUD_TASKS_QUEUE", "WORKER_URL", "EXECUTOR_URL", "TASKS_SERVICE_ACCOUNT"] :
      length([for e in s.template[0].containers[0].env : e if e.name == name && e.value != null && e.value != ""]) == 1
    ])])
    error_message = "Settings refuses to start a hosted service without its OIDC audience, caller list and Cloud Tasks settings."
  }
  assert {
    condition = alltrue([for s in google_cloud_run_v2_service.app : alltrue([
      for expected in ["AUTH_MODE=supabase", "SUPABASE_JWKS_URL=${var.supabase_jwks_url}", "TELEMETRY=gcp", "RUN_ADMIN=gcp"] :
      contains([for e in s.template[0].containers[0].env : "${e.name}=${e.value == null ? "" : e.value}"], expected)
    ])])
    error_message = "Every app loads shared Settings and must pass the hosted adapter and auth checks."
  }
  assert {
    condition     = alltrue([for k, s in google_cloud_run_v2_service.app : contains([for e in s.template[0].containers[0].env : "${e.name}=${e.value == null ? "" : e.value}"], "APP_ENV=staging")])
    error_message = "every referee service runs with APP_ENV=staging, which refuses dev auth and sim adapters"
  }
  assert {
    condition     = alltrue([for k, s in google_cloud_run_v2_service.app : contains([for e in s.template[0].containers[0].env : "${e.name}=${e.value == null ? "" : e.value}"], "INTERNAL_AUTH=oidc")])
    error_message = "internal routes must require OIDC in staging"
  }
  assert {
    condition     = alltrue([for k, s in google_cloud_run_v2_service.app : contains([for e in s.template[0].containers[0].env : "${e.name}=${e.value == null ? "" : e.value}"], "JOB_LEASE_S=300")])
    error_message = "every service must lease jobs for longer than its slowest handler"
  }
  assert {
    condition     = google_cloud_run_v2_service.app["rr-api"].template[0].max_instance_request_concurrency == 40 && google_cloud_run_v2_service.app["rr-api"].template[0].scaling[0].max_instance_count == 3
    error_message = "the API's capacity (40 x 3) is what the load tests were sized against"
  }
}

run "alerts_are_pushed_with_oidc_and_dead_lettered" {
  assert {
    condition     = google_pubsub_subscription.alerts_push.push_config[0].oidc_token[0].service_account_email == google_service_account.invoker.email
    error_message = "Pub/Sub must sign pushes as the invoker"
  }
  assert {
    condition     = google_pubsub_subscription.alerts_push.dead_letter_policy[0].max_delivery_attempts == 10
    error_message = "undeliverable alerts go to the dead-letter topic after 10 attempts"
  }
}

run "deploys_only_from_main_of_this_repo" {
  assert {
    condition     = strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, "refs/heads/main") && strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, var.github_repository)
    error_message = "Workload Identity Federation must be limited to main of this repository"
  }
  assert {
    # EC-OPS-036: a workflow_run job for a fork's pull request also carries ref main.
    condition     = strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, "assertion.event_name == \"push\"") && strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, "/.github/workflows/deploy.yml@refs/heads/main")
    error_message = "only the deploy workflow, run for a push to main, may impersonate the deployer"
  }
}

run "budget_alert_exists_when_billing_is_set" {
  assert {
    condition     = length(google_billing_budget.staging) == 1 && google_billing_budget.staging[0].amount[0].specified_amount[0].units == "25"
    error_message = "a $25 monthly budget alert is created"
  }
  assert {
    # CI applies this directory too; without the role its plan can't read the budget.
    condition     = google_billing_account_iam_member.deployer_budgets[0].role == "roles/billing.costsManager" && google_billing_account_iam_member.deployer_budgets[0].billing_account_id == "000000-000000-000000"
    error_message = "the deployer can manage budgets on that billing account, and nothing more"
  }
  assert {
    condition     = contains(keys(google_project_service.apis), "cloudbilling.googleapis.com")
    error_message = "granting a role on the billing account needs the Cloud Billing API"
  }
}

run "budget_is_in_the_billing_accounts_currency" {
  # Google rejects a budget whose currency differs from the billing account's.
  variables {
    budget_currency = "INR"
    monthly_budget  = 2000
  }
  assert {
    condition     = google_billing_budget.staging[0].amount[0].specified_amount[0].currency_code == "INR" && google_billing_budget.staging[0].amount[0].specified_amount[0].units == "2000"
    error_message = "the budget uses budget_currency and monthly_budget"
  }
}

run "no_budget_without_a_billing_account" {
  variables {
    billing_account = ""
  }
  assert {
    condition     = length(google_billing_budget.staging) == 0
    error_message = "the budget is skipped when no billing account is given"
  }
  assert {
    condition     = length(google_billing_account_iam_member.deployer_budgets) == 0
    error_message = "the deployer gets no billing role when there is no budget"
  }
}

run "deployer_cannot_impersonate_every_account" {
  assert {
    condition     = !contains([for m in google_project_iam_member.deployer : m.role], "roles/iam.serviceAccountUser")
    error_message = "serviceAccountUser must be granted per service account, never project-wide"
  }
  assert {
    condition     = toset(keys(google_service_account_iam_member.deployer_acts_as)) == toset(["api", "worker", "executor", "invoker", "dashboard", "checkout", "probe"])
    error_message = "the deployer acts as exactly the runtime identities it deploys"
  }
}

run "database_connections_fit_the_budget" {
  command = plan

  assert {
    condition     = local.db_worst_case <= var.db_connection_budget
    error_message = "at max scale the referee could exceed the database's connection budget"
  }
  assert {
    condition = alltrue([for k, s in google_cloud_run_v2_service.app : alltrue([
      for name in ["DB_POOL_SIZE", "DB_MAX_OVERFLOW"] :
      contains([for e in s.template[0].containers[0].env : e.name], name)
    ])])
    error_message = "every referee service gets its pool size from Terraform"
  }
}

run "a_budget_too_small_is_refused_at_plan_time" {
  command = plan

  variables {
    db_connection_budget = 20
  }

  expect_failures = [google_cloud_run_v2_service.app]
}

run "dead_lettered_alerts_page_a_human" {
  # EC-OPS-032: an alert that dead-letters is an incident nobody investigates.
  variables {
    oncall_email = "oncall@example.com"
  }
  assert {
    condition     = strcontains(google_monitoring_alert_policy.alerts_dead_lettered.conditions[0].condition_threshold[0].filter, "rr-alerts-dlq-hold") && google_monitoring_alert_policy.alerts_dead_lettered.conditions[0].condition_threshold[0].threshold_value == 0
    error_message = "any message held in the dead-letter subscription raises an alert"
  }
  assert {
    condition     = length(google_monitoring_alert_policy.alerts_dead_lettered.notification_channels) == 1 && google_monitoring_alert_policy.alerts_dead_lettered.notification_channels[0] == google_monitoring_notification_channel.oncall[0].id
    error_message = "the dead-letter alert goes to the on-call email, not back into the referee's own intake"
  }
}

run "terraform_can_build_on_a_new_project" {
  # A new project has neither API, and the first apply failed without them.
  assert {
    condition     = contains(keys(google_project_service.apis), "cloudresourcemanager.googleapis.com") && contains(keys(google_project_service.apis), "iam.googleapis.com")
    error_message = "the APIs Terraform itself depends on are managed too"
  }
}
