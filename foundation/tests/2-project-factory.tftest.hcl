# As 2-networking.tftest.hcl. The variables stand for the output files of stage 0 and of 2-networking.
mock_provider "google" {
  mock_resource "google_project" {
    defaults = { number = "123456789012" }
  }
  mock_resource "google_folder" {
    defaults = { id = "folders/4", folder_id = "4" }
  }
}
mock_provider "google-beta" {}
mock_provider "local" {}

variables {
  prefix           = "example"
  automation       = { outputs_bucket = "example-prod-iac-core-0-iac-outputs" }
  billing_account  = { id = "000000-000000-000000" }
  organization     = { id = "123456789012", domain = "example.com", customer_id = "C0000000" }
  folder_ids       = { teams = "folders/3" }
  host_project_ids = { "net-prod-0" = "example-prod-net-spoke-0" }
  storage_buckets  = { "iac-0/iac-outputs" = "example-prod-iac-core-0-iac-outputs" }
  tag_values       = { "environment/production" = "tagValues/1" }
  service_accounts = {
    "iac-0/iac-gke-cicd-ro" = "iac-gke-cicd-ro@example-prod-iac-core-0.iam.gserviceaccount.com"
    "iac-0/iac-gke-cicd-rw" = "iac-gke-cicd-rw@example-prod-iac-core-0.iam.gserviceaccount.com"
  }
}

run "stage" {
  command = apply

  assert {
    condition     = length(module.factory.project_ids) > 0
    error_message = "The stage must create a project per cluster."
  }
}
