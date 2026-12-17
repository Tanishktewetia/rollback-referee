# One identity per job, each with only what that job needs. The executor's service
# account is the only identity that can change checkout's traffic.

resource "google_service_account" "api" {
  account_id   = "sa-api"
  display_name = "Rollback Referee API (alert intake, operator API, sweep, Cloud Tasks dispatch)"
}

resource "google_service_account" "worker" {
  account_id   = "sa-worker"
  display_name = "Rollback Referee worker (investigation, verification): read-only telemetry"
}

resource "google_service_account" "executor" {
  account_id   = "sa-executor"
  display_name = "Rollback Referee executor: may update the checkout service, nothing else"
}

resource "google_service_account" "invoker" {
  account_id   = "sa-invoker"
  display_name = "Signs OIDC tokens for Pub/Sub push, Cloud Tasks and Cloud Scheduler"
}

resource "google_service_account" "dashboard" {
  account_id   = "sa-dashboard"
  display_name = "Rollback Referee dashboard: serves static files, holds no roles"
}

resource "google_service_account" "checkout" {
  account_id   = "sa-checkout"
  display_name = "Runtime identity of the demo checkout and payments-stub services"
}

resource "google_service_account" "probe" {
  account_id   = "sa-probe"
  display_name = "Business probe job"
}

# --- worker: read telemetry, never write
resource "google_project_iam_member" "worker_read" {
  for_each = toset(concat(
    ["roles/monitoring.viewer", "roles/logging.viewer", "roles/run.viewer"],
    var.model == "gemini" ? ["roles/aiplatform.user"] : [],
  ))
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.worker.email}"
}

# --- executor: read run metadata, and update only checkout (resource-level binding)
resource "google_project_iam_member" "executor_read" {
  project = var.project_id
  role    = "roles/run.viewer"
  member  = "serviceAccount:${google_service_account.executor.email}"
}

resource "google_cloud_run_v2_service_iam_member" "executor_updates_checkout" {
  name     = google_cloud_run_v2_service.checkout.name
  location = var.region
  role     = "roles/run.developer"
  member   = "serviceAccount:${google_service_account.executor.email}"
}

# Updating a service (even traffic only) needs actAs on its runtime identity.
resource "google_service_account_iam_member" "executor_acts_as_checkout" {
  service_account_id = google_service_account.checkout.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.executor.email}"
}

# Cloud Run checks that whoever updates a service can read its image, so a traffic-only
# update fails with a 403 on artifactregistry.repositories.downloadArtifacts without this.
# Bound on the one repository the watched service's images live in.
resource "google_artifact_registry_repository_iam_member" "executor_reads_checkout_images" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.executor.email}"
}

# --- api: enqueue Cloud Tasks that carry the invoker's OIDC token
resource "google_project_iam_member" "api_enqueue" {
  project = var.project_id
  role    = "roles/cloudtasks.enqueuer"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_service_account_iam_member" "api_acts_as_invoker" {
  service_account_id = google_service_account.invoker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.api.email}"
}

# --- secrets, per reader
resource "google_secret_manager_secret_iam_member" "db_url" {
  for_each = {
    api      = google_service_account.api.email
    worker   = google_service_account.worker.email
    executor = google_service_account.executor.email
  }
  secret_id = google_secret_manager_secret.secret["rr-database-url"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${each.value}"
}

resource "google_secret_manager_secret_iam_member" "model_key" {
  secret_id = google_secret_manager_secret.secret["rr-azure-openai-key"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.worker.email}"
}

# --- invoker: may call the internal routes of api, worker and executor
resource "google_cloud_run_v2_service_iam_member" "invoker" {
  for_each = {
    api      = google_cloud_run_v2_service.app["rr-api"].name
    worker   = google_cloud_run_v2_service.app["rr-worker"].name
    executor = google_cloud_run_v2_service.app["rr-executor"].name
  }
  name     = each.value
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.invoker.email}"
}

# The API is public at the network level; every route checks a token itself
# (operator JWT, or the invoker's OIDC token on /internal/*).
resource "google_cloud_run_v2_service_iam_member" "api_public" {
  name     = google_cloud_run_v2_service.app["rr-api"].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# The dashboard is static files plus a /v1 proxy to the API; the API checks the JWT.
resource "google_cloud_run_v2_service_iam_member" "dashboard_public" {
  name     = google_cloud_run_v2_service.dashboard.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# The demo services take public traffic from the load generator.
resource "google_cloud_run_v2_service_iam_member" "demo_public" {
  for_each = {
    checkout = google_cloud_run_v2_service.checkout.name
    payments = google_cloud_run_v2_service.payments_stub.name
  }
  name     = each.value
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# --- probe job: scheduled by the invoker, logs its result
resource "google_cloud_run_v2_job_iam_member" "probe_runner" {
  name     = google_cloud_run_v2_job.probe.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.invoker.email}"
}

# --- Google service agents: Pub/Sub signs push tokens; Monitoring publishes alerts
resource "google_service_account_iam_member" "pubsub_signs_as_invoker" {
  service_account_id = google_service_account.invoker.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${local.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_topic_iam_member" "monitoring_publishes_alerts" {
  topic  = google_pubsub_topic.alerts.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:service-${local.number}@gcp-sa-monitoring-notification.iam.gserviceaccount.com"
}

resource "google_pubsub_topic_iam_member" "dlq_publisher" {
  topic  = google_pubsub_topic.alerts_dlq.id
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:service-${local.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_subscription_iam_member" "dlq_subscriber" {
  subscription = google_pubsub_subscription.alerts_push.id
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:service-${local.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}
