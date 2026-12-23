# Wraps CFT beta-private-cluster and reproduces the hardening that safer-cluster applies, explicitly
# (decision D2). safer-cluster itself is not used because it hard-codes deploy_using_private_endpoint
# and exposes no DNS-endpoint input, so CI would need a network path into the VPC.

locals {
  regional = var.location_type == "regional"

  # Every hardened setting in one place, so the effective configuration can be reviewed (and tested)
  # without reading the CFT module. Keys are CFT v47.2.0 variable names.
  hardened = {
    release_channel                          = "REGULAR"
    datapath_provider                        = "ADVANCED_DATAPATH" # Dataplane V2: eBPF + NetworkPolicy enforcement
    network_policy                           = false               # must be false with Dataplane V2 (enforcement is built in)
    gateway_api_channel                      = "CHANNEL_STANDARD"  # GKE owns the Gateway API CRDs (risk R5)
    enable_private_nodes                     = true
    enable_private_endpoint                  = true
    dns_allow_external_traffic               = true # IAM-gated DNS endpoint for CI and admins (risk R6)
    master_global_access_enabled             = true
    issue_client_certificate                 = false
    remove_default_node_pool                 = true
    enable_shielded_nodes                    = true
    enable_binary_authorization              = true
    monitoring_enable_managed_prometheus     = false # VictoriaMetrics stores metrics; avoid per-sample billing
    security_posture_mode                    = "BASIC"
    workload_config_audit_mode               = "BASIC" # part of the posture findings; the CFT module turns it off by default
    enable_cost_allocation                   = true
    enable_cilium_clusterwide_network_policy = false # public beta; namespaced NetworkPolicy is enough
    insecure_kubelet_readonly_port_enabled   = false
    node_metadata                            = "GKE_METADATA"
  }

  node_pool_name = "platform"

  maintenance_exclusions = var.maintenance.block_minor_upgrades.enabled ? [{
    name                        = "block-minor-upgrades"
    start_time                  = var.maintenance.block_minor_upgrades.start_time
    end_time                    = null
    exclusion_scope             = "NO_MINOR_UPGRADES"
    exclusion_end_time_behavior = "UNTIL_END_OF_SUPPORT"
  }] : []
}

module "gke" {
  source  = "terraform-google-modules/kubernetes-engine/google//modules/beta-private-cluster"
  version = "47.2.0"

  project_id         = var.project_id
  name               = var.name
  regional           = local.regional
  region             = var.region
  zones              = var.zones
  network            = var.network
  network_project_id = var.network_project_id
  subnetwork         = var.subnetwork
  ip_range_pods      = var.ip_range_pods
  ip_range_services  = var.ip_range_services

  master_ipv4_cidr_block       = var.master_ipv4_cidr_block
  master_authorized_networks   = [] # no IP allowlists: control-plane access is governed by IAM
  enable_private_nodes         = local.hardened.enable_private_nodes
  enable_private_endpoint      = local.hardened.enable_private_endpoint
  dns_allow_external_traffic   = local.hardened.dns_allow_external_traffic
  master_global_access_enabled = local.hardened.master_global_access_enabled
  issue_client_certificate     = local.hardened.issue_client_certificate

  release_channel     = local.hardened.release_channel
  datapath_provider   = local.hardened.datapath_provider
  network_policy      = local.hardened.network_policy
  gateway_api_channel = local.hardened.gateway_api_channel
  identity_namespace  = "${var.project_id}.svc.id.goog"
  node_metadata       = local.hardened.node_metadata

  enable_shielded_nodes                    = local.hardened.enable_shielded_nodes
  enable_binary_authorization              = local.hardened.enable_binary_authorization
  security_posture_mode                    = local.hardened.security_posture_mode
  workload_config_audit_mode               = local.hardened.workload_config_audit_mode
  enable_cost_allocation                   = local.hardened.enable_cost_allocation
  enable_cilium_clusterwide_network_policy = local.hardened.enable_cilium_clusterwide_network_policy
  insecure_kubelet_readonly_port_enabled   = local.hardened.insecure_kubelet_readonly_port_enabled
  monitoring_enable_managed_prometheus     = local.hardened.monitoring_enable_managed_prometheus
  monitoring_enabled_components            = ["SYSTEM_COMPONENTS"]

  database_encryption = var.database_encryption_key == null ? [{
    state    = "DECRYPTED"
    key_name = ""
    }] : [{
    state    = "ENCRYPTED"
    key_name = var.database_encryption_key
  }]

  gke_backup_agent_config     = var.backup_agent_enabled
  enable_secret_manager_addon = var.secret_manager_addon

  # Webhook firewall rules from the control plane live with the VPC (FAST 2-networking data or the
  # standalone 1-project stage), because the VPC may sit in a Shared VPC host project.
  add_cluster_firewall_rules        = false
  add_master_webhook_firewall_rules = false

  maintenance_start_time = var.maintenance.start_time
  maintenance_end_time   = var.maintenance.end_time
  maintenance_recurrence = var.maintenance.recurrence
  maintenance_exclusions = local.maintenance_exclusions

  # A dedicated least-privilege node service account, allowed to pull from this project's
  # Artifact Registry remote repositories.
  create_service_account = true
  grant_registry_access  = true
  registry_project_ids   = [var.project_id]

  remove_default_node_pool = local.hardened.remove_default_node_pool
  node_pools = [{
    name                        = local.node_pool_name
    machine_type                = var.node_pool.machine_type
    image_type                  = "COS_CONTAINERD"
    min_count                   = var.node_pool.min_per_zone
    max_count                   = var.node_pool.max_per_zone
    initial_node_count          = max(var.node_pool.min_per_zone, 1)
    spot                        = var.node_pool.spot
    disk_size_gb                = var.node_pool.disk_size_gb
    disk_type                   = var.node_pool.disk_type
    auto_repair                 = true
    auto_upgrade                = true
    enable_secure_boot          = true
    enable_integrity_monitoring = true
    enable_gvnic                = true
    strategy                    = "SURGE"
    max_surge                   = 1
    max_unavailable             = 0
  }]
  node_pools_oauth_scopes = {
    all = ["https://www.googleapis.com/auth/cloud-platform"]
  }
  node_pools_labels = {
    all = {}
    (local.node_pool_name) = {
      "platform.gke.io/pool" = local.node_pool_name
    }
  }

  cluster_resource_labels = var.labels
  deletion_protection     = var.deletion_protection
}
