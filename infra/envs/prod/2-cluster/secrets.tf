# Secret Manager secrets read by External Secrets (gitops/components/secrets). Only platform-* names
# are readable by ESO (see the IAM condition in main.tf). No secret values live in Git.
#
# - platform-grafana-admin: generated here.
# - platform-alertmanager: created with placeholder values so the platform syncs with no manual step
#   (validation S5). Add a real version with gcloud; Terraform ignores later versions
#   (docs/runbooks/toggles.md#alert-receivers).
# - platform-edge-tls: created by the edge module.

resource "random_password" "grafana_admin" {
  length  = 32
  special = false
}

resource "google_secret_manager_secret" "platform" {
  for_each = toset(["platform-grafana-admin", "platform-alertmanager"])

  project   = var.project_id
  secret_id = each.value
  labels    = local.labels

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "grafana_admin" {
  secret = google_secret_manager_secret.platform["platform-grafana-admin"].id
  secret_data = jsonencode({
    "admin-user"     = "admin"
    "admin-password" = random_password.grafana_admin.result
  })
}

resource "google_secret_manager_secret_version" "alertmanager_placeholder" {
  secret = google_secret_manager_secret.platform["platform-alertmanager"].id
  secret_data = jsonencode({
    receiver_url  = "https://alerts.invalid/replace-me"
    routing_key   = "replace-me"
    heartbeat_url = "https://heartbeat.invalid/replace-me"
  })

  lifecycle {
    # Operators add real versions out of band; ESO reads "latest".
    ignore_changes = [secret_data]
  }
}
