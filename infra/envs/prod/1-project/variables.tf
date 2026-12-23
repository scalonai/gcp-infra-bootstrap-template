variable "region" {
  description = "Region of the subnet (and of the cluster in layer 2)."
  type        = string
}

variable "project" {
  description = "The cluster project."
  type = object({
    name            = string
    prefix          = optional(string)
    parent          = string # folders/<id> or organizations/<id>
    billing_account = string
    # Principals that run layers 2-3 (e.g. the CI service account); granted roles/owner on the project.
    iac_principals = optional(list(string), [])
  })

  validation {
    condition     = can(regex("^(organizations|folders)/[0-9]+$", var.project.parent))
    error_message = "project.parent must be folders/<id> or organizations/<id>."
  }
}

variable "network" {
  description = "VPC and subnet plan (§6.1). Defaults match the design's example network plan."
  type = object({
    name                = optional(string, "prod-0")
    subnet_name         = optional(string, "prod-gke")
    pods_range_name     = optional(string, "pods")
    services_range_name = optional(string, "services")
    ranges = optional(object({
      nodes         = optional(string, "10.10.0.0/24")
      pods          = optional(string, "10.20.0.0/18")
      services      = optional(string, "10.30.0.0/22")
      control_plane = optional(string, "172.16.0.0/28")
    }), {})
  })
  default  = {}
  nullable = false

  validation {
    condition = alltrue([
      for r in values(var.network.ranges) : can(cidrhost(r, 0))
    ])
    error_message = "All network ranges must be valid CIDRs."
  }
}

variable "labels" {
  description = "Project labels."
  type        = map(string)
  default     = {}
  nullable    = false
}
