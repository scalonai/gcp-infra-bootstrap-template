# Mesh enrollment and mTLS rollout

The model (design §3.3, §6.5):

| Namespace | Labels | Inbound mTLS |
| :- | :- | :- |
| Tenant (`apps-*`, `default`), and `monitoring-mesh` | `istio.io/dataplane-mode=ambient` | `mesh.defaultMtls` (STRICT in prod) |
| Tenant listed in `mesh.meshPermissive` | ambient | PERMISSIVE: plaintext accepted while onboarding |
| Every other platform namespace | `istio.io/dataplane-mode=none`; also excluded in istio-cni | none (not in the mesh) |
| GKE system namespaces (`kube-*`, `gke-*`, `gmp-*`) | untouched | none (fixed in the chart) |

Membership follows ownership and is fixed in `gitops/platform/values.yaml`
([ADR 0008](../adr/0008-platform-outside-the-mesh.md)): operators' components stay outside, so a mesh
failure cannot stop Argo CD, webhooks, platform metrics or alerting.

- Only Argo CD may change a namespace's mesh labels or write a `PeerAuthentication`. The Kyverno mesh
  guardrails deny everyone else, whatever `policy.kyverno.mode` says. Every change below is therefore a pull
  request to `gitops/platform/values-<env>.yaml`.
- Pods in ambient namespaces cannot opt out (`istio.io/dataplane-mode=none` on the pod, or the
  bypass-inbound-capture annotation).

## Onboarding a tenant namespace that has plaintext clients

1. Add it to `mesh.meshPermissive`, then merge. Its workloads join the mesh, and mesh clients use mTLS
   while plaintext clients keep working.
2. Find the remaining plaintext clients in Grafana. Look at `istio_tcp_connections_opened_total` with
   `connection_security_policy!="mutual_tls"` for the namespace (ztunnel metrics).
3. Move or fix those clients. Then remove the namespace from the list, so it falls back to STRICT.

## Putting a platform namespace in the mesh

Only with a stated reason, as for `monitoring-mesh`: set `mesh: true` on its entry in
`gitops/platform/values.yaml`, and update the membership test in `tests/test_platform.py`.

- Running pods are enrolled by istio-cni without a restart. Validation S3 asks to confirm this on GKE; until
  you have, plan a rolling restart of the namespace's workloads.
- Webhook servers must keep working from the private control plane. The control plane is not in the mesh,
  so a STRICT webhook namespace rejects it.
- Turn off the charts' own NetworkPolicies first: they allow only application ports, and in the mesh traffic
  arrives on 15008 and probes from `169.254.7.127`. This is how Argo CD cut itself off (ADR 0008).

## Rolling the whole mesh back to PERMISSIVE

Set `mesh.defaultMtls: PERMISSIVE`. The namespace exception PeerAuthentications disappear
(`mesh.meshPermissive` is then redundant), and the mesh-wide policy becomes PERMISSIVE. `DISABLE` is rejected: ambient mode has no
plaintext-only setting.

## Network policies

Every managed namespace is default-deny for ingress. The platform allows:

- traffic within the namespace;
- the control plane and konnectivity;
- in the mesh: HBONE on 15008, and kubelet probes, which ztunnel rewrites to come from `169.254.7.127`;
- outside the mesh: scrapes from `monitoring` on `network.metricsPorts`;
- OTLP into `otel` from tenant namespaces, `istio-ingress` and node IPs;
- the tenant scraper (`monitoring-mesh`) writing to VictoriaMetrics;
- the ingress gateway to platform UI pods (IAP);
- istiod's ports;
- Google front ends to the ingress gateway.

Inside the mesh these rules no longer separate namespaces: HBONE arrives from any mesh pod (design R22).

When a pod in a newly enrolled namespace fails its probes, first check that the `allow-ambient` policy
exists in the namespace (`kubectl get networkpolicy -n <ns>`).

## ztunnel or istio-cni not ready

`ZtunnelNotReady` and `IstioCniNotReady` point here.

- **ztunnel down on a node**: pods on that node cannot reach STRICT services, and their inbound mesh
  traffic fails.
- **istio-cni down on a node**: new pods there are not added to the mesh. They start, but cannot talk to
  STRICT services.

1. `kubectl get pods -n istio-system -o wide -l app=ztunnel` (or `-l app=istio-cni`): find the node
   and the pod state.
2. `kubectl describe` and `kubectl logs` the pod. Common causes:
   - node resource pressure;
   - the DaemonSet blocked by the `istio-system` ResourceQuota for `system-node-critical` pods (GKE requires
     one; the charts create it);
   - a failed image pull from the Artifact Registry remote repository.
3. If the node is unhealthy, cordon and drain it. GKE replaces it.

To check a workload's enrollment, run `istioctl ztunnel-config workloads | grep <pod>`. The protocol is
`HBONE` for enrolled pods and `TCP` for the rest.
