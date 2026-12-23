mock_provider "google" {}

variables {
  project_id   = "test-project-01"
  location     = "us-central1"
  cluster_name = "gke-prod"
  cluster_id   = "projects/test-project-01/locations/us-central1/clusters/gke-prod"
}

run "defaults_match_design" {
  command = plan

  assert {
    condition     = google_gke_backup_backup_plan.this.backup_config[0].selected_namespaces[0].namespaces == tolist(["monitoring"])
    error_message = "Only the monitoring namespace is backed up by default."
  }

  assert {
    condition     = google_gke_backup_backup_plan.this.retention_policy[0].backup_retain_days == 7
    error_message = "Backups are kept 7 days by default."
  }

  assert {
    condition     = google_gke_backup_backup_plan.this.backup_config[0].include_volume_data
    error_message = "Volume data (the VMSingle PVC) must be included."
  }

  assert {
    condition     = google_gke_backup_restore_plan.this.restore_config[0].volume_data_restore_policy == "RESTORE_VOLUME_DATA_FROM_BACKUP"
    error_message = "The restore plan must restore volume data."
  }
}

run "rejects_empty_namespaces" {
  command = plan

  variables {
    namespaces = []
  }

  expect_failures = [var.namespaces]
}

run "rejects_bad_cluster_id" {
  command = plan

  variables {
    cluster_id = "gke-prod"
  }

  expect_failures = [var.cluster_id]
}
