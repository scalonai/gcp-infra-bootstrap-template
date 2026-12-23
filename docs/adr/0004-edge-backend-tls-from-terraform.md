# 0004 — The LB → gateway certificate comes from Terraform

**Status:** Accepted (2026-12-20)

## Context

The edge (D5) terminates public TLS on the global external load balancer with Certificate Manager. The hop
from the load balancer to the Istio ingress gateway should also be encrypted. That needs a certificate on
the gateway. cert-manager is excluded (D17), and Google front ends do not validate backend certificates.

## Decision

The edge module generates a self-signed ECDSA certificate for the edge hostnames:

- valid for three years, replaced 30 days before expiry on any layer-2 apply;
- stored in Secret Manager as `platform-edge-tls`.

External Secrets copies it into `istio-ingress/edge-backend-tls`, which the Istio `Gateway` serves on 443.
Injecting an empty `edge.backendTlsSecret` switches the hop to HTTP.

## Consequences

- No in-cluster certificate controller, and nothing to renew in the cluster.
- The private key is in Terraform state. The state bucket is access-controlled and versioned, which is the
  same trust boundary as the rest of layer 2.
- Rotation depends on layer 2 being applied at least yearly: run `terraform-deploy` if nothing else has.
