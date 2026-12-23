output "name" {
  description = "Cluster name."
  value       = module.gke.name
}

output "location" {
  description = "Cluster location (region or zone)."
  value       = module.gke.location
}

output "cluster_id" {
  description = "Fully qualified cluster ID (projects/.../locations/.../clusters/...)."
  value       = module.gke.cluster_id
}

output "endpoint_dns" {
  description = "DNS-based control-plane endpoint. Reachable from anywhere, gated by IAM (container.clusters.connect + RBAC)."
  value       = module.gke.endpoint_dns
}

output "node_service_account" {
  description = "Email of the node service account."
  value       = module.gke.service_account
}

output "identity_namespace" {
  description = "Workload Identity pool of the cluster."
  value       = module.gke.identity_namespace
}

output "hardened_settings" {
  description = "Effective hardened settings passed to the CFT module, for review."
  value       = local.hardened
}

output "binary_authorization_enforcement_mode" {
  description = "Enforcement mode of the project's default Binary Authorization rule."
  value       = google_binary_authorization_policy.this.default_admission_rule[0].enforcement_mode
}
