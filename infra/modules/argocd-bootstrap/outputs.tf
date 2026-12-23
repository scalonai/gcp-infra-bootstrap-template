output "argocd_namespace" {
  description = "Namespace Argo CD runs in."
  value       = var.namespace
}

output "root_applicationset" {
  description = "The root ApplicationSet spec (for review; the live object is owned by the platform-root release)."
  value       = local.root_applicationset
}
