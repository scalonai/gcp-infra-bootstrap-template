# Copy these into the cluster's ../clusters/<key>.tfvars (project_id and the network block).

output "project_id" {
  description = "Cluster project ID."
  value       = module.project.project_id
}

output "network" {
  description = "The network block expected by 2-cluster (network.project_id equals project_id in standalone mode)."
  value = {
    project_id        = module.project.project_id
    name              = module.vpc.name
    subnetwork        = var.network.subnet_name
    ip_range_pods     = var.network.pods_range_name
    ip_range_services = var.network.services_range_name
  }
}
