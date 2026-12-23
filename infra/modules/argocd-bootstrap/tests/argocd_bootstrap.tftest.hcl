mock_provider "helm" {}
mock_provider "kubernetes" {}

variables {
  env = "prod"
  cluster_metadata = {
    cluster_name            = "gke-prod"
    project_id              = "test-project-01"
    region                  = "us-central1"
    artifact_registry_url   = "us-central1-docker.pkg.dev/test-project-01"
    domain                  = "platform.example.com"
    static_ip_name          = "gke-prod-edge"
    cert_map_name           = "gke-prod-edge"
    cloud_armor_policy_name = "gke-prod-edge"
    edge_backend_tls_secret = "platform-edge-tls"
    gitops_repo_url         = "https://github.com/example/gke-platform.git"
    gitops_revision         = "main"
    gitops_platform_path    = "gitops/platform"
  }
}

run "cluster_secret_carries_metadata" {
  command = plan

  assert {
    condition     = kubernetes_secret_v1.cluster.metadata[0].labels["platform"] == "enabled" && kubernetes_secret_v1.cluster.metadata[0].labels["env"] == "prod"
    error_message = "The cluster secret must carry platform=enabled and env=<env> for the root ApplicationSet selector."
  }

  assert {
    condition     = kubernetes_secret_v1.cluster.metadata[0].labels["argocd.argoproj.io/secret-type"] == "cluster"
    error_message = "The secret must be an Argo CD cluster secret."
  }

  assert {
    condition     = kubernetes_secret_v1.cluster.metadata[0].annotations["static_ip_name"] == "gke-prod-edge"
    error_message = "Layer-2 outputs must be published as annotations."
  }

  assert {
    condition     = length(kubernetes_secret_v1.repository) == 0
    error_message = "No repository secret for a public repository."
  }
}

run "root_applicationset_wiring" {
  command = plan

  assert {
    condition     = output.root_applicationset.generators[0].clusters.selector.matchLabels.platform == "enabled"
    error_message = "The root ApplicationSet must select clusters labelled platform=enabled."
  }

  assert {
    condition     = contains(output.root_applicationset.template.spec.source.helm.valueFiles, "values-{{ index .metadata.labels \"env\" }}.yaml")
    error_message = "values-<env>.yaml must be layered on values.yaml."
  }

  assert {
    condition = contains(
      [for p in output.root_applicationset.template.spec.source.helm.parameters : p.name],
      "edge.cloudArmorPolicyName"
    )
    error_message = "Cluster annotations must be passed to the platform chart as Helm parameters."
  }

  assert {
    condition     = contains(output.root_applicationset.template.spec.syncPolicy.syncOptions, "ServerSideApply=true")
    error_message = "The root Application must use server-side apply."
  }

  assert {
    condition     = output.root_applicationset.template.spec.syncPolicy.retry.refresh
    error_message = "A retry of the root Application must sync the latest commit, so a fix pushed meanwhile applies."
  }

  assert {
    condition     = helm_release.argocd.chart == "argo-cd" && helm_release.argocd.name == "argocd" && helm_release.argocd.namespace == "argocd"
    error_message = "Release name/namespace must match the self-managed argocd Application for the hand-off."
  }
}

run "private_repository_credentials" {
  command = plan

  variables {
    repository_credentials = { sshPrivateKey = "dummy" }
  }

  assert {
    condition     = length(kubernetes_secret_v1.repository) == 1
    error_message = "A repository secret is created when credentials are given."
  }
}

run "rejects_parameter_without_annotation" {
  command = plan

  variables {
    helm_parameters = { "gcp.projectNumber" = "project_number" }
  }

  expect_failures = [var.helm_parameters]
}

run "rejects_missing_gitops_metadata" {
  command = plan

  variables {
    cluster_metadata = { cluster_name = "gke-prod" }
  }

  expect_failures = [var.cluster_metadata]
}
