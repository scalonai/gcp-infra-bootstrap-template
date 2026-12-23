# GKE platform bootstrap

This repository bootstraps a hardened GCP project running a production GKE cluster, with:

- an Istio ambient service mesh, STRICT mTLS by default;
- GitOps delivery with Argo CD;
- policy enforcement with Kyverno and Pod Security Admission;
- metrics (VictoriaMetrics), traces (OpenTelemetry to Cloud Trace) and eBPF RED metrics;
- an edge of GKE Gateway, Cloud Armor and the Istio ingress gateway.

It implements [docs/DESIGN.md](docs/DESIGN.md) (r2, 2026-12-20). Its foundation is Google's [Cloud Foundation
Fabric](https://github.com/GoogleCloudPlatform/cloud-foundation-fabric): see [Credits and license](#credits-and-license).

| Layer | What | Tool | Run by |
| :- | :- | :- | :- |
| 1. Foundation | Org policies, folders, IAM, Shared VPC, cluster project, CI identity | Cloud Foundation Fabric FAST v61.0.0 ([`foundation/`](foundation/README.md)) | An org admin, once |
| 2. Cluster | GKE (CFT `beta-private-cluster` v47.2.0), Artifact Registry caches, edge, workload identity, backups, platform secrets | Terraform ([`infra/envs/prod/2-cluster`](infra/envs/prod/2-cluster)) | CI, run by hand |
| 3. Bootstrap | Argo CD, the GitOps Bridge cluster secret, the root ApplicationSet | Terraform ([`infra/envs/prod/3-bootstrap`](infra/envs/prod/3-bootstrap)) | CI, run by hand (effectively once) |
| 4. Platform | Every in-cluster component, gated by toggles | Argo CD app-of-apps ([`gitops/platform`](gitops/platform)) | Argo CD, continuously |

Every decision an administrator makes lives in one file, [`config.toml`](config.toml): organization, billing,
project names, region, zones, network, domain, sizes and toggles. `foundation/scripts/configure.py` checks it and
writes the values into the files that use them. There, the line below a `# config: <setting>` comment is
managed: change it in `config.toml`. The scripts, `make plan-*` and CI refuse a `config.toml` that was not
propagated. Each `[clusters.<key>]` table of `config.toml` is a cluster: the organization can hold several,
each in its own project, subnet and Terraform state, served at `<key>.<edge.domain>`. `configure.py` writes a
cluster's files from `templates/cluster/`. Fine-tuning that needs no decision stays in each cluster's
`gitops/platform/values-<key>.yaml` and `infra/envs/prod/clusters/<key>.tfvars`, which keep it when
`configure.py` writes them again.

## Repository layout

```
config.toml            Every administrator input; foundation/scripts/configure.py propagates it
foundation/            Layer 1: Google's Fabric (fabric/, a submodule), our FAST datasets (data/), stage tfvars
infra/modules/         gke-cluster, registry, edge, workload-identity, backup, argocd-bootstrap (+ tests)
infra/envs/prod/       1-project (standalone mode only), 2-cluster, 3-bootstrap, clusters/<key>.tfvars, backend.hcl
templates/cluster/     What configure.py writes for each cluster: project, subnet, tfvars, chart values
gitops/platform/       Layer 4 chart: one Argo CD Application per component, values-<key>.yaml per cluster
gitops/components/     Values for the pinned upstream charts, plus local charts (namespaces, mesh config,
                       network policies, edge, Kyverno policies, platform secrets, scrapes, dashboards, alerts)
gitops/apps/           Team workloads, one folder per apps-* namespace (see its README)
ci/                    render.py (Argo CD-equivalent rendering of the toggle matrix), validate.sh (kubeconform)
tests/                 pytest: platform chart, components, upstream renders, foundation data
docs/                  DESIGN.md, adr/, runbooks/
```

## Quickstart

This repository is a template. Make a private repository of your own from it (**Use this template** on GitHub, not
a fork: forks of a public repository are public), and replace the example values in its `config.toml`.

[docs/runbooks/bootstrap.md](docs/runbooks/bootstrap.md) is the full guide: what must exist first (an
organization, its admin group, billing, your copy of this repository), what to set in `config.toml`, what
runs, and what you have afterwards. Once those exist, one script builds everything:

```bash
gcloud auth login <you>@<domain>
gcloud auth application-default login
gh auth login
foundation/scripts/bootstrap.sh
```

It writes `config.toml`'s values into the repository, then commits and pushes them to `main`, which CI and
Argo CD read. It then runs the foundation (with each cluster's project and the DNS zone), connects GitHub,
runs the deploy workflow for layers 2 and 3 of every cluster, and waits until Argo CD has each platform
Synced and Healthy behind its edge. It stops for you to confirm the commit, the push and each foundation
plan. The first time, it also stops for the NS records to add at your registrar. Run it again after any
failure or change, or after adding a cluster: every step finds out what is already done.

`foundation/scripts/teardown.sh <key>` deletes a cluster and what was built with it, and keeps the
foundation, the DNS zone, the other clusters and the GitHub settings, for `bootstrap.sh` to build it again.
`teardown.sh --all` deletes every project the platform made, until the organization has none; the next
`bootstrap.sh`, with a new `projects.prefix`, builds it all again.

### Tools

- Terraform or OpenTofu ≥ 1.12.2;
- `gcloud`, `gh`, `git`, `curl`, `dig` and Python 3.11+;
- for local checks: Helm 4, kubeconform, tflint and `pip install -r requirements-dev.txt`.

Run `make help` for the targets. CI calls the same ones.

### Standalone mode

With an organization and folders that already exist, and only a project needed, skip the foundation: fill
`infra/envs/prod/1-project/<key>.tfvars` from `<key>.tfvars.example`, set an existing versioned bucket in
`infra/envs/prod/backend.hcl` (remove its `# config:` comment), then run `make plan-1-project apply-1-project`
(with `CLUSTER=<key>` when `config.toml` has several clusters). It creates the project, VPC, subnet, NAT and
firewall rules, with Fabric modules at the same tag. The DNS zone of `edge.domain` is then yours to create,
named `platform-edge`, in the project `projects.network` names. Then run `bootstrap.sh --from dns`.

### Layers 2 and 3 by hand

CI applies both when `.github/workflows/terraform-deploy.yml` runs on `main`, through workload identity
federation, in the `production` environment. To apply on every merge instead, once required reviewers or
branch protection gate it, set `github.apply_on_merge` in `config.toml` and run `bootstrap.sh` again. By hand,
with application-default credentials that can administer the project, one cluster at a time (`CLUSTER` is
optional while `config.toml` has one; `make clusters` lists them):

```bash
make plan-2-cluster CLUSTER=prod      # review
make apply-2-cluster CLUSTER=prod
make plan-3-bootstrap CLUSTER=prod
make apply-3-bootstrap CLUSTER=prod   # installs Argo CD; Argo CD takes over from here
```

Layer 3 reads the id of the repository credentials secret (`projects/<p>/secrets/<name>`) from layer 2's
state, which has it from `github.repository_credentials_secret` in the cluster's tfvars. The secret is a JSON
object of Argo CD repository fields, so a GitHub App (`githubAppID`, `githubAppInstallationID`,
`githubAppPrivateKey`) works too, with an `https://` URL.

### The platform

Argo CD syncs `gitops/platform` with the values from the cluster secret. Waves order the components:

- −10: projects;
- −2: namespaces;
- −1: Argo CD, Istio base and operators;
- 0: Istio, Kyverno and the rest;
- 1–3: configuration that needs their CRDs.

The cluster API is reached through its DNS endpoint with IAM only, with no authorized networks (design D2,
S0):

```bash
gcloud container clusters get-credentials gke-prod --project <project> --location <zone or region> --dns-endpoint
kubectl get applications -n argocd     # all Synced / Healthy once the waves have run
```

The UIs are internal unless `access.ui = "iap"` in `config.toml`; then a cluster's Argo CD is at
`https://argocd.<key>.<edge.domain>` ([toggles.md](docs/runbooks/toggles.md#ui-exposure)), open to the members
of `access.argocd_members`. `foundation/scripts/argocd-password.sh --cluster <key>` prints its `admin` password
([ui-sign-in.md](docs/runbooks/ui-sign-in.md)).

## Operations

| Runbook | For |
| :- | :- |
| [bootstrap.md](docs/runbooks/bootstrap.md) | Prerequisites, `bootstrap.sh`, what it builds, adding and removing clusters, the billing export, `teardown.sh` and rebuilds, down to an empty organization |
| [toggles.md](docs/runbooks/toggles.md) | Changing toggles: tracing, alert receivers, components on/off, UI exposure |
| [mtls-rollout.md](docs/runbooks/mtls-rollout.md) | Moving namespaces between the mesh lists, ztunnel/istio-cni alerts |
| [ui-sign-in.md](docs/runbooks/ui-sign-in.md) | Who may open each UI (groups), and moving the UIs to Google sign-in |
| [edge.md](docs/runbooks/edge.md) | Edge path, Cloud Armor, backend TLS, IAP, diagnosing 5xx |
| [upgrades.md](docs/runbooks/upgrades.md) | Renovate PRs, and per-component upgrade notes (GKE, Istio, Argo CD, VictoriaMetrics, FAST) |
| [dr-restore.md](docs/runbooks/dr-restore.md) | Recreating the cluster and restoring Backup for GKE data |

## Development and CI

`.github/workflows/ci.yml` runs on every pull request, and needs no cloud credentials:

- **terraform** (Terraform and OpenTofu): `make fmt-check validate test-tf`. These are module tests with
  mocked providers.
- **tflint**: `make lint`, with the Google ruleset.
- **gitops**: `make test-py`, then `make kubeconform test-upstream`.
  - `ci/render.py` renders the platform chart for every combination in `ci/toggle-matrix.yaml`, the way
    Argo CD does, upstream charts included. Invalid combinations must fail with their expected message.
  - kubeconform validates every manifest. Its schemas are generated from the CRDs of the pinned charts.
  - pytest checks the invariants: sync contract and waves, registry rewriting, mesh guardrails, network
    policies, tracing toggles, edge variants, image allowlist and Pod Security levels, FAST data against
    its schemas, cross-layer values.
- **foundation**: `make fabric-check validate-foundation test-foundation`. The last applies every
  FAST stage with this repository's data and mocked providers, from an empty organization.

`terraform-deploy.yml` plans layer 2 of every cluster on pull requests, and applies layers 2 and 3 on `main`
when it is run by hand (or on merge, with `GCP_APPLY_ON_MERGE`), one job per cluster; its `cluster` input
limits a run to one. It is skipped until the repository variables `GCP_WORKLOAD_IDENTITY_PROVIDER`,
`GCP_PLAN_SERVICE_ACCOUNT` and `GCP_APPLY_SERVICE_ACCOUNT` exist. `terraform-destroy.yml`, which
`teardown.sh <key>` runs, only runs by hand on `main`, takes the cluster's name as confirmation, and shares
the deploy's concurrency group of that cluster, so the two never overlap on one cluster.

Renovate (`renovate.json`) opens grouped PRs weekly for charts, images, modules, providers, CI tools and
actions. Fabric updates open only on approval.

## Deviations from the design

| Area | Design | Implementation | Why |
| :- | :- | :- | :- |
| FAST's code | `foundation/fast` subtree | `foundation/fabric`, a submodule of the whole repository at the tag | FAST sources modules by relative path ([ADR 0001](docs/adr/0001-fabric-as-a-submodule.md)) |
| CI applies | on merge, behind an approval | when the workflow is run; on merge with `GCP_APPLY_ON_MERGE` | GitHub offers no approval or branch protection for private repositories on the Free plan |
| CI identity | `extras/0-cicd-github` | 0-org-setup WIF pool + `cicd.yaml` | In FAST v61, WIF lives in 0-org-setup ([ADR 0003](docs/adr/0003-ci-identity-from-fast-org-setup.md)) |
| Org-setup data | Classic, trimmed | Also lets the project factory grant `roles/compute.securityAdmin` on host projects | Fabric grants it to the GKE service agent for LB firewall rules; the Classic condition would reject it |
| Kyverno policies | Kyverno 1.20 | CEL `ValidatingPolicy`/`MutatingPolicy` | `ClusterPolicy` is deprecated in 1.20 ([ADR 0002](docs/adr/0002-kyverno-cel-policy-types.md)) |
| Istio charts | — | `https://blob.istio.io/istio-release/charts` | The former GCS chart URL is retired |
| istio-cni on GKE | `platform=gke` | Also sets `cni.cniBinDir: /home/kubernetes/bin` explicitly | The chart's legacy-values mapping resets a top-level `cniBinDir` |
| Edge TLS (LB → gateway) | HTTPS | Terraform-generated certificate → Secret Manager → External Secrets | The edge needs no cert-manager ([ADR 0004](docs/adr/0004-edge-backend-tls-from-terraform.md)) |
| cert-manager (D17) | Excluded | Installed, with `components.certManager` to turn it off; Argo CD builds Kustomize with `--enable-helm` | Applications deployed from other repositories need both ([ADR 0010](docs/adr/0010-cert-manager-for-applications.md)) |
| VictoriaMetrics | One chart | Operator in `vm-operator`, stack in `monitoring`, a second vmagent for tenant workloads in `monitoring-mesh` | Tenant pods accept only mTLS; everything else stays outside the mesh ([ADR 0008](docs/adr/0008-platform-outside-the-mesh.md)) |
| Retain for PVCs (§7.4) | PVCs use Retain | `premium-rwo-retain` StorageClass; VMSingle keeps its PVC on delete | Disks outlive PVCs; re-enabling metrics reuses the PVC |
| `default` namespace | — | Enrolled in the mesh as an application namespace (`tier: apps`) | Nothing should run unmeshed by accident |
| Mesh membership | Every namespace in the mesh unless listed in `mesh.outOfMesh` | Platform namespaces outside, tenant namespaces always in (STRICT) | Argo CD and operator tooling must not depend on the mesh they install ([ADR 0008](docs/adr/0008-platform-outside-the-mesh.md)) |
| Policy scope | — | Guardrails exempt the Argo CD controller; hygiene policies target `tier: apps`; ClusterSecretStore serves `tier: platform` | [ADR 0005](docs/adr/0005-policy-scope.md) |
| Network policies | Default-deny | Ingress only | [ADR 0006](docs/adr/0006-ingress-only-network-policies.md) |
| OBI | RED metrics for every service | Also for services that export OTLP themselves (no `exports_otlp` exclusion) | One consistent RED source across services |
| Alertmanager secret | Secret Manager | Created with placeholders by Terraform | The platform syncs without manual steps (S5); real values go in a new version |
| Argo CD chart pin | Argo CD 3.6 | Chart 10.20.12 (Argo CD 3.6.6), read by layer 3 from `charts.argocd` | One pin for bootstrap and self-management |
| Project APIs (§6.1) | List | Plus `iap.googleapis.com` | `ui.exposure: iap` must not need a Terraform run (§7.4 rule 1) |
| Firewall rules | — | Control-plane webhooks and Google LB ranges in the network layer (FAST data or 1-project) | Private clusters only open 443/10250 from the control plane |
| Clusters (§4, §7.1) | One cluster per `infra/envs/<env>` folder | `[clusters.<key>]` tables in `config.toml`, sharing the foundation; each with its project, subnet, state prefix, tfvars and `values-<key>.yaml`, at `<key>.<edge.domain>` | Several clusters in one organization, from one source of truth ([ADR 0009](docs/adr/0009-clusters-in-one-organization.md)) |
| DNS zone | In the cluster project, layer 2 | One zone of `edge.domain` in the network project, FAST 2-networking | Shared by every cluster: no registrar step when a cluster comes or goes |
| Sandbox env (§11) | Merge to sandbox first | Only the `prod` cluster exists | A sandbox is a cluster table with its own `gitops.revision` (docs/runbooks/upgrades.md) |
| Terraform | Terraform | CI tests with Terraform and OpenTofu; no committed lock files | [ADR 0007](docs/adr/0007-terraform-and-opentofu.md) |

## Validation status

What passes locally and in CI:

- the toggle-matrix renders;
- kubeconform (Kubernetes 1.34 schemas plus generated CRD schemas);
- the pytest suite, including `bootstrap.sh`, `teardown.sh` and the other scripts against fakes of the
  services they call;
- module tests (OpenTofu 1.13 locally; Terraform 1.17 in CI);
- `validate` of every root module and FAST stage;
- the check that Fabric is Google's release, unmodified.

On GCP, in a new organization, with one single-zone cluster:

- `teardown.sh --all`, down to no projects, then `bootstrap.sh` from start to finish in one run;
- the foundation, from an empty organization;
- layers 2 and 3, through the deploy workflow;
- every Argo CD application, Synced and Healthy;
- cluster access through the DNS endpoint (S0);
- the edge (S2): load balancer, managed certificate, Cloud Armor in preview, and IAP in front of the UIs.

Running, but not yet exercised by tenant workloads: ambient on Dataplane V2 (S1), enrollment and
guardrails (S3, Kyverno in audit, its policies not yet tested with `kyverno test`), and OBI (S4).

Not run yet:

- S5: GitOps idempotency;
- S6: tracing toggles;
- S7: DR;
- `teardown.sh <key>`, for one cluster;
- a second cluster, and a multi-zone one;
- the foundation with Fabric as a submodule. The builds above had the same files of the same release, copied into
  the repository.

## Credits and license

Created by Laurent Benchimol ([@benchi](https://github.com/benchi)), working with Claude, Anthropic's AI model.

The foundation (organization, network and projects) is the work of Google and the contributors of [Cloud Foundation
Fabric](https://github.com/GoogleCloudPlatform/cloud-foundation-fabric), which this repository uses unmodified as a
submodule. Most files of `foundation/data` are adapted from its example datasets: each names its original, and keeps
Google's copyright. The platform also installs other open source projects, each under its own license.

This project is not affiliated with Google, nor endorsed by it.

It is under the [Apache License 2.0](LICENSE), as Fabric is.
