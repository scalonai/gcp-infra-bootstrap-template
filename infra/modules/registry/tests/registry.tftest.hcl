mock_provider "google" {}

variables {
  project_id = "test-project-01"
  location   = "us-central1"
}

run "default_upstreams" {
  command = plan

  assert {
    condition     = toset(keys(google_artifact_registry_repository.remote)) == toset(["docker-io", "ghcr-io", "quay-io", "registry-k8s-io"])
    error_message = "The four upstream caches from the design must be created."
  }

  assert {
    condition     = google_artifact_registry_repository.remote["docker-io"].remote_repository_config[0].docker_repository[0].public_repository == "DOCKER_HUB"
    error_message = "docker-io must use the DOCKER_HUB preset."
  }

  assert {
    condition     = google_artifact_registry_repository.remote["ghcr-io"].remote_repository_config[0].docker_repository[0].custom_repository[0].uri == "https://ghcr.io"
    error_message = "ghcr-io must point at https://ghcr.io."
  }

  assert {
    condition     = output.registry_url == "us-central1-docker.pkg.dev/test-project-01"
    error_message = "registry_url must be <region>-docker.pkg.dev/<project>."
  }

  assert {
    condition     = output.allowlist_patterns == ["us-central1-docker.pkg.dev/test-project-01/**"]
    error_message = "The allowlist must cover every repository in the project."
  }
}

run "docker_hub_credentials" {
  command = plan

  variables {
    docker_hub_credentials = {
      username                = "platform-bot"
      password_secret_version = "projects/test-project-01/secrets/platform-dockerhub-token/versions/latest"
    }
  }

  assert {
    condition     = length(google_artifact_registry_repository.remote["docker-io"].remote_repository_config[0].upstream_credentials) == 1
    error_message = "Docker Hub credentials must be attached to the docker-io repository."
  }

  assert {
    condition     = length(google_artifact_registry_repository.remote["quay-io"].remote_repository_config[0].upstream_credentials) == 0
    error_message = "Docker Hub credentials must not leak to other upstreams."
  }
}

run "rejects_ambiguous_upstream" {
  command = plan

  variables {
    upstreams = {
      "bad" = { description = "both", docker_hub = true, uri = "https://example.com" }
    }
  }

  expect_failures = [var.upstreams]
}
