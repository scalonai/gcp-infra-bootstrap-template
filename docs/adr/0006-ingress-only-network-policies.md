# 0006 — Network policies restrict ingress only

**Status:** Accepted (2026-12-20)

## Context

Every managed namespace gets a default-deny NetworkPolicy (§6.7). Egress restrictions would have to allow:

- Google APIs (Cloud Trace, Secret Manager, the metadata server for workload identity);
- Artifact Registry;
- DNS;
- istiod and the HBONE paths between ztunnels.

Most of those go to Google-owned ranges that change over time.

## Decision

Default-deny applies to ingress, with explicit allows for:

- the namespace itself;
- the control plane;
- ambient traffic, in namespaces in the mesh;
- monitoring scrapes;
- istiod;
- Google front ends to the gateway;
- the named plaintext callers of platform namespaces outside the mesh ([ADR 0008](0008-platform-outside-the-mesh.md)).

Egress is unrestricted.

## Consequences

- A compromised pod can reach the internet through Cloud NAT. Egress control, if required, belongs in a
  later iteration: FQDN network policies or Secure Web Proxy (the FAST add-on), and mesh egress policy for
  enrolled workloads.
- Nothing breaks when Google changes API ranges.
