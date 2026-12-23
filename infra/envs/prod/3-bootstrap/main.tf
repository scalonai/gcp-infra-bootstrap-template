# Layer 3 — Bootstrap (§6.3). Run once per cluster; re-running only refreshes the cluster-secret metadata
# and the root ApplicationSet (the Argo CD release itself is ignored after the first apply).

data "terraform_remote_state" "cluster" {
  backend = "gcs"
  config = {
    bucket = var.state_bucket
    prefix = var.cluster_state_prefix
  }
}

data "google_secret_manager_secret_version" "repository_credentials" {
  count  = local.repository_credentials_secret == null ? 0 : 1
  secret = local.repository_credentials_secret
}

locals {
  cluster = data.terraform_remote_state.cluster.outputs
  # Null for a public repository. No try(): a layer 2 that has not output it yet must stop the apply, not
  # leave Argo CD without credentials.
  repository_credentials_secret = local.cluster.repository_credentials_secret

  registry = local.cluster.artifact_registry_url

  # Argo CD adopts this release through the platform chart, so install exactly the chart it pins.
  argocd_chart = yamldecode(file("${path.module}/../../../../gitops/platform/values.yaml")).charts.argocd

  # Same image rewrites the self-managed argocd Application applies (gitops/platform/templates/argocd.yaml),
  # so adoption by Argo CD causes no rollout.
  argocd_image_overrides = {
    global = { image = { repository = "${local.registry}/quay-io/argoproj/argocd" } }
    redis  = { image = { repository = "${local.registry}/docker-io/library/redis" } }
  }
}

module "argocd" {
  source = "../../../modules/argocd-bootstrap"

  env = local.cluster.env
  argocd_chart = {
    repository = local.argocd_chart.repoURL
    version    = local.argocd_chart.version
  }
  argocd_values = [
    file("${path.module}/../../../../gitops/components/argocd/values.yaml"),
    yamlencode(local.argocd_image_overrides),
  ]
  cluster_metadata = local.cluster.cluster_metadata
  repository_credentials = (
    local.repository_credentials_secret == null
    ? null
    : jsondecode(data.google_secret_manager_secret_version.repository_credentials[0].secret_data)
  )
}
