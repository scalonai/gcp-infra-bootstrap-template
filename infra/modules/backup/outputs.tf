output "backup_plan_id" {
  description = "Backup plan ID."
  value       = google_gke_backup_backup_plan.this.id
}

output "restore_plan_id" {
  description = "Restore plan ID, used by the DR runbook."
  value       = google_gke_backup_restore_plan.this.id
}
