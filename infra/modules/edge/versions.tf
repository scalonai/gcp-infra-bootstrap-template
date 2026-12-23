terraform {
  required_version = ">= 1.12.2"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.12.0, < 9.0.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = ">= 4.4.0, < 5.0.0"
    }
  }
}
