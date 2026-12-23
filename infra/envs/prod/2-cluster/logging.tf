# Cloud Logging exclusion filters (§6.6 Logs). GKE system and workload logs otherwise go to Cloud Logging
# with the default 30-day retention, which carries no retention charge.

locals {
  log_exclusion_filters = {
    health-checks = {
      enabled     = var.log_exclusions.health_checks
      description = "Google load balancer health checks hitting the edge and the Istio gateway"
      filter      = <<-EOT
        (resource.type="http_load_balancer" AND httpRequest.userAgent=~"^GoogleHC/")
        OR (resource.type="k8s_container" AND (textPayload=~"GoogleHC/" OR jsonPayload.user_agent=~"GoogleHC/"))
      EOT
    }
    probe-noise = {
      enabled     = var.log_exclusions.probe_noise
      description = "Successful kubelet liveness/readiness probe requests logged by workloads"
      filter      = <<-EOT
        resource.type="k8s_container"
        AND (textPayload=~"kube-probe/" OR jsonPayload.user_agent=~"kube-probe/" OR jsonPayload.userAgent=~"kube-probe/")
        AND severity<=INFO
      EOT
    }
  }
}

resource "google_logging_project_exclusion" "this" {
  for_each = { for k, v in local.log_exclusion_filters : k => v if v.enabled }

  project     = var.project_id
  name        = "${var.cluster_name}-${each.key}"
  description = each.value.description
  filter      = trimspace(each.value.filter)
}
