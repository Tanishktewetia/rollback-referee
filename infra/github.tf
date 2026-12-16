# GitHub Actions deploys with Workload Identity Federation: no JSON key exists anywhere.
# Only deploy.yml, run for a push to main of var.github_repository, can impersonate the deployer.

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-actions"
  display_name                       = "GitHub Actions OIDC"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }
  # Main of this repository, a push event, and the deploy workflow itself (as called by
  # ci.yml, the token's job_workflow_ref names deploy.yml). ref alone is not enough: a
  # workflow_run job for a fork's pull request also carries ref main (EC-OPS-036).
  attribute_condition = join(" && ", [
    "assertion.repository == \"${var.github_repository}\"",
    "assertion.ref == \"refs/heads/main\"",
    "assertion.event_name == \"push\"",
    "assertion.job_workflow_ref == \"${var.github_repository}/.github/workflows/deploy.yml@refs/heads/main\"",
  ])
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deployer" {
  account_id   = "sa-deployer"
  display_name = "GitHub Actions deployer (terraform apply, image push)"
}

resource "google_service_account_iam_member" "github_impersonates_deployer" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# What terraform apply needs to manage the resources in this directory.
resource "google_project_iam_member" "deployer" {
  for_each = toset([
    "roles/run.admin",
    "roles/artifactregistry.admin",
    "roles/pubsub.admin",
    "roles/cloudtasks.admin",
    "roles/cloudscheduler.admin",
    "roles/logging.configWriter",
    "roles/monitoring.editor",
    "roles/secretmanager.admin",
    "roles/iam.serviceAccountAdmin",
    "roles/iam.workloadIdentityPoolAdmin",
    "roles/resourcemanager.projectIamAdmin",
    "roles/serviceusage.serviceUsageAdmin",
    "roles/storage.objectAdmin",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.deployer.email}"
}

# Deploying a Cloud Run service, job, Scheduler job or Pub/Sub push subscription needs
# actAs on the identity it runs or signs as. Granted per account rather than project-wide,
# which would let the deployer impersonate any service account in the project, including
# ones created later (Trivy GCP-0011).
resource "google_service_account_iam_member" "deployer_acts_as" {
  for_each = {
    api       = google_service_account.api.name
    worker    = google_service_account.worker.name
    executor  = google_service_account.executor.name
    invoker   = google_service_account.invoker.name
    dashboard = google_service_account.dashboard.name
    checkout  = google_service_account.checkout.name
    probe     = google_service_account.probe.name
  }
  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.deployer.email}"
}
