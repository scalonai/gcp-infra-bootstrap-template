mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789012"
    }
  }
}

variables {
  project_id    = "test-project-01"
  workload_pool = "test-project-01.svc.id.goog"
  bindings = {
    otel-collector = {
      namespace       = "otel"
      service_account = "otel-collector"
      roles           = ["roles/telemetry.tracesWriter", "roles/serviceusage.serviceUsageConsumer"]
    }
    external-secrets = {
      namespace       = "external-secrets"
      service_account = "external-secrets"
      roles           = ["roles/secretmanager.secretAccessor"]
      condition = {
        title      = "platform-secrets-only"
        expression = "resource.name.startsWith(\"projects/$${project_number}/secrets/platform-\")"
      }
    }
  }
}

run "direct_principal_bindings" {
  command = plan

  assert {
    condition     = output.principals["otel-collector"] == "principal://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/test-project-01.svc.id.goog/subject/ns/otel/sa/otel-collector"
    error_message = "Principal must be the direct WIF principal for the KSA."
  }

  assert {
    condition     = length(google_project_iam_member.this) == 3
    error_message = "One IAM member per (binding, role) is expected."
  }

  assert {
    condition     = google_project_iam_member.this["external-secrets/roles/secretmanager.secretAccessor"].condition[0].expression == "resource.name.startsWith(\"projects/123456789012/secrets/platform-\")"
    error_message = "The project number must be substituted into the condition."
  }

  assert {
    condition     = length(google_project_iam_member.this["otel-collector/roles/telemetry.tracesWriter"].condition) == 0
    error_message = "Bindings without a condition must be unconditional."
  }
}

run "rejects_a_pool_that_is_not_gke" {
  command = plan

  variables {
    workload_pool = "github-default"
  }

  expect_failures = [var.workload_pool]
}

run "rejects_invalid_role" {
  command = plan

  variables {
    bindings = {
      bad = { namespace = "otel", service_account = "x", roles = ["telemetry.tracesWriter"] }
    }
  }

  expect_failures = [var.bindings]
}
