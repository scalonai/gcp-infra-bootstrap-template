locals {
  # §6.1, plus iap.googleapis.com so the ui.exposure: iap toggle never needs a Terraform run (§7.4 rule 1).
  # Keep in sync with templates/cluster/project.yaml, from which configure.py writes each cluster's project.
  services = [
    "artifactregistry.googleapis.com",
    "binaryauthorization.googleapis.com",
    "certificatemanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "dns.googleapis.com",
    "gkebackup.googleapis.com",
    "iamcredentials.googleapis.com",
    "iap.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "secretmanager.googleapis.com",
    "telemetry.googleapis.com",
  ]

  webhook_ports = ["8443", "9443", "10250", "15017"]
  gateway_ports = ["80", "443", "8080", "8443", "15021"]

  google_lb_ranges = ["35.191.0.0/16", "130.211.0.0/22"]
}
