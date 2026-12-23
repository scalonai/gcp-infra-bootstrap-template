# 0010 — cert-manager and Kustomize's Helm support, for applications

**Status:** Accepted (2026-12-23). Amends D17.

## Context

D17 left cert-manager out because nothing in the platform needs it. Applications deployed on the cluster from
other repositories can:

- charts that ship an admission webhook often create an `Issuer` and a `Certificate` for it, and do not install
  without cert-manager's CRDs;
- patching an upstream chart with Kustomize (`helmCharts`) needs Argo CD to run it with `--enable-helm`.

Both are cluster-wide: cert-manager has one set of CRDs and webhooks per cluster, and Argo CD one set of
Kustomize build options. An application cannot bring its own without taking them over for everyone.

## Decision

- The platform installs cert-manager as a component, `components.certManager`, on by default. It is set up like
  the other operators: outside the mesh, restricted Pod Security, images through Artifact Registry, metrics and
  alerts.
- It creates no issuer. Applications bring their own.
- Argo CD's `kustomize.buildOptions` is `--enable-helm`.
- The platform itself depends on neither. The edge certificate still comes from Terraform
  ([ADR 0004](0004-edge-backend-tls-from-terraform.md)).

## Consequences

- Four more pods (one controller, two webhooks, one cainjector), which request 55m of CPU and 192 MiB in all.
- Turning the component off keeps its CRDs, and so every certificate. Nothing renews them meanwhile.
- A kustomization can name a Helm chart from any repository, and an AppProject's `sourceRepos` does not check it.
  The project's destinations and resource lists still limit what the chart may create, and changes to
  `gitops/apps` are still reviewed.
