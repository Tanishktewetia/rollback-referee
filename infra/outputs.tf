output "api_url" {
  value = google_cloud_run_v2_service.app["rr-api"].uri
}

output "dashboard_url" {
  value = google_cloud_run_v2_service.dashboard.uri
}

output "checkout_url" {
  value = google_cloud_run_v2_service.checkout.uri
}

output "image_registry" {
  value = local.registry
}

output "workload_identity_provider" {
  description = "Set as the GitHub variable GCP_WIF_PROVIDER."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "deployer_service_account" {
  description = "Set as the GitHub variable GCP_DEPLOYER_SA."
  value       = google_service_account.deployer.email
}
