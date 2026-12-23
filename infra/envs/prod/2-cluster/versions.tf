terraform {
  required_version = ">= 1.12.2"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 8.12"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.4"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # bucket and prefix come from the Makefile (gke-platform/<cluster key>/<layer>).
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
  default_labels = {
    env        = var.env
    managed-by = "terraform"
    layer      = "2-cluster"
  }
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
  default_labels = {
    env        = var.env
    managed-by = "terraform"
    layer      = "2-cluster"
  }
}
