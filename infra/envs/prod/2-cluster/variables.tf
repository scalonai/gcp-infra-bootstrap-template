# Each cluster's values live in ../clusters/<key>.tfvars (make plan-2-cluster CLUSTER=<key>).

variable "env" {
  description = "Environment name (selects gitops/platform/values-<env>.yaml)."
  type        = string
}

variable "project_id" {
  description = "Service project that hosts the cluster."
  type        = string
}

variable "region" {
  description = "Region of the cluster, registry and backup plans."
  type        = string
}

variable "cluster_name" {
  description = "Cluster name; also the prefix of edge resources."
  type        = string
}

variable "network" {
  description = "Network inputs from layer 1. Layers 2-4 consume only these, so FAST and standalone mode are interchangeable."
  type = object({
    project_id        = string
    name              = string
    subnetwork        = string
    ip_range_pods     = string
    ip_range_services = string
    # Private /28 of the control plane. Layer 1's firewall rule for admission webhooks allows it.
    control_plane_range = optional(string, "172.16.0.0/28")
  })
}

variable "domain" {
  description = "Edge domain (apex and wildcard)."
  type        = string
}

variable "dns_zone" {
  description = "Existing Cloud DNS zone containing the domain."
  type = object({
    name       = string
    project_id = optional(string)
  })
}

variable "gitops" {
  description = <<-EOT
    Git repository Argo CD syncs from. Passed through to layer 3 via outputs. credentials_secret, for a private
    repository: the Secret Manager secret (projects/<p>/secrets/<name>) with a JSON object of Argo CD
    repository-secret fields, e.g. {"sshPrivateKey": "..."} (foundation/scripts/setup-github.sh).
  EOT
  type = object({
    repo_url           = string
    revision           = optional(string, "main")
    platform_path      = optional(string, "gitops/platform")
    credentials_secret = optional(string)
  })

  validation {
    condition     = can(regex("^(https://|git@|ssh://)", var.gitops.repo_url))
    error_message = "gitops.repo_url must be an https://, ssh:// or git@ URL."
  }

  validation {
    condition     = var.gitops.credentials_secret == null || can(regex("^projects/[^/]+/secrets/[^/]+$", var.gitops.credentials_secret))
    error_message = "gitops.credentials_secret must be null or projects/<project>/secrets/<name>."
  }
}

# --- Toggles (§7.3) --------------------------------------------------------------------------------

variable "cluster_location_type" {
  description = "regional | zonal."
  type        = string
  default     = "regional"
}

variable "cluster_zone" {
  description = "Zone for a zonal cluster. Defaults to <region>-a."
  type        = string
  default     = null
}

variable "node_pool" {
  description = "Platform node pool sizing (per zone)."
  type = object({
    machine_type = optional(string, "e2-standard-4")
    min_per_zone = optional(number, 1)
    max_per_zone = optional(number, 2)
    spot         = optional(bool, false)
    disk_size_gb = optional(number, 50)
  })
  default  = {}
  nullable = false
}

variable "binary_authorization_mode" {
  description = "DRYRUN | ENFORCE."
  type        = string
  default     = "DRYRUN"
}

variable "binary_authorization_extra_patterns" {
  description = "Extra Binary Authorization allowlist patterns beyond the remote repositories."
  type        = list(string)
  default = [
    # Google-built OpenTelemetry Collector (decision D12)
    "us-docker.pkg.dev/cloud-ops-agents-artifacts/google-cloud-opentelemetry-collector/**",
  ]
  nullable = false
}

variable "cloud_armor_mode" {
  description = "preview | enforce."
  type        = string
  default     = "preview"
}

variable "backup_for_gke" {
  description = "Backup for GKE plan for stateful namespaces."
  type = object({
    enabled     = optional(bool, true)
    namespaces  = optional(list(string), ["monitoring"])
    retain_days = optional(number, 7)
  })
  default  = {}
  nullable = false
}

variable "secret_manager_addon" {
  description = "GKE Secret Manager add-on (also set secrets.secretManagerCsi.enabled in values-<env>.yaml)."
  type        = bool
  default     = false
}

variable "log_exclusions" {
  description = "Cloud Logging exclusion filters that drop health-check and probe noise."
  type = object({
    health_checks = optional(bool, true)
    probe_noise   = optional(bool, true)
  })
  default  = {}
  nullable = false
}

variable "argocd_ui_members" {
  description = "Principals allowed through IAP to the Argo CD UI (argocd.<domain>)."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "grafana_ui_members" {
  description = "Principals allowed through IAP to Grafana (grafana.<domain>)."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "kiali_ui_members" {
  description = "Principals allowed through IAP to Kiali (kiali.<domain>)."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "uptime_notification_channels" {
  description = "Notification channel IDs for the edge uptime-check alert."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "deletion_protection" {
  description = "Protect the cluster from deletion. Disable only to rebuild (DR drill S7) or to take it down."
  type        = bool
  default     = true
}
