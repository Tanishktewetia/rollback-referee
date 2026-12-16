terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
  # State lives in a GCS bucket created once by hand (see README):
  #   terraform init -backend-config="bucket=<project>-tfstate"
  backend "gcs" {
    prefix = "rollback-referee/staging"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  # The billing budgets API needs a quota project when called with user credentials.
  user_project_override = true
  billing_project       = var.project_id
}

data "google_project" "this" {}
