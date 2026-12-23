# Artifact Registry remote repositories used as pull-through caches. Every Helm values file in
# gitops/ rewrites image registries to these repositories (see gitops/platform/templates/_helpers.tpl),
# and Binary Authorization / Kyverno allowlist them.

locals {
  registry_host = "${var.location}-docker.pkg.dev"
  registry_url  = "${local.registry_host}/${var.project_id}"
}

resource "google_artifact_registry_repository" "remote" {
  for_each = var.upstreams

  project       = var.project_id
  location      = var.location
  repository_id = each.key
  description   = each.value.description
  format        = "DOCKER"
  mode          = "REMOTE_REPOSITORY"
  labels        = var.labels

  remote_repository_config {
    description = each.value.description

    docker_repository {
      public_repository = each.value.docker_hub ? "DOCKER_HUB" : null

      dynamic "custom_repository" {
        for_each = each.value.docker_hub ? [] : [each.value.uri]
        content {
          uri = custom_repository.value
        }
      }
    }

    # Authenticated pulls lift Docker Hub's anonymous rate limits (risk R7).
    dynamic "upstream_credentials" {
      for_each = each.value.docker_hub && var.docker_hub_credentials != null ? [var.docker_hub_credentials] : []
      content {
        username_password_credentials {
          username                = upstream_credentials.value.username
          password_secret_version = upstream_credentials.value.password_secret_version
        }
      }
    }
  }
}
