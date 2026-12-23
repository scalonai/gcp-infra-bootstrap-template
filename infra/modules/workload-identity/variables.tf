variable "project_id" {
  description = "Cluster project, on which the roles are granted."
  type        = string
}

variable "workload_pool" {
  description = <<-EOT
    Workload identity pool of the cluster. Pass the cluster's own output, not a name built from the project:
    the pool only exists once the project's first cluster does, and the grants must wait for it.
  EOT
  type        = string

  validation {
    condition     = endswith(var.workload_pool, ".svc.id.goog")
    error_message = "workload_pool must be a GKE pool, <project>.svc.id.goog."
  }
}

variable "bindings" {
  description = <<-EOT
    Project roles per Kubernetes service account, keyed by a short name. An optional IAM condition
    applies to every role of the binding; "$${project_number}" in its expression is substituted.
  EOT
  type = map(object({
    namespace       = string
    service_account = string
    roles           = list(string)
    condition = optional(object({
      title       = string
      expression  = string
      description = optional(string)
    }))
  }))
  nullable = false

  validation {
    condition = alltrue([
      for k, b in var.bindings :
      can(regex("^[a-z0-9]([-a-z0-9]*[a-z0-9])?$", b.namespace)) && can(regex("^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$", b.service_account))
    ])
    error_message = "namespace and service_account must be valid Kubernetes names."
  }

  validation {
    condition     = alltrue([for k, b in var.bindings : length(b.roles) > 0 && alltrue([for r in b.roles : startswith(r, "roles/")])])
    error_message = "Each binding needs at least one role, written as roles/<name>."
  }
}
