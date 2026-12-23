output "argocd_namespace" {
  description = "Namespace Argo CD runs in."
  value       = module.argocd.argocd_namespace
}

output "argocd_ui" {
  description = "How to reach the Argo CD UI (port-forward by default; ui.exposure: iap adds an IAP hostname)."
  value       = "kubectl -n ${module.argocd.argocd_namespace} port-forward svc/argocd-server 8080:80"
}
