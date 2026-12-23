# config-cluster: prod cluster.tfvars
# Inputs of layer 2 for one cluster, from templates/cluster/cluster.tfvars. CI applies them when
# terraform-deploy runs for this cluster (make plan-2-cluster CLUSTER=<key> locally). In-cluster toggles live
# in the cluster's gitops/platform/values-<key>.yaml and need no Terraform run.
#
# foundation/scripts/configure.py writes the line below each "# config: <setting>" comment from config.toml:
# change it there. Other lines are this cluster's own. tests/test_foundation.py checks this file against
# foundation/data.

# The cluster's key: its values file in gitops/platform, its state prefix and its subdomain.
# config: cluster.key
env = "prod"
# config: projects.cluster_id
project_id = "example-prod-gke-0"
# config: location.region
region = "us-central1"
# config: cluster.name
cluster_name = "gke-prod"

network = {
  # The Shared VPC host; same as project_id in standalone mode.
  # config: projects.network_id
  project_id = "example-prod-net-spoke-0"
  name       = "prod-0"
  # config: network.subnet
  subnetwork        = "prod-gke"
  ip_range_pods     = "pods"
  ip_range_services = "services"
  # config: network.control_plane
  control_plane_range = "172.16.0.0/28"
}

# The apex and *.domain are served at the edge: <key>.<edge.domain of config.toml>.
# config: edge.domain
domain = "prod.infra.example.com"
# The platform's public Cloud DNS zone, in the network project (foundation/data/2-networking/dns/zones/).
# Each cluster writes its own records there.
dns_zone = {
  # config: edge.dns_zone
  name = "platform-edge"
  # config: projects.network_id
  project_id = "example-prod-net-spoke-0"
}

gitops = {
  # SSH for a private repository: Argo CD reads it with a deploy key.
  # config: github.clone_url
  repo_url = "git@github.com:your-org/your-repo.git"
  revision = "main"
  # The deploy key of a private repository, from foundation/scripts/setup-github.sh; null for a public one.
  # config: github.repository_credentials_secret
  credentials_secret = "projects/example-prod-gke-0/secrets/argocd-repo-credentials"
}

# --- Toggles -----------------------------------------------------------------------------------

# config: location.cluster_type
cluster_location_type = "zonal"
# config: location.cluster_zone
cluster_zone = "us-central1-a"
node_pool = {
  # config: cluster.machine_type
  machine_type = "e2-standard-4"
  # config: cluster.min_nodes_per_zone
  min_per_zone = 1
  # config: cluster.max_nodes_per_zone
  max_per_zone = 2
  # config: cluster.spot_nodes
  spot = false
  # config: cluster.node_disk_gb
  disk_size_gb = 50
}
# config: cluster.deletion_protection
deletion_protection = true
# config: security.binary_authorization
binary_authorization_mode = "DRYRUN"
# config: edge.cloud_armor
cloud_armor_mode = "preview"
backup_for_gke = {
  # config: backup.enabled
  enabled = true
  # config: backup.namespaces
  namespaces = ["monitoring"]
  # config: backup.retain_days
  retain_days = 7
}
# config: security.secret_manager_addon
secret_manager_addon = false
log_exclusions = {
  health_checks = true
  probe_noise   = true
}

# Principals allowed through IAP to each UI when access.ui is "iap" (granted even when IAP is off: an idle
# IAM grant costs nothing and keeps the toggle Terraform-free).
# config: access.argocd_members
argocd_ui_members = ["user:you@example.com"]

# config: access.grafana_members
grafana_ui_members = ["user:you@example.com"]

# config: access.kiali_members
kiali_ui_members = ["user:you@example.com"]

# Cloud Monitoring notification channels for the edge uptime-check alert.
# config: monitoring.uptime_channels
uptime_notification_channels = []
