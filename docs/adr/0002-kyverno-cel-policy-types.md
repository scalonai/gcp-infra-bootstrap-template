# 0002 — Kyverno policies use the CEL policy types

**Status:** Accepted (2026-12-20)

## Context

Kyverno 1.20 (chart 3.10.0) deprecates `kyverno.io/v1` `ClusterPolicy`. It serves the CEL-based
`policies.kyverno.io/v1` types instead: `ValidatingPolicy` and `MutatingPolicy`, aligned with Kubernetes
`ValidatingAdmissionPolicy` and `MutatingAdmissionPolicy`. The design (D7) predates the deprecation and
speaks of Kyverno policies generically.

## Decision

Write every policy with the `policies.kyverno.io/v1` types (`gitops/components/policy/policies`):

- **Mesh guardrails, always `Deny`:**
  - only the Argo CD controller writes `PeerAuthentication`;
  - namespace mesh labels can only be changed by Argo CD, and only to ambient on creation;
  - pods in ambient namespaces cannot opt out.
- **General policies, `Audit` or `Deny` per `policy.kyverno.mode`,** failing open (`Ignore`) in audit mode and
  closed (`Fail`) in enforce mode:
  - trusted registries;
  - no `latest` tag;
  - resource requests and a memory limit;
  - no LoadBalancer or NodePort Services.
- **OTEL environment injection:** a `MutatingPolicy` with an ApplyConfiguration that adds missing `OTEL_*`
  variables per container.

## Consequences

- No deprecated API on day one, and no migration when `ClusterPolicy` is removed.
- CEL has sharp edges, documented in the templates:
  - label keys are read with `'key' in map` and `map['key']`, not optional chaining;
  - `matchConditions` cannot use variables.
- The policies were validated by schema (kubeconform against the chart's CRDs) and by render tests, but not
  by `kyverno test`. Validation S3 exercises them on a cluster. A `kyverno test` suite in CI would be a
  useful addition.
