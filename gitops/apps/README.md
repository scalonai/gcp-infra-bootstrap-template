# Team workloads

Each application namespace has a folder here, named after the namespace:

```
gitops/apps/
  apps-payments/        # plain manifests, a kustomization.yaml, or a Helm chart
    deployment.yaml
    service.yaml
    httproute.yaml
```

To add one:

1. Create `gitops/apps/apps-<name>/` with the workload manifests.
2. Add `apps-<name>` to `apps.namespaces` in `config.toml`, and run
   `foundation/scripts/configure.py`.

The platform then creates the namespace (wave −2, Pod Security `restricted`, enrolled in the ambient mesh
with the mesh default) and an Argo CD Application for the folder (wave 3, `apps` AppProject).

Rules enforced by the `apps` AppProject and Kyverno:

- Only the `apps-*` namespaces, and no cluster-scoped objects.
- No `PeerAuthentication`, `Gateway`, `ResourceQuota` or `LimitRange`: mesh and edge settings live in
  `values-<env>.yaml`. Ask for a waypoint with `mesh.waypoints`.
- Expose a service with an `HTTPRoute` attached to the Istio ingress gateway, not a LoadBalancer:

  ```yaml
  apiVersion: gateway.networking.k8s.io/v1
  kind: HTTPRoute
  metadata:
    name: payments
    namespace: apps-payments
  spec:
    parentRefs:
      - name: ingress
        namespace: istio-ingress
    hostnames: ["payments.platform.example.com"]
    rules:
      - backendRefs:
          - name: payments
            port: 8080
  ```
- Images from the project's Artifact Registry (`<region>-docker.pkg.dev/<project>/...`), pinned (no
  `latest`), with CPU and memory requests and a memory limit (Audit or Deny, per `policy.kyverno.mode`).
- OpenTelemetry SDKs are pointed at the collector through `OTEL_*` variables Kyverno injects into pods;
  opt a pod out with the annotation `platform.gke.io/otel-inject: "false"`.
