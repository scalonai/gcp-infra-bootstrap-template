# Standalone mode (§4): use only when an organization and folder structure already exist and FAST
# (layer 1) is skipped. Creates the cluster project and its VPC with Fabric's project and net-vpc
# modules at the pinned release. Layers 2-4 consume only project_id, network, subnetwork and the
# secondary range names, so they are unchanged.

module "project" {
  source = "../../../../foundation/fabric/modules/project"

  name            = var.project.name
  prefix          = var.project.prefix
  parent          = var.project.parent
  billing_account = var.project.billing_account
  services        = local.services
  labels          = var.labels

  iam_by_principals = {
    for p in var.project.iac_principals : p => ["roles/owner"]
  }
}

module "vpc" {
  source = "../../../../foundation/fabric/modules/net-vpc"

  project_id = module.project.project_id
  name       = var.network.name
  subnets = [{
    name          = var.network.subnet_name
    region        = var.region
    ip_cidr_range = var.network.ranges.nodes
    secondary_ip_ranges = {
      (var.network.pods_range_name)     = { ip_cidr_range = var.network.ranges.pods }
      (var.network.services_range_name) = { ip_cidr_range = var.network.ranges.services }
    }
  }]
}

module "nat" {
  source = "../../../../foundation/fabric/modules/net-cloudnat"

  project_id     = module.project.project_id
  region         = var.region
  name           = "${var.network.name}-nat"
  router_network = module.vpc.self_link
}

# Private control plane -> admission webhooks on nodes. GKE only opens 443/10250 automatically; these
# are the webhook target ports used by istiod (15017), Kyverno and the VictoriaMetrics operator (9443),
# External Secrets (10250) and common 8443 webhooks.
resource "google_compute_firewall" "control_plane_webhooks" {
  project       = module.project.project_id
  name          = "${var.network.name}-allow-gke-control-plane-webhooks"
  network       = module.vpc.name
  direction     = "INGRESS"
  source_ranges = [var.network.ranges.control_plane]

  allow {
    protocol = "tcp"
    ports    = local.webhook_ports
  }
}

# Google front ends -> Istio ingress gateway pods (container-native load balancing via NEGs): tenant
# traffic on 80/443, platform UIs behind IAP on 8080/8443, health checks on 15021.
resource "google_compute_firewall" "lb_to_gateway" {
  project       = module.project.project_id
  name          = "${var.network.name}-allow-google-lb-to-gateway"
  network       = module.vpc.name
  direction     = "INGRESS"
  source_ranges = local.google_lb_ranges

  allow {
    protocol = "tcp"
    ports    = local.gateway_ports
  }
}
