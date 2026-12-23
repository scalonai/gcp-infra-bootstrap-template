# Edge resources consumed by the GKE Gateway in gitops/components/ingress (decision D5, D16):
# a global static IP, apex + wildcard DNS records, a Certificate Manager map with a Google-managed
# certificate, a Cloud Armor policy, the self-signed certificate for the LB -> Istio gateway hop,
# and an uptime check on the public hostname.

locals {
  hostnames = [var.domain, "*.${var.domain}"]

  dns_project = coalesce(var.dns.project_id, var.project_id)

  waf_rules = {
    for i, rule in var.cloud_armor.preconfigured_waf_rules : rule => {
      priority = 1000 + i * 10
    }
  }
}

# --- Static IP and DNS -----------------------------------------------------------------------------

resource "google_compute_global_address" "edge" {
  project      = var.project_id
  name         = "${var.name}-edge"
  description  = "Global external ALB address for the GKE Gateway (${var.domain})"
  address_type = "EXTERNAL"
  ip_version   = "IPV4"
  labels       = var.labels
}

data "google_dns_managed_zone" "this" {
  project = local.dns_project
  name    = var.dns.zone_name
}

resource "google_dns_record_set" "edge" {
  for_each = toset(local.hostnames)

  project      = local.dns_project
  managed_zone = data.google_dns_managed_zone.this.name
  name         = "${each.value}."
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.edge.address]

  lifecycle {
    precondition {
      # The leading dots anchor the match at a label boundary: the apex or a subdomain of the zone.
      condition     = endswith(".${var.domain}.", ".${data.google_dns_managed_zone.this.dns_name}")
      error_message = "domain ${var.domain} is not inside DNS zone ${data.google_dns_managed_zone.this.dns_name}."
    }
  }
}

# --- Certificate Manager -------------------------------------------------------------------------------

resource "google_certificate_manager_dns_authorization" "edge" {
  project     = var.project_id
  name        = "${var.name}-edge"
  description = "DNS authorization for ${var.domain} and *.${var.domain}"
  domain      = var.domain
  labels      = var.labels
}

resource "google_dns_record_set" "dns_authorization" {
  project      = local.dns_project
  managed_zone = data.google_dns_managed_zone.this.name
  name         = google_certificate_manager_dns_authorization.edge.dns_resource_record[0].name
  type         = google_certificate_manager_dns_authorization.edge.dns_resource_record[0].type
  ttl          = 300
  rrdatas      = [google_certificate_manager_dns_authorization.edge.dns_resource_record[0].data]
}

resource "google_certificate_manager_certificate" "edge" {
  project     = var.project_id
  name        = "${var.name}-edge"
  description = "Google-managed certificate for ${join(", ", local.hostnames)}"
  labels      = var.labels

  managed {
    domains            = local.hostnames
    dns_authorizations = [google_certificate_manager_dns_authorization.edge.id]
  }
}

resource "google_certificate_manager_certificate_map" "edge" {
  project     = var.project_id
  name        = "${var.name}-edge"
  description = "Certificate map referenced by the GKE Gateway (networking.gke.io/certmap)"
  labels      = var.labels
}

resource "google_certificate_manager_certificate_map_entry" "edge" {
  for_each = toset(local.hostnames)

  project      = var.project_id
  name         = each.value == var.domain ? "${var.name}-apex" : "${var.name}-wildcard"
  map          = google_certificate_manager_certificate_map.edge.name
  hostname     = each.value
  certificates = [google_certificate_manager_certificate.edge.id]
  labels       = var.labels
}

# --- Cloud Armor ---------------------------------------------------------------------------------------

