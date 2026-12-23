mock_provider "google" {
  mock_data "google_dns_managed_zone" {
    defaults = {
      dns_name = "example.com."
    }
  }
  mock_resource "google_certificate_manager_dns_authorization" {
    defaults = {
      dns_resource_record = [{
        name = "_acme-challenge.platform.example.com."
        type = "CNAME"
        data = "abc.authorize.certificatemanager.goog."
      }]
    }
  }
  mock_resource "google_compute_global_address" {
    defaults = {
      address = "203.0.113.10"
    }
  }
}
mock_provider "tls" {}

variables {
  project_id = "test-project-01"
  name       = "gke-prod"
  domain     = "platform.example.com"
  dns        = { zone_name = "example-com" }
}

run "apex_and_wildcard" {
  command = plan

  assert {
    condition     = toset(keys(google_dns_record_set.edge)) == toset(["platform.example.com", "*.platform.example.com"])
    error_message = "A records must exist for the apex and the wildcard."
  }

  assert {
    condition     = toset(google_certificate_manager_certificate.edge.managed[0].domains) == toset(["platform.example.com", "*.platform.example.com"])
    error_message = "The managed certificate must cover the apex and the wildcard."
  }

  assert {
    condition     = length(google_certificate_manager_certificate_map_entry.edge) == 2
    error_message = "One certificate map entry per hostname."
  }
}

run "cloud_armor_preview_by_default" {
  # apply (with mocked providers): Terraform cannot count the rule set at plan time, because its
  # elements carry computed attributes.
  command = apply

  assert {
    condition = alltrue([
      for r in google_compute_security_policy.edge.rule : r.preview == true if r.priority < 2147483647
    ])
    error_message = "WAF rules must be in preview mode by default."
  }

  assert {
    condition     = length(google_compute_security_policy.edge.rule) == 10
    error_message = "Nine preconfigured WAF rules plus the default rule are expected."
  }
}

run "cloud_armor_enforce" {
  # apply (with mocked providers): Terraform cannot count the rule set at plan time, because its
  # elements carry computed attributes.
  command = apply

  variables {
    cloud_armor = { mode = "enforce" }
  }

  assert {
    condition = alltrue([
      for r in google_compute_security_policy.edge.rule : r.preview != true
    ])
    error_message = "Enforce mode must turn preview off."
  }
}

run "backend_tls_toggle" {
  command = plan

  variables {
    backend_tls = false
  }

  assert {
    condition     = length(google_secret_manager_secret.backend_tls) == 0 && output.backend_tls_secret_id == null
    error_message = "backend_tls = false must not create the certificate secret."
  }
}

run "backend_tls_secret_is_platform_scoped" {
  command = plan

  assert {
    condition     = startswith(google_secret_manager_secret.backend_tls[0].secret_id, "platform-")
    error_message = "The secret must be named platform-* so External Secrets' scoped IAM grant can read it."
  }
}

run "domain_at_zone_apex" {
  # A subdomain delegated to its own zone (platform.example.com in zone platform.example.com.).
  command = plan

  override_data {
    target = data.google_dns_managed_zone.this
    values = { dns_name = "platform.example.com." }
  }

  assert {
    condition     = toset(keys(google_dns_record_set.edge)) == toset(["platform.example.com", "*.platform.example.com"])
    error_message = "The domain may be the zone apex."
  }
}

run "rejects_domain_outside_zone" {
  # Shares the zone's suffix but not a label boundary: notexample.com is not inside example.com.
  command = plan

  variables {
    domain = "notexample.com"
  }

  expect_failures = [google_dns_record_set.edge]
}

run "rejects_domain_with_trailing_dot" {
  command = plan

  variables {
    domain = "platform.example.com."
  }

  expect_failures = [var.domain]
}

run "rejects_invalid_armor_mode" {
  command = plan

  variables {
    cloud_armor = { mode = "block" }
  }

  expect_failures = [var.cloud_armor]
}
