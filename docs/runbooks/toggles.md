# Changing toggles

Change the main switches in `config.toml` and run `foundation/scripts/configure.py`. It writes them into two
files, which also hold the fine-tuning (design §7). A line below a `# config: <setting>` comment is managed:
change that setting in `config.toml`, not the line.

| File | Applied by | When |
| :- | :- | :- |
| `gitops/platform/values-<key>.yaml`, one per cluster | Argo CD | Minutes after merge |
| `infra/envs/prod/clusters/<key>.tfvars`, one per cluster | CI `terraform apply` (layer 2) | When `terraform-deploy` is run, or on merge with `github.apply_on_merge` |

The rules (§7.4):

1. GCP prerequisites of optional features (APIs, IAM bindings, secrets) always exist, so in-cluster toggles
   never need a Terraform run.
2. Turning a component off prunes its Kubernetes resources but never its data (see below).
3. CI renders every combination in `ci/toggle-matrix.yaml`. An invalid value or combination fails the render
   with a message that names the problem. Add a combination there when you add a toggle.

Preview a change locally before opening the PR:

```bash
python ci/render.py --only prod          # renders .render/prod/platform.yaml and apps/*.yaml
make test-py
```

## Turning components off

Disabling a component deletes its Application. The Application carries Argo CD's resources finalizer, so
Argo CD then deletes everything the component deployed.

- **Namespaces are never deleted.** They carry `Prune=false,Delete=false`. A namespace that leaves the lists
  stays, unlabelled by Argo CD. Delete it by hand once it is empty.
- **Data survives.** VictoriaMetrics keeps its PVC when the `VMSingle` object is deleted. Re-enabling
  metrics reuses it, with history intact. The disk also uses the `premium-rwo-retain` StorageClass
  (`reclaimPolicy: Retain`), so deleting the PVC leaves a `Released` PersistentVolume.
  - To reuse that volume, remove its `spec.claimRef` and create a PVC with `spec.volumeName`.
  - To free it, delete the PV, then the disk: `gcloud compute disks delete`.
- **cert-manager's certificates survive.** Its CRDs are marked to be kept, so turning `components.certManager` off
  leaves every Certificate, Issuer and issued Secret. Nothing renews them until it is on again.
- **CRDs go with their component**, and so does every custom resource of those kinds, in any namespace.
  For example, disabling Kyverno removes all policies, and disabling the mesh removes every Istio resource,
  including teams' waypoints. Re-enabling recreates what Git declares.

## Tracing

`observability.tracing` controls Cloud Trace ingestion, which is billed per span:

| `mode` | Effect |
| :- | :- |
| `off` | Every source samples at 0%. The collector keeps running with a `nop` exporter, so SDKs that ignore the sampler still get no errors. Ingestion drops to zero within minutes (validation S6). |
| `sampled` | Head sampling at `samplePercent` for SDKs (`OTEL_TRACES_SAMPLER_ARG`), Istio waypoints (Telemetry API) and OBI. |
| `full` | 100% everywhere. Use for short investigations. |

- `collectorSamplePercent` cuts again in the collector (`probabilistic_sampler`) after head sampling. The two
  percentages multiply.
- `sources.sdk: false` stops Kyverno from injecting `OTEL_*` variables into new pods. Existing pods keep theirs
  until restarted.
- `sources.obi` turns OBI's spans on. Its RED metrics stay on regardless.

**Sampling changes reach SDKs only when pods restart**, because the variables are set at pod creation. Roll
the deployments (`kubectl rollout restart`). Istio and OBI pick changes up without manual steps.

If `OtelCollectorQueueNearlyFull` or `OtelCollectorExportFailing` fires, check the export path. Look for
Cloud Trace / Telemetry API errors in the collector logs (`kubectl logs -n otel deploy/otel-collector`) and
check that the `otel-collector` service account still has `roles/telemetry.tracesWriter`. Lower
`samplePercent`, or set `collectorSamplePercent` while you investigate.

## Alert receivers

Alertmanager reads its configuration from the `platform-alertmanager` secret in Secret Manager, through
External Secrets. Terraform creates the secret with placeholder values, so the platform syncs without manual
steps. Until you set real values, alerts go nowhere.

