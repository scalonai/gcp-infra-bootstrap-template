# Edge

```
client ─HTTPS─▶ GKE Gateway "edge" (global external ALB, static IP, Certificate Manager map, Cloud Armor)
       ─HTTPS─▶ Istio ingress gateway (istio-ingress, container-native NEGs)
       ─HBONE─▶ workloads, routed by HTTPRoutes attached to the Istio Gateway "ingress"
```

| Piece | Owner |
| :- | :- |
| Static IP, DNS records (apex + wildcard) in the zone `platform-edge` of the network project, certificate + DNS authorization, certificate map, Cloud Armor policy, uptime check | Terraform, `infra/modules/edge` (layer 2) |
| The zone `platform-edge` of `edge.domain`, shared by every cluster | FAST 2-networking (`foundation/data/2-networking/dns`) |
| LB → gateway certificate (`platform-edge-tls` in Secret Manager) | Terraform (self-signed ECDSA, 3 years, renewed 30 days before expiry) |
| GKE Gateway, HTTPRoutes, HealthCheckPolicy (15021 `/healthz/ready`), GCPBackendPolicy (Cloud Armor, logging) | `gitops/components/ingress/edge` |
| Istio ingress gateway (`istio-ingressgateway`, 2–5 replicas) | `gitops/components/ingress/gateway-values.yaml` |
| Firewall: Google front ends (`35.191.0.0/16`, `130.211.0.0/22`) → 80/443, UIs on 8080/8443, health checks on 15021 | `foundation/data/2-networking` or `infra/envs/prod/1-project` |

Each cluster has its own edge, at its own domain: `<key>.<edge.domain>`, for example
`prod.infra.example.com`. `<domain>` below is that cluster's.

## Alerts

- **Uptime check failing** (Cloud Monitoring): the public hostname does not answer. A 4xx counts as up,
  because the gateway answers 404 for unrouted paths.
- **`IngressGatewayDown`**: no gateway replica is available, so the load balancer returns 502/503.
- **`IngressGatewayHighErrorRate`**: more than 5% of requests through the gateway return 5xx. Check which
  route and backend, in the Istio dashboards (Mesh, Service) and the gateway logs.

## Diagnosing a dead edge

Work from the outside in:

1. **DNS**: `dig +short <domain>` returns the static IP (`gcloud compute addresses describe <cluster>-edge --global`).
2. **Certificate**: `gcloud certificate-manager certificates describe <cluster>-edge`. The state must be
   `ACTIVE`. A new certificate takes up to an hour after the DNS authorization record exists.
3. **Gateway**: `kubectl describe gateway edge -n istio-ingress`. `Programmed=True` means the load balancer
   exists. Events name any rejected HTTPRoute or policy.
4. **Backend health**: find the backend service with
   `gcloud compute backend-services list --filter="name~istio-ingress"`, then run
   `gcloud compute backend-services get-health <name> --global`.
   - `UNHEALTHY` means the health check on 15021 fails.
   - Check that the firewall rule for the Google front-end ranges exists in the network's host project.
   - Check that the gateway pods are Ready: `kubectl get pods -n istio-ingress`.
   - `HEALTHY`, yet the browser shows `upstream connect error ... reset reason: connection timeout`: the load
     balancer cannot reach the serving port, while the health check on 15021 still passes. The VPC firewall
     rule must allow every port in `ingressGatewayPorts` (`gitops/components/istio/network-policies`); GKE
     adds no rule of its own for the Gateway's backends.
5. **Inside the mesh**: `kubectl logs -n istio-ingress deploy/istio-ingressgateway`. Run
   `kubectl get httproute -A` and check that each route is `Accepted` by the `ingress` Gateway. Only
   namespaces labelled `platform.gke.io/managed=true` may attach routes.

## Cloud Armor

- `edge.cloud_armor` in `config.toml`:
  - `preview` logs what the WAF rules would block;
  - `enforce` blocks.
- Start in preview, then read the load balancer logs (`jsonPayload.enforcedSecurityPolicy` and
  `previewSecurityPolicy`) for false positives before switching to enforce.
- Rule sensitivity is `cloud_armor.sensitivity` in the edge module (1 = fewest false positives).

## Backend TLS

The load balancer connects to the gateway over HTTPS on 443, using the self-signed certificate Terraform
generates. External Secrets copies it into the `edge-backend-tls` secret in `istio-ingress`. Google front
ends do not validate backend certificates, so self-signed is enough, and nothing in the cluster has to
renew it.

- **Rotation**: run a layer-2 apply within 30 days of expiry. Terraform then replaces the certificate.
  External Secrets picks the new version up at its next refresh, and the gateway reloads the secret.
- **Plain HTTP for this hop**: inject an empty `edge.backendTlsSecret`. The routes then target port 80 and
  the Istio Gateway listens on HTTP.

## Identity-Aware Proxy

`ui.exposure: iap` (see [toggles.md](toggles.md#ui-exposure)) puts the platform UIs behind IAP on their own
backend service: `grafana.<domain>`, `argocd.<domain>`, and `kiali.<domain>` when Kiali is enabled.

- Isolation: the UI routes attach only to the Istio Gateway's `ui` listener (port 8443, or 8080 with plain HTTP
  for this hop), and only the IAP backend service (`platform-ui`) targets that port. Tenant traffic arrives
  on 443 (or 80), where no UI route exists. A request therefore reaches a UI only through IAP, whatever
  hostname it carries and even while the load balancer is still applying a change.

- Access: list principals per UI in `access.argocd_members`, `access.grafana_members` and
  `access.kiali_members` (`config.toml`). Each gets `roles/iap.httpsResourceAccessor` on the project's IAP web
  resources with an IAM condition on its UI's hostname (`request.host == "argocd.<domain>"`), because all
  the UIs share one backend service. A request for another hostname is denied (403 from IAP).
- IAP uses Google-managed OAuth by default. For a custom OAuth client, set `ui.iap.oauthClientId` in
  `values-<env>.yaml` and store the client secret as `platform-iap-oauth-client` in Secret Manager.
