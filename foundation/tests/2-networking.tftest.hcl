# Applies the stage with this repository's data and mocked providers: what a syntax check does not see, such as a
# value a module requires. ci/test-foundation.sh runs it. The variables stand for stage 0's output files.
mock_provider "google" {
  mock_resource "google_project" {
    defaults = { number = "123456789012" }
  }
  mock_resource "google_compute_network" {
    defaults = { network_id = "1234567890" }
  }
}
mock_provider "google-beta" {}
mock_provider "local" {}

variables {
  prefix          = "example"
  automation      = { outputs_bucket = "example-prod-iac-core-0-iac-outputs" }
  billing_account = { id = "000000-000000-000000" }
  organization    = { id = "123456789012", domain = "example.com", customer_id = "C0000000" }
  folder_ids      = { networking = "folders/1", "networking/prod" = "folders/2" }
  storage_buckets = { "iac-0/iac-outputs" = "example-prod-iac-core-0-iac-outputs" }
}

run "stage" {
  command = apply

  assert {
    condition     = contains(keys(module.dns-zones), "platform-edge")
    error_message = "The stage must create the platform's DNS zone."
  }

  assert {
    condition     = contains(keys(module.projects.project_ids), "net-prod-0")
    error_message = "The stage must create the network project."
  }
}
