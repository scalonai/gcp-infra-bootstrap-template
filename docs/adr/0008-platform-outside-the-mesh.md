# 0008 — Platform components stay outside the mesh; tenants are always in it

**Status:** Accepted (2026-12-21). Supersedes the design's "every namespace in the mesh by default" (§3.3, r2).

## Context

The design enrolled every namespace in the ambient mesh unless it was listed in `mesh.outOfMesh`, and put
Argo CD, monitoring and (with PERMISSIVE) the collector in the mesh. On the first deployment, enrolling the
`argocd` namespace cut Argo CD off from itself: the argo-cd chart's NetworkPolicies allowed only Argo CD's
own ports, while in the mesh traffic arrives on HBONE (15008) and kubelet probes from 169.254.7.127. The
repo-server failed its probes, the platform install stopped, and Argo CD could not fetch its own fix.

The deeper issue is the dependency: Argo CD installs, upgrades and repairs the mesh, so it should never need
the mesh to work. The same holds for monitoring and alerting during a mesh incident.

## Decision

Mesh membership follows ownership, fixed per namespace in `gitops/platform/values.yaml`:

1. Argo CD is not in the mesh.
2. System-level components, managed by cluster operators, are outside the mesh by default.
3. Application-level components, managed by cluster tenants, are in the mesh with STRICT mTLS.

The one platform exception is `monitoring-mesh`: tenant pods accept only mTLS, so the scraper that reads
them must be a mesh client. It runs a second VMAgent that selects only namespaces in the mesh; the platform
scraper in `monitoring` selects the rest. Splitting it out keeps storage, dashboards and alerting outside.

`mesh.outOfMesh` is removed. `mesh.meshPermissive` remains, for tenant namespaces being onboarded.

## Consequences

- A broken mesh no longer stops Argo CD, admission webhooks, platform metrics or alerting. Only tenant
  traffic and tenant metrics depend on it.
- Platform traffic is plaintext, limited by default-deny NetworkPolicy that names each caller: the platform
  scraper on metrics ports, OTLP senders into the collector, the tenant scraper's writes, the ingress gateway
  to UI pods. The ingress gateway reaches Argo CD's UI over Argo CD's own (self-signed, unverified) TLS.
- Charts' own NetworkPolicies are turned off; a test fails if any chart ships one (risk R3).
- Inside the mesh, NetworkPolicy no longer separates tenant namespaces (risk R22): HBONE arrives from any
  mesh pod. A default-deny AuthorizationPolicy per tenant namespace is the follow-up.