1. Choose the receiver, `monitoring.alert_receiver` in `config.toml`:

   ```toml
   [monitoring]
   alert_receiver = "slack" # none, slack, pagerduty or webhook
   slack_channel = "#platform-alerts"
   ```

2. Add a secret version with the keys the receiver uses:

   | Key | Used by |
   | :- | :- |
   | `receiver_url` | `slack` (incoming webhook URL), `webhook` |
   | `routing_key` | `pagerduty` (Events API v2 integration key) |
   | `heartbeat_url` | the Watchdog heartbeat (`alerting.heartbeat.enabled`), e.g. a dead man's switch service |

   ```bash
   cat > /tmp/alertmanager.json <<'JSON'
   {"receiver_url": "https://hooks.slack.com/services/...", "routing_key": "", "heartbeat_url": "https://..."}
   JSON
   gcloud secrets versions add platform-alertmanager --project=<project> --data-file=/tmp/alertmanager.json
   rm /tmp/alertmanager.json
   ```

   Terraform ignores versions added after the first, so the next apply does not reset them.

3. External Secrets refreshes the Kubernetes secret within its refresh interval, and Alertmanager reloads.
   Check with `kubectl get externalsecret -n monitoring alertmanager-config`. `ExternalSecretNotReady` fires
   if the secret cannot be read.

The Watchdog alert always fires. With a heartbeat URL, its absence at the far end means the alerting
pipeline itself is down. Pair it with the edge uptime check (`docs/runbooks/edge.md`).

## Mesh membership

Which namespaces are in the mesh is fixed in the chart ([ADR 0008](../adr/0008-platform-outside-the-mesh.md)).
Onboarding a tenant namespace with `mesh.meshPermissive` is covered in [mtls-rollout.md](mtls-rollout.md).

## Policy mode

`policy.kyverno.mode: audit` reports violations of the general policies without blocking. Policy reports are
visible with `kubectl get policyreports -A`. Switch to `enforce` once reports are clean. The mesh guardrails
always deny, whatever the mode.

While Kyverno is down, the mesh guardrails fail closed: namespaces in the mesh admit no new pods until it is
back. The general policies follow the mode: they fail open in `audit` mode and closed in `enforce` mode, when
platform namespaces admit no new pods either. Argo CD can always repair Kyverno, because nothing it does needs
Kyverno: Kyverno's webhooks skip the `argocd` and `kyverno` namespaces, and the guardrails skip Argo CD's own
requests, since it is the one identity they let through.

## UI exposure

`ui.exposure: iap` publishes the platform UIs behind Identity-Aware Proxy: Grafana, the Argo CD UI and Kiali
(when enabled), at `grafana.<key>.<edge.domain>`, `argocd.<key>.<edge.domain>` and `kiali.<key>.<edge.domain>`
for the cluster of `[clusters.<key>]`. In `config.toml`, set
`access.ui = "iap"` and list who may open each UI, by user or, better, by group:

```toml
[access]
ui = "iap"
argocd_members = ["group:argocd-users@example.com"]
grafana_members = ["group:grafana-users@example.com"]
kiali_members = ["group:mesh-viewers@example.com"]
```

Then run `foundation/scripts/bootstrap.sh`, which commits, pushes and deploys the change: layer 2 grants each
list access to its own hostname only, and Argo CD publishes the routes by itself. The groups are Google groups
of the organization (admin.google.com, Directory > Groups); a member added to a group gets in without a
deploy. See [edge.md](edge.md#identity-aware-proxy).

After Google sign-in, each UI has its own login, until it signs people in with Google
([ui-sign-in.md](ui-sign-in.md)):

- Argo CD: `admin`, with the password `foundation/scripts/argocd-password.sh` prints. The admin account is the
  break-glass login until SSO is set up;
- Grafana: the `admin-user` and `admin-password` in the `platform-grafana-admin` Secret Manager secret of the
  cluster project (`projects.cluster_id`, for example `example-prod-gke-0`);
- Kiali: none. It is read-only, and IAP is its only access control.
