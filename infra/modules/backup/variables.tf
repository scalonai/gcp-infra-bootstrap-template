variable "project_id" {
  description = "Cluster project."
  type        = string
}

variable "location" {
  description = "Region for the backup and restore plans."
  type        = string
}

variable "cluster_name" {
  description = "Cluster name, used to name the plans."
  type        = string
}

variable "cluster_id" {
  description = "Fully qualified cluster ID (projects/.../locations/.../clusters/...)."
  type        = string

  validation {
    condition     = can(regex("^projects/[^/]+/locations/[^/]+/clusters/[^/]+$", var.cluster_id))
    error_message = "cluster_id must look like projects/<p>/locations/<l>/clusters/<name>."
  }
}

variable "namespaces" {
  description = "Namespaces to back up. Only stateful ones: Grafana and Alertmanager config come from Git."
  type        = list(string)
  default     = ["monitoring"]

  validation {
    condition     = length(var.namespaces) > 0
    error_message = "At least one namespace is required; disable the module instead of passing an empty list."
  }
}

variable "retain_days" {
  description = "Days each backup is kept."
  type        = number
  default     = 7

  validation {
    condition     = var.retain_days >= 1 && var.retain_days <= 365
    error_message = "retain_days must be between 1 and 365."
  }
}

variable "cron_schedule" {
  description = "Backup schedule (cron, UTC)."
  type        = string
  default     = "0 3 * * *"
}

variable "labels" {
  description = "Labels for the plans."
  type        = map(string)
  default     = {}
  nullable    = false
}
