variable "project_id" {
  description = "Project that hosts the repositories (the cluster project)."
  type        = string
}

variable "location" {
  description = "Repository region. Use the cluster region so pulls stay regional."
  type        = string
}

variable "upstreams" {
  description = "Remote repositories keyed by repository ID. Set docker_hub = true for Docker Hub, otherwise give the upstream uri."
  type = map(object({
    description = string
    docker_hub  = optional(bool, false)
    uri         = optional(string)
  }))
  default = {
    "docker-io" = {
      description = "Docker Hub cache (Istio images live on Docker Hub since 1.31)"
      docker_hub  = true
    }
    "ghcr-io" = {
      description = "GitHub Container Registry cache"
      uri         = "https://ghcr.io"
    }
    "quay-io" = {
      description = "Quay.io cache"
      uri         = "https://quay.io"
    }
    "registry-k8s-io" = {
      description = "Kubernetes registry cache"
      uri         = "https://registry.k8s.io"
    }
  }
  nullable = false

  validation {
    condition = alltrue([
      for k, v in var.upstreams : v.docker_hub != (v.uri != null)
    ])
    error_message = "Each upstream needs exactly one of docker_hub = true or a uri."
  }

  validation {
    condition = alltrue([
      for k, v in var.upstreams : can(regex("^[a-z]([a-z0-9-]*[a-z0-9])?$", k))
    ])
    error_message = "Repository IDs must be lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "docker_hub_credentials" {
  description = <<-EOT
    Optional Docker Hub credentials for authenticated upstream pulls. password_secret_version is a
    Secret Manager secret version resource name; the Artifact Registry service agent needs
    roles/secretmanager.secretAccessor on it.
  EOT
  type = object({
    username                = string
    password_secret_version = string
  })
  default = null
}

variable "labels" {
  description = "Labels applied to every repository."
  type        = map(string)
  default     = {}
  nullable    = false
}
