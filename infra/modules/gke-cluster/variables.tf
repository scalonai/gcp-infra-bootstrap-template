variable "project_id" {
  description = "Service project that hosts the cluster."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID (6-30 chars, lowercase letters, digits, hyphens)."
  }
}

variable "name" {
  description = "Cluster name."
  type        = string

  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]{0,38}[a-z0-9])?$", var.name))
    error_message = "name must be 1-40 chars, start with a letter, and contain only lowercase letters, digits and hyphens."
  }
}

variable "region" {
  description = "Region of the cluster (and of the subnet)."
  type        = string
}

variable "location_type" {
  description = "\"regional\" (99.95% control-plane SLA, recommended for prod) or \"zonal\" (single zone, fee covered by the free-tier credit; for dev)."
  type        = string
  default     = "regional"

  validation {
    condition     = contains(["regional", "zonal"], var.location_type)
    error_message = "location_type must be \"regional\" or \"zonal\"."
  }
}

variable "zones" {
  description = "Zonal clusters: exactly one zone. Regional clusters: optional node locations (empty = every zone in the region)."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "network" {
  description = "VPC network name (the Shared VPC in FAST mode)."
  type        = string
}

variable "network_project_id" {
  description = "Project that owns the VPC (the Shared VPC host project). Empty means the cluster project."
  type        = string
  default     = ""
  nullable    = false
}

variable "subnetwork" {
  description = "Node subnet name."
  type        = string
}

variable "ip_range_pods" {
  description = "Name of the subnet's secondary range for Pods."
  type        = string
}

variable "ip_range_services" {
  description = "Name of the subnet's secondary range for Services."
  type        = string
}

variable "master_ipv4_cidr_block" {
  description = "/28 range for the private control plane."
  type        = string
  default     = "172.16.0.0/28"

  validation {
    condition     = can(cidrhost(var.master_ipv4_cidr_block, 0)) && endswith(var.master_ipv4_cidr_block, "/28")
    error_message = "master_ipv4_cidr_block must be a valid /28 CIDR."
  }
}

variable "node_pool" {
  description = "The platform node pool. Sizes are per zone. ztunnel, istio-cni, OBI and node-exporter run on every node, so keep nodes at 4 vCPU or more."
  type = object({
    machine_type = optional(string, "e2-standard-4")
    min_per_zone = optional(number, 1)
    max_per_zone = optional(number, 2)
    spot         = optional(bool, false)
    disk_size_gb = optional(number, 50)
    disk_type    = optional(string, "pd-balanced")
  })
  default  = {}
  nullable = false

  validation {
    condition     = var.node_pool.min_per_zone >= 0 && var.node_pool.max_per_zone >= var.node_pool.min_per_zone && var.node_pool.max_per_zone > 0
    error_message = "node_pool requires 0 <= min_per_zone <= max_per_zone and max_per_zone > 0."
  }
}

variable "maintenance" {
  description = <<-EOT
    Weekend maintenance window plus an exclusion that blocks GKE minor upgrades, so GKE stays inside
    Istio's supported Kubernetes range (risk R4). Lift the exclusion only after Istio supports the target
    minor (docs/runbooks/upgrades.md). Times are RFC 3339; recurrence is an RFC 5545 RRULE.
  EOT
  type = object({
    start_time = optional(string, "2026-01-03T02:00:00Z")
    end_time   = optional(string, "2026-01-03T10:00:00Z")
    recurrence = optional(string, "FREQ=WEEKLY;BYDAY=SA,SU")
    block_minor_upgrades = optional(object({
      enabled    = optional(bool, true)
      start_time = optional(string, "2026-12-20T00:00:00Z")
    }), {})
  })
  default  = {}
  nullable = false

  validation {
    condition = alltrue([
      for t in [var.maintenance.start_time, var.maintenance.end_time, var.maintenance.block_minor_upgrades.start_time] :
      can(formatdate("YYYY", t))
    ])
    error_message = "maintenance times must be RFC 3339 timestamps, e.g. 2026-01-03T02:00:00Z."
  }
}

variable "binary_authorization" {
  description = "Project Binary Authorization policy. Starts in DRYRUN; switch to ENFORCE once the allowlist is complete."
  type = object({
    mode               = optional(string, "DRYRUN")
    allowlist_patterns = optional(list(string), [])
  })
  default  = {}
  nullable = false

  validation {
    condition     = contains(["DRYRUN", "ENFORCE"], var.binary_authorization.mode)
    error_message = "binary_authorization.mode must be DRYRUN or ENFORCE."
  }
}

variable "backup_agent_enabled" {
  description = "Enable the Backup for GKE agent (required by the backup module)."
  type        = bool
  default     = false
}

variable "secret_manager_addon" {
  description = "Enable the GKE Secret Manager add-on (CSI file mounts for apps). External Secrets is the platform's default secret path."
  type        = bool
  default     = false
}

variable "database_encryption_key" {
  description = "Optional Cloud KMS key for application-layer Secrets encryption (CMEK). Null leaves it off."
  type        = string
  default     = null
}

variable "deletion_protection" {
  description = "Protect the cluster from terraform destroy."
  type        = bool
  default     = true
}

variable "labels" {
  description = "Resource labels for the cluster."
  type        = map(string)
  default     = {}
  nullable    = false
}
