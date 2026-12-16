# Cloud Run: the three Rollback Referee services, the dashboard, the demo checkout pair,
# the probe job.

locals {
  apps = {
    "rr-api" = {
      sa          = google_service_account.api.email
      args        = ["uvicorn", "--factory", "rr_api.main:app", "--host", "0.0.0.0", "--port", "8080"]
      ingress     = "INGRESS_TRAFFIC_ALL"
      concurrency = 40
      db_pool     = 4
      db_overflow = 4
      env = {
        CORS_ORIGINS  = jsonencode(compact([local.url["rr-dashboard"], var.dashboard_origin]))
        OIDC_AUDIENCE = local.url["rr-api"]
      }
      secrets = { DATABASE_URL = "rr-database-url" }
    }
    "rr-worker" = {
      sa          = google_service_account.worker.email
      args        = ["uvicorn", "--factory", "rr_worker.main:app", "--host", "0.0.0.0", "--port", "8080"]
      ingress     = "INGRESS_TRAFFIC_INTERNAL_ONLY" # Cloud Tasks only
      concurrency = 4
      db_pool     = 2
      db_overflow = 2
      env = {
        MODEL                 = var.model
        AZURE_OPENAI_BASE_URL = var.azure_openai_base_url
        OIDC_AUDIENCE         = local.url["rr-worker"]
      }
      secrets = {
        DATABASE_URL         = "rr-database-url"
        AZURE_OPENAI_API_KEY = "rr-azure-openai-key"
      }
    }
    "rr-executor" = {
      sa          = google_service_account.executor.email
      args        = ["uvicorn", "--factory", "rr_executor.main:app", "--host", "0.0.0.0", "--port", "8080"]
      ingress     = "INGRESS_TRAFFIC_INTERNAL_ONLY"
      concurrency = 4
      db_pool     = 2
      db_overflow = 2
      env         = { OIDC_AUDIENCE = local.url["rr-executor"] }
      secrets     = { DATABASE_URL = "rr-database-url" }
    }
  }
  max_instances = 3
  # Every instance of every service at its full pool plus overflow.
  db_worst_case = sum([for a in local.apps : local.max_instances * (a.db_pool + a.db_overflow)])
  image = {
    "rr-api"      = "${local.registry}/api:${var.image_tag}"
    "rr-worker"   = "${local.registry}/worker:${var.image_tag}"
    "rr-executor" = "${local.registry}/executor:${var.image_tag}"
  }
}

resource "google_cloud_run_v2_service" "app" {
  for_each            = local.apps
  name                = each.key
  location            = var.region
  ingress             = each.value.ingress
  deletion_protection = false

  template {
    service_account                  = each.value.sa
    max_instance_request_concurrency = each.value.concurrency
    timeout                          = "300s"
    scaling {
      min_instance_count = 0
      max_instance_count = local.max_instances
    }
    containers {
      image = local.image[each.key]
      args  = each.value.args
      ports {
        container_port = 8080
      }
      resources {
        limits = { cpu = "1", memory = "512Mi" }
        # Background polling is off in Cloud Run (JOB_DISPATCH=cloud_tasks), so CPU can
        # be throttled between requests.
        cpu_idle = true
      }
      dynamic "env" {
        for_each = merge(local.common_env, each.value.env, {
          SERVICE_NAME    = each.key
          DB_POOL_SIZE    = tostring(each.value.db_pool)
          DB_MAX_OVERFLOW = tostring(each.value.db_overflow)
        })
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = each.value.secrets
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.secret[env.value].secret_id
              version = "latest"
            }
          }
        }
      }
      startup_probe {
        http_get {
          path = "/health"
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.db_url,
    google_secret_manager_secret_iam_member.model_key,
  ]

  lifecycle {
    # Service-level scaling is unset here; the API reports it back as zeros, which
    # otherwise shows as a change on every plan.
    ignore_changes = [scaling]
    precondition {
      condition     = local.db_worst_case <= var.db_connection_budget
      error_message = "At max scale the referee could open more database connections than db_connection_budget allows: lower db_pool/db_overflow or max_instances."
    }
  }
}

# --- the operator dashboard: nginx serving the built app and proxying /v1 to the API,
# so the browser stays on one origin.
resource "google_cloud_run_v2_service" "dashboard" {
  name                = "rr-dashboard"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account                  = google_service_account.dashboard.email
    max_instance_request_concurrency = 80
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    containers {
      image = "${local.registry}/dashboard:${var.image_tag}"
      ports {
        container_port = 8080
      }
      resources {
        limits   = { cpu = "1", memory = "256Mi" }
        cpu_idle = true
      }
      env {
        name  = "API_UPSTREAM"
        value = local.url["rr-api"]
      }
      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }

  lifecycle {
    # Service-level scaling is unset here; the API reports it back as zeros, which
    # otherwise shows as a change on every plan.
    ignore_changes = [scaling]
  }
  depends_on = [google_project_service.apis]
}

# --- the demo service Rollback Referee watches. Its revisions and traffic are changed
# by deploys and by the executor, so Terraform creates it once and then leaves it alone.
resource "google_cloud_run_v2_service" "checkout" {
  name                = "checkout"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.checkout.email
    labels          = { "rollback-compatible" = "true" }
    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }
    containers {
      image = "${local.registry}/checkout:${var.image_tag}"
      args  = ["uvicorn", "--factory", "checkout_svc.main:app", "--host", "0.0.0.0", "--port", "8080"]
      env {
        name  = "DEPENDENCY_URL"
        value = local.url["payments-stub"]
      }
      env {
        name  = "FAULT_RATE"
        value = "0"
      }
    }
  }

  lifecycle {
    ignore_changes = [template, traffic, client, client_version, labels, scaling]
  }
  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_service" "payments_stub" {
  name                = "payments-stub"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.checkout.email
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    containers {
      image = "${local.registry}/payments-stub:${var.image_tag}"
      args  = ["uvicorn", "--factory", "payments_stub.main:app", "--host", "0.0.0.0", "--port", "8080"]
    }
  }

  lifecycle {
    ignore_changes = [template, client, client_version, scaling]
  }
  depends_on = [google_project_service.apis]
}

# --- the business probe: one test order per run, one structured log line per result
resource "google_cloud_run_v2_job" "probe" {
  name                = "rr-probe"
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1
    template {
      service_account = google_service_account.probe.email
      max_retries     = 0
      timeout         = "60s"
      containers {
        image = local.image["rr-worker"]
        args  = ["python", "-m", "rr_worker.probe"]
        env {
          name  = "CHECKOUT_URL"
          value = local.url["checkout"]
        }
      }
    }
  }
  depends_on = [google_project_service.apis]
}
