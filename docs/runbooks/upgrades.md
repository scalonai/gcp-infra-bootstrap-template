# Upgrades

Renovate opens grouped pull requests every Monday (`renovate.json`). On each PR, CI:

- renders the platform for every combination in `ci/toggle-matrix.yaml` with the upstream charts;
- runs kubeconform and the image, Pod Security and chart-quirk checks (`tests/test_upstream.py`);
- runs the module tests under Terraform and OpenTofu;
- plans layer 2 when infrastructure changes.

A green PR proves the manifests are valid. It does not prove the upgrade is safe to roll out: the
per-component notes below cover that. The design (§11) asks for a sandbox environment to merge into first.
This repository has only the `prod` cluster so far. To add a sandbox, add a `[clusters.sandbox]` table to
`config.toml` ([bootstrap.md](bootstrap.md#adding-a-cluster)). Every cluster's Argo CD reads `main`; to merge
into the sandbox first, set `gitops.revision` in `infra/envs/prod/clusters/sandbox.tfvars` to a branch that
pull requests merge into before `main`.

## GKE

- REGULAR release channel, weekend maintenance window (`infra/modules/gke-cluster`).
- A minor-version upgrade exclusion holds the control plane and nodes on their minor. Lift it only after the
  pinned Istio release supports the target minor (`istioSupportedKubernetes` in
  `gitops/platform/values.yaml`). The `KubernetesVersionUnsupportedByIstio` alert fires if nodes drift
  outside that range anyway.

## Istio

The six charts (`base`, `istiod`, `cni`, `ztunnel`, `gateway`, and the mesh config that depends on them)
come in one Renovate group and must move together.

1. Read the release notes and the [ambient upgrade guide](https://istio.io/latest/docs/ambient/upgrade/).
   Check the supported Kubernetes versions and update `istioSupportedKubernetes`.
2. Bump the Istio dashboards with the release (`grafanaDashboards.istio` revisions in
   `gitops/platform/values.yaml`). Renovate cannot track grafana.com revisions.
3. Merge. Waves apply `base` (−1), then `istiod`, `istio-cni` and `ztunnel` (0), then the gateways and mesh
   config (2).
   - ztunnel rolls with `maxSurge: 1` and `maxUnavailable: 0`: on each node the new pod starts before the
     old one drains, so new connections move over while existing ones finish.
   - For a zero-downtime control-plane change, use the guide's revision-tag canary. Install a second
     istiod with a revision and move the `default` tag. This repository installs a single revision today.
4. Watch `IstiodUnavailable`, `ZtunnelNotReady` and `IstioCniNotReady`, and the Istio Control Plane and Ztunnel
   dashboards.

If istiod is down, existing workloads keep their certificates until expiry (24 h) and their last config, but
new pods get neither. Roll back by reverting the PR.

## Argo CD

- Argo CD manages itself (`argocd` Application, wave −1) with server-side apply. One version pin serves both
  the self-managed release and the layer-3 bootstrap (`charts.argocd` in `gitops/platform/values.yaml`).
- Read the upgrade notes for every minor (`https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/overview/`).
  Watch for changes to resource tracking, health checks (the platform adds one for `Application`) and
  ApplicationSet templating.
- If an upgrade breaks the controller, Argo CD cannot repair itself. Revert the bump in Git, then reinstall
  the previous chart version by hand. Run `helm upgrade argocd argo-cd --repo https://argoproj.github.io/argo-helm`
  in namespace `argocd`, with `--version <previous>` and the same values: `gitops/components/argocd/values.yaml`
  plus the registry image overrides in `infra/envs/prod/3-bootstrap/main.tf`. Argo CD then adopts the
  release again. Re-running layer 3 does not help: Terraform ignores the release after the first apply.

## VictoriaMetrics

The operator and stack charts are 0.x, so treat every bump as potentially breaking.

- Read both changelogs for CRD changes. The operator chart upgrades CRDs; `crds.cleanup` is off, so CRDs
  are never deleted.
- The operator rewrites every managed image through `VM_CONTAINERREGISTRY`. A new component image means
  a new Artifact Registry remote path, which `tests/test_upstream.py` checks.
- Check that `vmsingle` keeps its PVC (storage class `premium-rwo`). Metrics history lives there and in
  Backup for GKE.

## OpenTelemetry

- Collector (Google-built distribution, `images.otelcolGoogle`): read the release notes for deprecated
  components. Never configure a component marked deprecated. The pipeline is built in
  `gitops/platform/templates/observability.yaml`. For example, the exporter is `otlp_http`, its current name.
- `opentelemetry-collector` chart and OBI chart: OBI merges its `config.data` over the chart's defaults,
  so check that `tracer_provider` and the metric exporters still render as expected
  (`tests/test_components.py`).

## Kyverno, External Secrets and the rest

- Kyverno: the policies use `policies.kyverno.io/v1` CEL types (ADR 0002). Check that the served versions
  have not changed, and run the policies in `audit` mode for a release before `enforce`.
- External Secrets: check the `external-secrets.io` API versions used by the platform charts
  (`ClusterSecretStore`, `ExternalSecret` v1).
- cert-manager: go up one minor version at a time, and read the upgrade notes of each. The chart upgrades the CRDs.
- Other charts: read the changelog. A green CI render is the main gate.

## Terraform providers and modules

- The Google providers come in one group. Fabric and the CFT GKE module both constrain them (design R15),
  so layer 1 and layer 2 can move independently.
- CFT `beta-private-cluster` major bumps: read the upgrade guide for every major version. Review the
  layer-2 plan for any cluster or node-pool replacement before merging.

## FAST / Fabric

FAST manages organization-level resources: upgrades are deliberate and reviewed with the org admin.

1. Approve the Fabric update in Renovate's dependency dashboard. It is gated, so it only opens when approved.
2. On the PR branch, run `make fabric-update` to move the submodule to the new tag's commit, then commit.
3. Read FAST's `UPGRADING.md` and the stage READMEs for dataset or variable changes. Update
   `foundation/data` until `tests/test_foundation.py` passes; it validates the data against the new schemas.
4. Have the org admin run `terraform plan` in every stage (0-org-setup, 2-networking, 2-project-factory)
   and review the plans before applying.
