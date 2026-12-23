# Consumed by 3-bootstrap through terraform_remote_state.

output "env" {
  description = "Environment name."
  value       = var.env
}

output "cluster_name" {
  description = "Cluster name."
  value       = module.cluster.name
}

output "cluster_location" {
  description = "Cluster location."
  value       = module.cluster.location
}

output "endpoint_dns" {
  description = "DNS-based control-plane endpoint (IAM-gated)."
  value       = module.cluster.endpoint_dns
}

output "artifact_registry_url" {
  description = "Base URL of the Artifact Registry remote repositories."
  value       = module.registry.registry_url
}

output "cluster_metadata" {
  description = "Published as annotations on the Argo CD cluster secret and passed to gitops/platform (GitOps Bridge pattern)."
  value = {
    cluster_name            = module.cluster.name
    project_id              = var.project_id
    region                  = var.region
    artifact_registry_url   = module.registry.registry_url
    domain                  = var.domain
    static_ip_name          = module.edge.static_ip_name
    cert_map_name           = module.edge.cert_map_name
    cloud_armor_policy_name = module.edge.cloud_armor_policy_name
    edge_backend_tls_secret = coalesce(module.edge.backend_tls_secret_id, "")
    gitops_repo_url         = var.gitops.repo_url
    gitops_revision         = var.gitops.revision
    gitops_platform_path    = var.gitops.platform_path
  }
}

output "repository_credentials_secret" {
  description = "Secret Manager secret with Argo CD's credentials for a private repository (null for a public one). Layer 3 reads it."
  value       = var.gitops.credentials_secret
}

output "backup_restore_plan_id" {
  description = "Backup for GKE restore plan (null when backup is disabled)."
  value       = var.backup_for_gke.enabled ? module.backup[0].restore_plan_id : null
}

output "get_credentials_command" {
  description = "kubectl access over the DNS endpoint (needs container.clusters.connect)."
  value       = "gcloud container clusters get-credentials ${module.cluster.name} --location ${module.cluster.location} --project ${var.project_id} --dns-endpoint"
}
