# As 2-networking.tftest.hcl, from an empty organization and in fast.sh's order.
mock_provider "google" {
  mock_resource "google_project" {
    defaults = { number = "123456789012" }
  }
  mock_resource "google_folder" {
    defaults = { id = "folders/4", folder_id = "4" }
  }
  mock_resource "google_logging_organization_sink" {
    defaults = { writer_identity = "serviceAccount:sink@example.iam.gserviceaccount.com" }
  }
  mock_resource "google_logging_project_bucket_config" {
    defaults = { id = "projects/example/locations/global/buckets/example" }
  }
}
mock_provider "google-beta" {}
mock_provider "local" {}

# fast.sh creates the IaC project alone first (IAC_PROJECT_ADDRESS): its org policy exceptions must exist before the
# rest of the stage needs them.
run "iac_project" {
  command = apply

  plan_options {
    target = [module.factory.module.projects["iac-0"].google_project.project[0]]
  }
}

run "stage" {
  command = apply

  assert {
    condition     = length(setsubtract(["iac-0", "log-0", "billing-0"], keys(module.factory.project_ids))) == 0
    error_message = "The stage must create the IaC, audit log and billing export projects."
  }
}
