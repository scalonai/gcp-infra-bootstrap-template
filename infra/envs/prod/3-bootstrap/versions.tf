terraform {
  required_version = ">= 1.12.2"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "~> 3.3"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.6"
    }
  }

  # bucket and prefix come from the Makefile (gke-platform/<cluster key>/<layer>).
  backend "gcs" {}
}

# Separate root module from 2-cluster: these providers need an endpoint that only exists after layer 2.
# The DNS-based endpoint presents a publicly trusted certificate, so no cluster CA is needed, and access
# is gated by IAM with a short-lived Google token (no IP allowlists, validation S0).

data "google_client_config" "current" {}

provider "kubernetes" {
  host  = "https://${local.cluster.endpoint_dns}"
  token = data.google_client_config.current.access_token
}

provider "helm" {
  kubernetes = {
    host  = "https://${local.cluster.endpoint_dns}"
    token = data.google_client_config.current.access_token
  }
}