resource "google_compute_security_policy" "edge" {
  project     = var.project_id
  name        = "${var.name}-edge"
  description = "Edge WAF for ${var.domain}, attached through GCPBackendPolicy (mode: ${var.cloud_armor.mode})"
  type        = "CLOUD_ARMOR"

  dynamic "rule" {
    for_each = local.waf_rules
    content {
      action      = "deny(403)"
      priority    = rule.value.priority
      description = "Preconfigured WAF: ${rule.key}"
      # Preview logs matches without blocking, until the rules are tuned.
      preview = var.cloud_armor.mode == "preview"

      match {
        expr {
          expression = "evaluatePreconfiguredWaf('${rule.key}', {'sensitivity': ${var.cloud_armor.sensitivity}})"
        }
      }
    }
  }

  rule {
    action      = "allow"
    priority    = 2147483647
    description = "Default rule: allow"

    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }

  adaptive_protection_config {
    layer_7_ddos_defense_config {
      enable = var.cloud_armor.adaptive_protection
    }
  }
}

# --- LB -> Istio gateway re-encryption -------------------------------------------------------------------
# Google's edge-to-mesh reference re-encrypts the hop from the load balancer to the gateway. The load
# balancer does not validate backend certificates, so a self-signed certificate is enough. It is stored in
# Secret Manager and synced into istio-ingress by External Secrets. The private key is also in Terraform
# state, which lives in FAST's access-controlled, versioned GCS bucket.

resource "tls_private_key" "backend" {
  count = var.backend_tls ? 1 : 0

  algorithm   = "ECDSA"
  ecdsa_curve = "P256"
}

resource "tls_self_signed_cert" "backend" {
  count = var.backend_tls ? 1 : 0

  private_key_pem       = tls_private_key.backend[0].private_key_pem
  validity_period_hours = 24 * 365 * 3
  early_renewal_hours   = 24 * 30
  dns_names             = local.hostnames
  allowed_uses          = ["digital_signature", "key_encipherment", "server_auth"]

  subject {
    common_name  = var.domain
    organization = "edge-to-mesh"
  }
}

resource "google_secret_manager_secret" "backend_tls" {
  count = var.backend_tls ? 1 : 0

  project   = var.project_id
  secret_id = "platform-edge-tls"
  labels    = var.labels

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "backend_tls" {
  count = var.backend_tls ? 1 : 0

  secret = google_secret_manager_secret.backend_tls[0].id
  secret_data = jsonencode({
    "tls.crt" = tls_self_signed_cert.backend[0].cert_pem
    "tls.key" = tls_private_key.backend[0].private_key_pem
  })
}

# --- Uptime check on the public hostname ---------------------------------------------------------------------
# Catches a dead user path (LB, certificate, gateway). Paired with the Watchdog heartbeat, which catches a dead
# alerting pipeline. 4xx is accepted: the Istio gateway answers 404 for unrouted paths, which still proves the path.

resource "google_monitoring_uptime_check_config" "edge" {
  count = var.uptime_check.enabled ? 1 : 0

  project      = var.project_id
  display_name = "${var.name} edge (${var.domain})"
  timeout      = "10s"
  period       = "60s"

  http_check {
    path           = var.uptime_check.path
    port           = 443
    use_ssl        = true
    validate_ssl   = true
    request_method = "GET"

    accepted_response_status_codes {
      status_class = "STATUS_CLASS_2XX"
    }
    accepted_response_status_codes {
      status_class = "STATUS_CLASS_3XX"
    }
    accepted_response_status_codes {
      status_class = "STATUS_CLASS_4XX"
    }
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = var.domain
    }
  }
}

resource "google_monitoring_alert_policy" "uptime" {
  count = var.uptime_check.enabled ? 1 : 0

  project               = var.project_id
  display_name          = "${var.name} edge uptime check failing"
  combiner              = "OR"
  notification_channels = var.uptime_check.notification_channels
  user_labels           = var.labels

  conditions {
    display_name = "Uptime check failed from 2+ regions"

    condition_threshold {
      filter          = "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.check_id=\"${google_monitoring_uptime_check_config.edge[0].uptime_check_id}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "300s"

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.host"]
      }

      trigger {
        count = 1
      }
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = "The public edge ${var.domain} is failing uptime checks. See docs/runbooks/edge.md."
  }
}
