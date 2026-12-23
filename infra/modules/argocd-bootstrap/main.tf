# Layer 3: the one hand-off from Terraform to Argo CD (§6.3).
#   1. Install Argo CD once. The platform chart's argocd Application (same chart, release name and
#      namespace) adopts the release; Terraform never touches it again (ignore_changes = all, risk R16).
#   2. Publish layer-2 outputs as annotations on the in-cluster Argo CD cluster secret.
#   3. Create the root ApplicationSet that renders gitops/platform for every cluster labelled platform=enabled.

locals {
  release_name = "argocd"

  cluster_labels = {
    "argocd.argoproj.io/secret-type" = "cluster"
    "platform"                       = "enabled"
    "env"                            = var.env
  }

  # Go templates evaluated by the ApplicationSet controller, not by Terraform or Helm.
  annotation = { for k in keys(var.cluster_metadata) : k => "{{ index .metadata.annotations \"${k}\" }}" }

  root_applicationset = {
    namespace         = var.namespace
    goTemplate        = true
    goTemplateOptions = ["missingkey=error"]
    generators = [{
      clusters = {
        selector = {
          matchLabels = { platform = "enabled" }
        }
      }
    }]
    template = {
      metadata = {
        name = "platform"
      }
      spec = {
        project = "default"
        source = {
          repoURL        = local.annotation["gitops_repo_url"]
          targetRevision = local.annotation["gitops_revision"]
          path           = local.annotation["gitops_platform_path"]
          helm = {
            releaseName = "platform"
            valueFiles  = ["values.yaml", "values-{{ index .metadata.labels \"env\" }}.yaml"]
            parameters = [
              for name, key in var.helm_parameters : { name = name, value = local.annotation[key] }
            ]
          }
        }
        destination = {
          server    = "{{ .server }}"
          namespace = var.namespace
        }
        syncPolicy = {
          automated   = { prune = true, selfHeal = true }
          syncOptions = ["ServerSideApply=true"]
          retry = {
            limit = 10
            # A retry syncs the latest commit, so a fix pushed during a failing sync applies at the next retry.
            refresh = true
            backoff = { duration = "10s", factor = 2, maxDuration = "5m" }
          }
        }
      }
    }
  }
}

resource "helm_release" "argocd" {
  name             = local.release_name
  namespace        = var.namespace
  create_namespace = true
  repository       = var.argocd_chart.repository
  chart            = "argo-cd"
  version          = var.argocd_chart.version
  values           = var.argocd_values
  wait             = true
  timeout          = 900

  lifecycle {
    # After bootstrap, Argo CD manages itself. Re-applying this layer must never touch the release.
    ignore_changes = all
  }
}

resource "kubernetes_secret_v1" "repository" {
  count = var.repository_credentials == null ? 0 : 1

  metadata {
    name      = "platform-gitops-repo"
    namespace = var.namespace
    labels = {
      "argocd.argoproj.io/secret-type" = "repository"
    }
  }

  data = merge(var.repository_credentials, {
    type = "git"
    url  = var.cluster_metadata["gitops_repo_url"]
  })

  depends_on = [helm_release.argocd]
}

resource "kubernetes_secret_v1" "cluster" {
  metadata {
    name        = "in-cluster"
    namespace   = var.namespace
    labels      = local.cluster_labels
    annotations = var.cluster_metadata
  }

  data = {
    name   = "in-cluster"
    server = "https://kubernetes.default.svc"
    config = jsonencode({ tlsClientConfig = { insecure = false } })
  }

  depends_on = [helm_release.argocd]
}

resource "helm_release" "root" {
  name       = "platform-root"
  namespace  = var.namespace
  repository = var.argocd_apps_chart.repository
  chart      = "argocd-apps"
  version    = var.argocd_apps_chart.version
  values     = [yamlencode({ applicationsets = { platform = local.root_applicationset } })]

  depends_on = [kubernetes_secret_v1.cluster, kubernetes_secret_v1.repository]
}
