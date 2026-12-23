variable "project_id" {
  description = "Cluster project (load balancer, certificates and Cloud Armor live here)."
  type        = string
}

variable "name" {
  description = "Prefix for resource names, usually the cluster name."
  type        = string

  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]{0,40}[a-z0-9])?$", var.name))
    error_message = "name must be lowercase letters, digits and hyphens (max 42 chars)."
  }
}

variable "domain" {
  description = "Edge domain. Records and the certificate cover the apex and *.<domain>."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.)+[a-z]{2,}$", var.domain))
    error_message = "domain must be a lowercase DNS name without a trailing dot, e.g. platform.example.com."
  }
}

variable "dns" {
  description = "Existing Cloud DNS managed zone that contains the domain. project_id defaults to the cluster project."
  type = object({
    zone_name  = string
    project_id = optional(string)
  })
}

variable "cloud_armor" {
  description = "Cloud Armor policy. Start in preview (log only) and switch to enforce once tuned."
  type = object({
    mode                = optional(string, "preview")
    sensitivity         = optional(number, 1)
    adaptive_protection = optional(bool, true)
    preconfigured_waf_rules = optional(list(string), [
      "sqli-v33-stable",
      "xss-v33-stable",
      "lfi-v33-stable",
      "rfi-v33-stable",
      "rce-v33-stable",
      "methodenforcement-v33-stable",
      "scannerdetection-v33-stable",
      "protocolattack-v33-stable",
      "sessionfixation-v33-stable",
    ])
  })
  default  = {}
  nullable = false

  validation {
    condition     = contains(["preview", "enforce"], var.cloud_armor.mode)
    error_message = "cloud_armor.mode must be preview or enforce."
  }

  validation {
    condition     = var.cloud_armor.sensitivity >= 1 && var.cloud_armor.sensitivity <= 4
    error_message = "cloud_armor.sensitivity must be 1-4 (1 = fewest false positives)."
  }
}

variable "backend_tls" {
  description = "Create the self-signed certificate (in Secret Manager as platform-edge-tls) for HTTPS between the load balancer and the Istio gateway."
  type        = bool
  default     = true
}

variable "uptime_check" {
  description = "Cloud Monitoring uptime check and alert on the public hostname."
  type = object({
    enabled               = optional(bool, true)
    path                  = optional(string, "/")
    notification_channels = optional(list(string), [])
  })
  default  = {}
  nullable = false
}

variable "labels" {
  description = "Labels for resources that support them."
  type        = map(string)
  default     = {}
  nullable    = false
}
