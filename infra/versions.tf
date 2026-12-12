terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }

  # State is local for a single-owner personal project. For a team this becomes a GCS backend
  # with object versioning and a state lock; CI validates with -backend=false either way.
}

provider "google" {
  project = var.project_id
  region  = var.region
}
