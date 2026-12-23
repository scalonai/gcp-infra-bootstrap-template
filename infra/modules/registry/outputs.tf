output "registry_url" {
  description = "Base URL of the remote repositories (<region>-docker.pkg.dev/<project>). Image paths are <registry_url>/<repository-id>/<upstream path>."
  value       = local.registry_url
}

output "repositories" {
  description = "Full URL of each remote repository, keyed by repository ID."
  value       = { for k, r in google_artifact_registry_repository.remote : k => "${local.registry_url}/${r.repository_id}" }
}

output "allowlist_patterns" {
  description = "Binary Authorization name patterns that admit every image served by these repositories."
  value       = ["${local.registry_url}/**"]
}
