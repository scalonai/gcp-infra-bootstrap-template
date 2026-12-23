output "principals" {
  description = "IAM principal identifier of each Kubernetes service account, keyed like var.bindings."
  value       = local.principals
}
