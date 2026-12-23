# Layer 2 — Cluster (§6.2). Terraform owns every GCP resource; nothing here touches Kubernetes objects.

locals {
  labels = {
    cluster = var.cluster_name
  }

  zonal            = var.cluster_location_type == "zonal"
  zone             = coalesce(var.cluster_zone, "${var.region}-a")
  cluster_location = local.zonal ? local.zone : var.region
  # Built from inputs, not read from the cluster: when a lost cluster is recreated, its id is unknown at
  # plan time, and an unknown value would force replacement of the backup plan, deleting the very backups
  # the recovery needs (docs/runbooks/dr-restore.md).
  cluster_id = "projects/${var.project_id}/locations/${local.cluster_location}/clusters/${var.cluster_name}"
}

module "registry" {
  source = "../../../modules/registry"

  project_id = var.project_id
  location   = var.region
  labels     = local.labels
}

module "cluster" {
  source = "../../../modules/gke-cluster"

  project_id         = var.project_id
  name               = var.cluster_name
  region             = var.region
  location_type      = var.cluster_location_type
  zones              = local.zonal ? [local.zone] : []
  network            = var.network.name
  network_project_id = var.network.project_id == var.project_id ? "" : var.network.project_id
  subnetwork         = var.network.subnetwork
  ip_range_pods      = var.network.ip_range_pods
  ip_range_services  = var.network.ip_range_services

  master_ipv4_cidr_block = var.network.control_plane_range

  node_pool = var.node_pool

  binary_authorization = {
    mode               = var.binary_authorization_mode
    allowlist_patterns = concat(module.registry.allowlist_patterns, var.binary_authorization_extra_patterns)
  }

  backup_agent_enabled = var.backup_for_gke.enabled
  secret_manager_addon = var.secret_manager_addon
  deletion_protection  = var.deletion_protection
  labels               = local.labels
}

module "edge" {
  source = "../../../modules/edge"

  project_id = var.project_id
  name       = var.cluster_name
  domain     = var.domain
  dns = {
    zone_name  = var.dns_zone.name
    project_id = var.dns_zone.project_id
  }
  cloud_armor = {
    mode = var.cloud_armor_mode
  }
  uptime_check = {
    notification_channels = var.uptime_notification_channels
  }
  labels = local.labels
}

# Platform Kubernetes service accounts. Names must match gitops/components/*/values.yaml.
# These grants exist whether or not the component is enabled (toggle rule 1, §7.4).
module "workload_identity" {
  source = "../../../modules/workload-identity"

  project_id    = var.project_id
  workload_pool = module.cluster.identity_namespace
  bindings = {
    otel-collector = {
      namespace       = "otel"
      service_account = "otel-collector"
      roles = [
        "roles/telemetry.tracesWriter",
        "roles/serviceusage.serviceUsageConsumer",
      ]
    }
    external-secrets = {
      namespace       = "external-secrets"
      service_account = "external-secrets"
      roles           = ["roles/secretmanager.secretAccessor"]
      condition = {
        title       = "platform-secrets-only"
        description = "External Secrets may only read Secret Manager secrets named platform-*."
        expression  = "resource.name.startsWith(\"projects/$${project_number}/secrets/platform-\")"
      }
    }
  }
}

module "backup" {
  source = "../../../modules/backup"
  count  = var.backup_for_gke.enabled ? 1 : 0

  project_id   = var.project_id
  location     = var.region
  cluster_name = var.cluster_name
  cluster_id   = local.cluster_id
  namespaces   = var.backup_for_gke.namespaces
  retain_days  = var.backup_for_gke.retain_days
  labels       = local.labels

  depends_on = [module.cluster]
}

check "backup_targets_the_cluster" {
  assert {
    condition     = module.cluster.cluster_id == local.cluster_id
    error_message = "local.cluster_id (${local.cluster_id}) no longer matches the cluster's id (${module.cluster.cluster_id}): fix it before Backup for GKE runs."
  }
}

# IAP access per UI. All the UIs share one IAP-protected backend service (gitops/components/ingress/edge),
# so a condition on the hostname gives each its own members. The hostnames are those of platform.uiHosts
# in gitops/platform/templates/_helpers.tpl.
locals {
  ui_members = {
    argocd  = var.argocd_ui_members
    grafana = var.grafana_ui_members
    kiali   = var.kiali_ui_members
  }
  ui_access = merge([
    for ui, members in local.ui_members : { for member in members : "${ui} ${member}" => { ui = ui, member = member } }
  ]...)
}

resource "google_iap_web_iam_member" "ui_access" {
  for_each = local.ui_access

  project = var.project_id
  role    = "roles/iap.httpsResourceAccessor"
  member  = each.value.member

  condition {
    title       = "${each.value.ui}-ui"
    description = "Only https://${each.value.ui}.${var.domain}"
    # IAP compares the hostname exactly (after normalising it), so no other host matches.
    expression = "request.host == \"${each.value.ui}.${var.domain}\""
  }
}
