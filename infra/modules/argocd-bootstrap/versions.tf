terraform {
  required_version = ">= 1.12.2"

  required_providers {
    helm = {
      source  = "hashicorp/helm"
      version = ">= 3.3.0, < 4.0.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = ">= 3.6.0, < 4.0.0"
    }
  }
}
