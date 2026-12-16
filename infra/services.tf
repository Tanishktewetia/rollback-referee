# APIs, the image registry and secrets.

resource "google_project_service" "apis" {
  for_each = toset([
    # Terraform itself needs these two; a new project has neither (see README bring-up).
    "cloudresourcemanager.googleapis.com",
    "iam.googleapis.com",
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "pubsub.googleapis.com",
    "cloudtasks.googleapis.com",
    "cloudscheduler.googleapis.com",
    "secretmanager.googleapis.com",
    "monitoring.googleapis.com",
    "logging.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbilling.googleapis.com", # the deployer's role on the billing account
  ])
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  repository_id = "rollback-referee"
  format        = "DOCKER"
  location      = var.region
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }
  depends_on = [google_project_service.apis]
}

# Secret containers only. Values are added out of band, never through Terraform state:
#   printf %s "$DATABASE_URL" | gcloud secrets versions add rr-database-url --data-file=-
resource "google_secret_manager_secret" "secret" {
  for_each  = toset(["rr-database-url", "rr-azure-openai-key"])
  secret_id = each.value
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}
