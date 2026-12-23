# Backup for GKE, scoped to the stateful namespaces (decision D15). Git and Terraform state are the
# source of truth for everything else; the cluster itself is disposable.
# The restore plan is created up front so the DR runbook is a single command (docs/runbooks/dr-restore.md).

resource "google_gke_backup_backup_plan" "this" {
  project  = var.project_id
  name     = "${var.cluster_name}-stateful"
  location = var.location
  cluster  = var.cluster_id
  labels   = var.labels

  retention_policy {
    backup_retain_days = var.retain_days
  }

  backup_schedule {
    cron_schedule = var.cron_schedule
  }

  backup_config {
    include_volume_data = true
    include_secrets     = true

    selected_namespaces {
      namespaces = var.namespaces
    }
  }
}

resource "google_gke_backup_restore_plan" "this" {
  project     = var.project_id
  name        = "${var.cluster_name}-stateful-restore"
  location    = var.location
  backup_plan = google_gke_backup_backup_plan.this.id
  cluster     = var.cluster_id
  labels      = var.labels

  restore_config {
    selected_namespaces {
      namespaces = var.namespaces
    }
    # Argo CD recreates the namespaces' manifests; the backup supplies the data. Replace whatever
    # Argo CD created so the restored PVCs bind to the restored volumes.
    namespaced_resource_restore_mode = "DELETE_AND_RESTORE"
    volume_data_restore_policy       = "RESTORE_VOLUME_DATA_FROM_BACKUP"
    cluster_resource_conflict_policy = "USE_EXISTING_VERSION"

    cluster_resource_restore_scope {
      no_group_kinds = true
    }
  }
}
