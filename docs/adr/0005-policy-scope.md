# 0005 — Policy scope: guardrails exempt Argo CD; hygiene policies target applications

**Status:** Accepted (2026-12-20)

## Context

The mesh guardrails (§6.7) must stop anyone from weakening mTLS: no `PeerAuthentication` writes, no changes
to namespace mesh labels, no pod opt-outs. But the platform itself writes those objects through Argo CD.
General hygiene policies (pinned tags, resource requests, trusted registries) would also flag upstream
platform charts that the platform does not control.

## Decision

- The guardrails exempt exactly one identity: the Argo CD application controller's service account. Changes
  to the mesh therefore go through Git and review.
- GKE system namespaces (`kube-*`, `gke-*`, `gmp-*`) are outside the namespace-label guardrail: GKE manages
  them, and they are never in the mesh.
- The general policies apply to namespaces labelled `platform.gke.io/tier: apps`: team namespaces and
  `default`. Platform namespaces are covered by the trusted-registry policy (all managed namespaces) and by
  CI's image and Pod Security checks on the upstream renders.
- The `gcpsm` ClusterSecretStore serves only `tier: platform` namespaces. Its identity can read only
  `platform-*` secrets, and applications get their own store if they need one.

## Consequences

- Anyone who can change `values-<env>.yaml` on `main` can change the mesh. Branch protection and review on
  that file are the control.
- Platform charts are not blocked by policies written for application workloads.
