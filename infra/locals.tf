locals {
  number   = data.google_project.this.number
  registry = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"

  # Cloud Run URLs are deterministic, which breaks the cycle between "the API needs the
  # worker's URL" and "the worker needs the API's audience".
  url = { for s in ["rr-api", "rr-worker", "rr-executor", "rr-dashboard", "checkout", "payments-stub"] :
    s => "https://${s}-${local.number}.${var.region}.run.app"
  }

  queue_id = "projects/${var.project_id}/locations/${var.region}/queues/${google_cloud_tasks_queue.jobs.name}"

  # Settings shared by api, worker and executor (see rr_common.settings).
  common_env = {
    APP_ENV      = "staging"
    LOG_LEVEL    = "INFO"
    TELEMETRY    = "gcp"
    RUN_ADMIN    = "gcp"
    JOB_DISPATCH = "cloud_tasks"
    # Longer than the slowest handler (two model budgets plus reads), and equal to the
    # Cloud Run request timeout, after which the request is gone anyway.
    JOB_LEASE_S = "300"
    # All three services validate the same hosted Settings at startup.
    AUTH_MODE             = "supabase"
    SUPABASE_JWKS_URL     = var.supabase_jwks_url
    INTERNAL_AUTH         = "oidc"
    CLOUD_TASKS_QUEUE     = local.queue_id
    WORKER_URL            = local.url["rr-worker"]
    EXECUTOR_URL          = local.url["rr-executor"]
    TASKS_SERVICE_ACCOUNT = google_service_account.invoker.email
    OIDC_ALLOWED_EMAILS   = jsonencode([google_service_account.invoker.email])
    GOOGLE_CLOUD_PROJECT  = var.project_id
    GOOGLE_CLOUD_LOCATION = var.region
  }
}
