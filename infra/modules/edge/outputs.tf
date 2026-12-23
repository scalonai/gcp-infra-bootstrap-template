output "static_ip_name" {
  description = "Name of the global static IP (networking.gke.io/addresses on the GKE Gateway)."
  value       = google_compute_global_address.edge.name
}

output "static_ip_address" {
  description = "The global static IP address."
  value       = google_compute_global_address.edge.address
}

output "cert_map_name" {
  description = "Certificate map name (networking.gke.io/certmap on the GKE Gateway)."
  value       = google_certificate_manager_certificate_map.edge.name
}

output "cloud_armor_policy_name" {
  description = "Cloud Armor policy name (GCPBackendPolicy securityPolicy)."
  value       = google_compute_security_policy.edge.name
}

output "backend_tls_secret_id" {
  description = "Secret Manager secret ID holding the LB -> gateway certificate (null when backend_tls is off)."
  value       = var.backend_tls ? google_secret_manager_secret.backend_tls[0].secret_id : null
}

output "hostnames" {
  description = "Hostnames served at the edge."
  value       = local.hostnames
}
