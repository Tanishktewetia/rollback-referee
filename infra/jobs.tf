# Cloud Tasks wakes the worker and executor for one job id; Cloud Scheduler runs the
# sweep (the safety net under every job) and the business probe every minute.

resource "google_cloud_tasks_queue" "jobs" {
  name     = "rr-jobs"
  location = var.region
  rate_limits {
    max_dispatches_per_second = 10
    max_concurrent_dispatches = 8
  }
  retry_config {
    # Postgres owns retries (attempts, backoff, leases); a lost task is re-dispatched by
    # the next sweep, so Cloud Tasks only retries transport failures briefly.
    max_attempts = 3
    min_backoff  = "2s"
    max_backoff  = "30s"
  }
  depends_on = [google_project_service.apis]
}

resource "google_cloud_scheduler_job" "sweep" {
  name             = "rr-sweep"
  region           = var.region
  schedule         = "* * * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "60s"
  http_target {
    http_method = "POST"
    uri         = "${local.url["rr-api"]}/internal/sweep"
    oidc_token {
      service_account_email = google_service_account.invoker.email
      audience              = local.url["rr-api"]
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_cloud_scheduler_job" "probe" {
  name             = "rr-probe"
  region           = var.region
  schedule         = var.probe_schedule
  time_zone        = "Etc/UTC"
  attempt_deadline = "60s"
  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/${google_cloud_run_v2_job.probe.id}:run"
    oauth_token {
      service_account_email = google_service_account.invoker.email
    }
  }
}
