variable "env" {
  description = "Environment name. Becomes the env label on the cluster secret and selects gitops/platform/values-<env>.yaml."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,19}$", var.env))
    error_message = "env must be a short lowercase name, e.g. prod or sandbox."
  }
}

variable "namespace" {
  description = "Argo CD namespace. Must match the argocd Application in gitops/platform."
  type        = string
  default     = "argocd"
}

variable "argocd_chart" {
  description = "Argo CD Helm chart. Argo CD adopts the release afterwards, so callers pass the chart the platform pins (charts.argocd in gitops/platform/values.yaml)."
  type = object({
    repository = optional(string, "https://argoproj.github.io/argo-helm")
    # renovate: datasource=helm depName=argo-cd registryUrl=https://argoproj.github.io/argo-helm
    version = optional(string, "10.20.12")
  })
  default  = {}
  nullable = false
}

variable "argocd_apps_chart" {
  description = "argocd-apps Helm chart, used to create the root ApplicationSet."
  type = object({
    repository = optional(string, "https://argoproj.github.io/argo-helm")
    # renovate: datasource=helm depName=argocd-apps registryUrl=https://argoproj.github.io/argo-helm
    version = optional(string, "2.0.10")
  })
  default  = {}
  nullable = false
}

variable "argocd_values" {
  description = "Values documents for the bootstrap install. Pass the same values the self-managed argocd Application uses, so the hand-off causes no rollout."
  type        = list(string)
  default     = []
  nullable    = false
}

variable "cluster_metadata" {
  description = <<-EOT
    Layer-2 outputs published as annotations on the Argo CD cluster secret (the GitOps Bridge pattern).
    The root ApplicationSet reads them and passes them to the platform chart as Helm parameters.
    Keys must be valid annotation names without a prefix (letters, digits, '-', '_', '.').
  EOT
  type        = map(string)
  nullable    = false

  validation {
    condition     = alltrue([for k, v in var.cluster_metadata : can(regex("^[a-z0-9]([-_.a-z0-9]*[a-z0-9])?$", k))])
    error_message = "cluster_metadata keys must be lowercase annotation names without a prefix."
  }

  validation {
    condition     = alltrue([for k in ["gitops_repo_url", "gitops_revision", "gitops_platform_path"] : contains(keys(var.cluster_metadata), k)])
    error_message = "cluster_metadata must include gitops_repo_url, gitops_revision and gitops_platform_path."
  }
}

variable "helm_parameters" {
  description = "Platform chart Helm parameter name => cluster_metadata key. Every referenced key must exist in cluster_metadata."
  type        = map(string)
  default = {
    "cluster.name"              = "cluster_name"
    "gcp.projectId"             = "project_id"
    "gcp.region"                = "region"
    "registry.url"              = "artifact_registry_url"
    "edge.domain"               = "domain"
    "edge.staticIpName"         = "static_ip_name"
    "edge.certMapName"          = "cert_map_name"
    "edge.cloudArmorPolicyName" = "cloud_armor_policy_name"
    "edge.backendTlsSecret"     = "edge_backend_tls_secret"
    "gitops.repoURL"            = "gitops_repo_url"
    "gitops.targetRevision"     = "gitops_revision"
  }
  nullable = false

  validation {
    condition     = alltrue([for name, key in var.helm_parameters : contains(keys(var.cluster_metadata), key)])
    error_message = "Every helm_parameters value must be a key of cluster_metadata."
  }
}

variable "repository_credentials" {
  description = <<-EOT
    Fields of the Argo CD repository secret for a private Git repository, for example
    { sshPrivateKey = "..." } or { githubAppID = "...", githubAppInstallationID = "...", githubAppPrivateKey = "..." }.
    Null for a public repository. Read it from Secret Manager in the root module; never put it in Git.
  EOT
  type        = map(string)
  default     = null
  sensitive   = true
}
