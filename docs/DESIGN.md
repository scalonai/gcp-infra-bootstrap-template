> Imported from the design document (revision r2, 2026-12-20). The implementation follows it; where it deviates, the change is listed in the [README](../README.md#deviations-from-the-design) and, for larger ones, recorded in [docs/adr](adr/). Decisions D1–D17 below remain the decision record.

# GKE Platform Bootstrap — Design Document
|  |  |
| :- | :- |
|  |  |
| **Status** | Draft for review |
| **Date** | 2026-12-20 |
| **Scope** | A Git repository that bootstraps a hardened GCP project running a production-ready GKE cluster with a service mesh, GitOps delivery, policy enforcement and observability |
| **Launch scale** | Minimal: one regional cluster, 3 nodes, a handful of services |
| **Version baseline** | Latest stable upstream tags as of 2026-12-20 (see [§8](#8-version-baseline-and-maturity-review)) |
| **Revisions** | r1: initial draft · r2: mesh enrollment as default-STRICT with two namespace exception lists (§3.3, §6.5, §6.7, §7.2, §9, §12) |

-----
## 1\. Summary
The repository is organized as four layers, applied in order. Each layer has its own state and its own owner.
|  |  |  |  |
| :- | :- | :- | :- |
| **Layer** | **Tool** | **Runs** | **Produces** |
| **1. Foundation** | Cloud Foundation Fabric **FAST** | Once, by an org admin | Org policies, folders, IAM, Shared VPC, service project, CI identity |
| **2. Cluster** | Terraform + CFT terraform-google-kubernetes-engine | CI, on change | Hardened GKE Standard cluster, Artifact Registry caches, edge resources, workload identities, backup plan |
| **3. Bootstrap** | Terraform (Helm + Kubernetes providers) | CI, once per cluster | Argo CD, a cluster secret carrying GCP metadata, one root ApplicationSet |
| **4. Platform** | **Argo CD** | Continuously | Istio ambient, Kyverno, External Secrets, observability stack, edge routing, apps |

**Ownership rule:** Terraform owns GCP resources. Argo CD owns Kubernetes resources. Nothing is owned by both. The only hand-off is the one-time Argo CD install in layer 3, after which Argo CD manages itself.
**Toggle rule:** every non-critical feature is switched in **one file per environment** (gitops/platform/values-\<env\>.yaml). GCP-side prerequisites for optional features (IAM roles, enabled APIs) are always created because they cost nothing when idle, so turning a feature on or off is a one-line Git commit with no Terraform run.
### 1.1 Goals
  - Reproducible from an empty GCP organization, or from an existing org via a "standalone" project mode.
  - Hardened by default: private nodes, IAM-gated control-plane access, Workload Identity, Binary Authorization, Pod Security, policy-as-code.
  - STRICT mTLS for all application traffic, with no sidecars.
  - Request rate, errors and latency (RED) for every HTTP/gRPC service without code changes.
  - Traces that can be switched off, sampled or captured fully with one setting.
  - Cost proportional to minimal scale, with a clear path to grow.
### 1.2 Non-goals
  - Multi-cluster or multi-region (Istio ambient multi-network is GA, so this is a later extension, not a redesign).
  - GKE Autopilot (see decision D3).
  - Application CI pipelines. This repo delivers the platform and provides the hook (an ApplicationSet) for apps.
  - Log analytics beyond Cloud Logging, SIEM, or a developer portal.
-----
## 2\. Decision record
|  |  |  |  |  |
| :- | :- | :- | :- | :- |
| **\#** | **Area** | **Decision** | **Rationale** | **Rejected alternatives** |
| D1 | Foundation | **FAST v61.0.0**, vendored at the tag | Google PSO's landing zone: org policies, IAM, Shared VPC, project factory, CI/CD workload identity federation | Hand-rolled Terraform. FAST's "Minimal" factory dataset is still marked TBD, so start from "Classic" and trim. |
| D2 | Cluster module | **CFT v47.2.0 beta-private-cluster**, with the hardened settings safer-cluster applies reproduced explicitly | safer-cluster hard-codes deploy\_using\_private\_endpoint = true and exposes no DNS-endpoint input, so CI would need a network path into the VPC. beta-private-cluster exposes dns\_allow\_external\_traffic, which allows IAM-gated access over the DNS-based endpoint. | safer-cluster (as above). Fabric gke-cluster-standard (viable, but the CFT module was the chosen standard). |
| D3 | Cluster mode | **GKE Standard, regional, REGULAR channel, Dataplane V2** | Open-source Istio ambient runs privileged node agents (istio-cni, ztunnel). OBI needs a privileged DaemonSet. A regional control plane carries the 99.95% SLA. | Autopilot (privileged workloads need allowlists). Zonal clusters are offered for dev: the free-tier credit covers one, but the SLA is 99.5%. |
| D4 | Service mesh | **Istio 1.32 ambient mode**. Every namespace is in the mesh with STRICT mTLS by default, with two namespace exception lists (out of mesh; in mesh but PERMISSIVE). Waypoints opt-in per namespace. | Sidecar-less, open source, full L7 available where needed | GKE ambient networking (L4 only, no Istio APIs, single cluster). Cloud Service Mesh (cannot coexist with self-installed Istio in the same cluster). Linkerd (stable builds are vendor-only since Feb 2024). |
| D5 | Edge | **GKE Gateway (global external ALB) → Istio ingress gateway**. Certificate Manager for TLS, Cloud Armor via GCPBackendPolicy. | Google LB features (WAF, managed certs) at the edge. The mesh entry point is a mesh-aware proxy, so STRICT mTLS holds inside. | Istio gateway behind an L4 LB (no Cloud Armor, no managed certs). Sending the LB directly to app pods (breaks STRICT mTLS). |
| D6 | GitOps | **Argo CD 3.6**, app-of-apps Helm chart with feature flags. The GitOps Bridge pattern is implemented in-repo. | Mature (3.x). Self-manages after bootstrap. The cluster-secret metadata pattern passes Terraform outputs to GitOps without a controller. | GitOps Bridge Terraform module (v0.1.0). Flux. |
| D7 | Policy | **Kyverno 1.20** + Pod Security Admission | YAML-native policies, mutation support (used for OTEL env injection) | Gatekeeper / Policy Controller |
| D8 | Secrets | **External Secrets Operator 3.0 → Secret Manager** | The platform needs real Kubernetes Secrets (Alertmanager receivers, Grafana admin). ESO is ≥1.0. | GKE Secret Manager add-on (file mounts only). Available as an app-level toggle. |
| D9 | Metrics storage | **VictoriaMetrics single-node** via victoria-metrics-k8s-stack | Flat cost. Prometheus-compatible. Scales vertically far beyond launch needs. | Managed Service for Prometheus (per-sample billing grows with Istio cardinality) |
| D10 | Compute monitoring | **Same chart**: vmagent, node-exporter, kube-state-metrics, kubelet/cAdvisor scrapes, bundled dashboards and rules | One install, standard exporters | kube-prometheus-stack (heavier) |
| D11 | API-level metrics | **ztunnel L4 metrics + OBI 1.0 (eBPF) for HTTP/gRPC RED**, waypoints only where L7 policy is needed | One OBI pod per node is lighter than an Envoy waypoint per namespace | Waypoints everywhere |
| D12 | Traces | **OTel Collector (Google-built distribution) → Cloud Trace** via the Telemetry (OTLP) API, head sampling with an optional collector cut | Nothing stateful to run. At minimal scale, volume likely stays inside the free allotment. OTLP keeps the backend swappable. | Grafana Tempo (later option). VictoriaTraces (pre-GA). Tail sampling (beta and stateful). Managed OpenTelemetry for GKE (preview at its Feb 2026 launch; OTLP metrics it receives are billed as Managed Prometheus samples). |
| D13 | Logs | **Cloud Logging** with exclusion filters | GKE default; 50 GiB/project/month free | Loki, VictoriaLogs |
| D14 | Visualization and alerting | **Grafana** (bundled), vmalert + Alertmanager, **Kiali optional** | Bundled in the metrics chart | — |
| D15 | Backup | **Backup for GKE**, scoped to stateful namespaces (monitoring) | The operator's built-in VictoriaMetrics backup (vmbackupmanager) requires an Enterprise license | VolumeSnapshot CronJob (zero-cost alternative, documented) |
| D16 | Edge DNS | **Terraform-managed Cloud DNS records** for one static IP (apex + wildcard) | No in-cluster controller needed | external-dns (0.x; unnecessary here) |
| D17 | Excluded | **cert-manager, OTel Operator, external-dns** are not installed | Not required by this design, which removes three components (two of them 0.x). Each can be added behind a toggle: cert-manager since was, for applications ([ADR 0010](adr/0010-cert-manager-for-applications.md)). | — |

-----
## 3\. Architecture
### 3.1 Layers and bootstrap flow
``` Unset
flowchart TB
  subgraph L1["Layer 1 · Foundation — FAST v61 (org admin, once)"]
    A0["0-org-setup<br/>org policies · folders · IAM · state buckets"]
    A1["2-networking<br/>Shared VPC · subnet + secondary ranges · Cloud NAT"]
    A2["2-project-factory<br/>service project · APIs · Shared VPC attachment"]
    A3["extras/0-cicd-github<br/>workload identity federation for CI"]
  end
  subgraph L2["Layer 2 · Cluster — Terraform (CI)"]
    B1["GKE Standard, regional<br/>CFT beta-private-cluster"]
    B2["Artifact Registry remote repos<br/>docker.io · ghcr.io · quay.io · registry.k8s.io"]
    B3["Edge: static IP · Cloud DNS · Certificate Manager · Cloud Armor"]
    B4["Workload identities and IAM"]
    B5["Backup for GKE plan (toggle)"]
  end
  subgraph L3["Layer 3 · Bootstrap — Terraform (once per cluster)"]
    C1["helm_release: Argo CD"]
    C2["Cluster secret with GCP metadata"]
    C3["Root ApplicationSet → gitops/platform"]
  end
  subgraph L4["Layer 4 · Platform — Argo CD (continuous)"]
    D1["Istio ambient"]
    D2["Kyverno + policies"]
    D3["External Secrets"]
    D4["Observability"]
    D5["Edge routing"]
    D6["Applications"]
  end
  L1 --> L2 --> L3 --> L4
```
### 3.2 Runtime: requests and telemetry
``` Unset
flowchart LR
  U(("Users")) --> LB["Global external ALB<br/>GKE Gateway · Cloud Armor · Certificate Manager"]
  LB -->|"HTTPS"| IG["Istio ingress gateway<br/>ns istio-ingress"]
  IG -->|"HBONE mTLS"| A["Service A<br/>ambient"]
  A -->|"mTLS via ztunnel"| B["Service B<br/>ambient"]
  B -.->|"optional L7"| W["Waypoint"]
  subgraph OBS["Observability"]
    OBI["OBI DaemonSet"] -->|"RED metrics"| VA["vmagent<br/>platform + tenants"]
    ZT["ztunnel"] -->|"TCP metrics"| VA
    VA --> VM[("VMSingle<br/>regional PD")]
    VM --> G["Grafana"]
    VM --> AL["vmalert → Alertmanager"]
    A -->|"OTLP spans"| OC["OTel Collector ×2"]
    OC -->|"Telemetry API"| CT["Cloud Trace"]
  end
```
### 3.3 Mesh enrollment model and namespace map
**Membership follows ownership** ([ADR 0008](adr/0008-platform-outside-the-mesh.md)). Tenant namespaces, whose workloads cluster tenants manage, are always in the mesh with STRICT mTLS. Platform namespaces, whose components cluster operators manage, are outside the mesh by default, so nothing that installs, upgrades or repairs the mesh depends on it. Membership is fixed per namespace in gitops/platform/values.yaml, not by per-environment lists.
|  |  |  |  |
| :- | :- | :- | :- |
| **State** | **Set by** | **Mechanism** | **Who can reach pods** |
| **In the mesh, STRICT** | Tenant namespaces: apps.namespaces and `namespaces` entries with tier: apps (default). Platform namespaces marked mesh: true. | Namespace label istio.io/dataplane-mode=ambient + STRICT PeerAuthentication for the whole mesh | Mesh workloads only, over mTLS |
| **In the mesh, PERMISSIVE** | mesh.meshPermissive (tenant namespaces being onboarded) | Ambient label + a namespace-level PeerAuthentication mode: PERMISSIVE | Mesh workloads over mTLS, plus non-mesh callers in plaintext (narrowed by NetworkPolicy) |
| **Outside the mesh** | Every other platform namespace | istio.io/dataplane-mode=none. Also in istio-cni excludeNamespaces as a backstop. | The callers NetworkPolicy names; plaintext |
| **Always out (fixed)** | Chart constant | Same as outside. Not editable. | GKE-managed |

Why platform components stay outside:
  - **Argo CD** installs and repairs the mesh. Inside it, a mesh failure disables the tool that would roll it back. This happened on the first deployment: ambient enrollment cut Argo CD off from itself and the platform install stalled.
  - **Admission webhooks** (Kyverno, ESO, VictoriaMetrics operator, istiod): inside the mesh, ztunnel would sit in the path of every Kubernetes API write.
  - **Monitoring and alerting** must keep working during a mesh incident.
  - Node agents and host-network pods are never captured anyway; the Istio control plane and gateways are the mesh's own infrastructure.

The one platform exception is **monitoring-mesh**: tenant pods accept only mTLS, so the scraper that reads them must be a mesh client. It holds only that scraper; storage, dashboards, alerting and the platform scraper stay outside.
  - Exceptions are **namespace-level only**. Pod-level opt-out labels, workload-scoped PeerAuthentications and portLevelMtls are blocked by policy (§6.7). Tenant namespaces cannot leave the mesh; mesh.meshPermissive is for onboarding plaintext callers.
  - Traffic between platform components is plaintext, limited by default-deny NetworkPolicy (§6.5). The ingress gateway reaches Argo CD's UI over Argo CD's own TLS.
|  |  |  |  |  |
| :- | :- | :- | :- | :- |
| **Namespace** | **Contents** | **Mesh state** | **PSA level** | **Why** |
| argocd | Argo CD | outside | restricted | Installs and repairs the mesh; must not depend on it |
| istio-system | istiod, istio-cni, ztunnel | outside | privileged | istiod serves webhooks. CNI and ztunnel are node agents. |
| istio-ingress | Istio ingress gateway | outside | baseline | The gateway is itself a mesh proxy (HBONE to tenants) and receives from the Google LB |
| kyverno | Kyverno | outside | restricted | Admission webhooks: keep ztunnel off the API write path |
| external-secrets | ESO | outside | restricted | Webhook |
| cert-manager | cert-manager | outside | restricted | Webhook |
| vm-operator | VictoriaMetrics operator | outside | restricted | Webhook |
| monitoring | VMSingle, platform vmagent, vmalert, Alertmanager, Grafana, kube-state-metrics, Kiali (opt.) | outside | restricted | Metrics and alerts must survive a mesh incident |
| monitoring-mesh | vmagent for tenant workloads | **in the mesh** (platform exception) | restricted | Tenant pods accept only mTLS |
| monitoring-node | node-exporter, OBI | outside | privileged | Host PID/network access. Host-network pods are never captured. |
| otel | OTel Collector | outside | restricted | Tenants, gateways and host-network OBI send OTLP in plaintext; NetworkPolicy names exactly those senders on 4317/4318. |
| default | Nothing should run here | in the mesh (tenant) | restricted | Nothing runs unmeshed by accident |
| apps-\* | Workloads | in the mesh, STRICT | restricted | Tenant workloads |
| kube-system, kube-public, kube-node-lease, gke-\*, gmp-\* | GKE-managed | always out | GKE-managed | Not ours to change |

-----
## 4\. Prerequisites
|  |  |
| :- | :- |
| **Item** | **Detail** |
| GCP Organization | Required by FAST. Cloud Identity Free on a domain you own is sufficient. FAST's org-setup stage expects one organization (ideally empty) and credentials with admin access to it and to one billing account. |
| Groups | As defined by the chosen FAST factory dataset (org admins, network admins, etc.) |
| Domain and DNS | A Cloud DNS zone (or delegated subdomain) for edge hostnames |
| Source control | GitHub repository. FAST extras/0-cicd-github provisions workload identity federation for Actions. |
| Tooling | Terraform ≥ 1.12.2 (Fabric v61 minimum; OpenTofu is supported by Fabric), gcloud, kubectl, helm |

**Standalone mode:** if an org and folder structure already exist and only a project is needed, skip layer 1. infra/envs/\<env\>/1-project creates the project and VPC with Fabric's project and net-vpc modules at the same tag. Layers 2–4 only consume project\_id, network, subnetwork and secondary range names, so they are unchanged.
-----
## 5\. Repository layout
``` Unset
.
├── README.md                         # quickstart: order of operations per layer
├── docs/
│   ├── DESIGN.md                     # this document
│   ├── adr/                          # one file per decision in §2 as it evolves
│   └── runbooks/                     # upgrade, DR restore, mTLS rollout, toggle changes
├── foundation/                       # LAYER 1 — run by org admin
│   ├── fast/                         # git subtree of cloud-foundation-fabric/fast @ v61.0.0
│   └── data/                         # our FAST factory YAML: org, folders, networking, projects
├── infra/
│   ├── modules/
│   │   ├── gke-cluster/              # wraps CFT beta-private-cluster with hardened defaults
│   │   ├── registry/                 # Artifact Registry remote repositories
│   │   ├── edge/                     # static IP, DNS records, cert map, Cloud Armor policy
│   │   ├── workload-identity/        # IAM bindings for platform KSAs (collector, ESO, ...)
│   │   ├── backup/                   # Backup for GKE plan (toggle)
│   │   └── argocd-bootstrap/         # Argo CD install, cluster secret, root ApplicationSet
│   └── envs/
│       └── prod/
│           ├── 1-project/            # standalone mode only
│           ├── 2-cluster/            # LAYER 2 root module (own state)
│           ├── 3-bootstrap/          # LAYER 3 root module (own state)
│           └── clusters/<key>.tfvars # ← infra toggles, one file per cluster (ADR 0009)
├── gitops/
│   ├── platform/                     # LAYER 4 app-of-apps Helm chart
│   │   ├── Chart.yaml
│   │   ├── templates/                # one Argo CD Application per component, gated by flags
│   │   ├── values.yaml               # defaults + pinned chart versions
│   │   └── values-<key>.yaml         # ← in-cluster toggles, one file per cluster
│   ├── components/                   # per-component values and extra manifests
│   │   ├── namespaces/  istio/  ingress/  policy/  secrets/
│   │   └── observability/{metrics,obi,otel-collector,dashboards,alerts}/
│   └── apps/                         # ApplicationSet for team workloads
├── renovate.json                     # automated pin bumps (charts, modules, providers)
└── .github/workflows/                # fmt/validate/plan/apply via WIF; helm template + kubeconform
```
Layers 2 and 3 are separate root modules because the Kubernetes and Helm providers need a cluster endpoint that only exists after layer 2 applies.
-----
## 6\. Layer design
### 6.1 Layer 1 — Foundation (FAST)
  - **Vendoring:** foundation/fast is a git subtree of cloud-foundation-fabric/fast at **v61.0.0**. FAST is designed to be forked and owned. Our factory data lives in foundation/data.
  - **Stages used:** 0-org-setup (Classic dataset, trimmed), 2-networking, 2-project-factory, extras/0-cicd-github.
  - **Stages deferred:** 1-vpcsc and 2-security (enable for CMEK or VPC-SC requirements), 3-secops-dev, NGFW/SWP add-ons.
  - **No GKE stage:** current FAST ships no GKE stage, so the cluster lives in layer 2 of this repo.
**Network plan (example, one environment):**
|  |  |  |
| :- | :- | :- |
| **Range** | **CIDR** | **Purpose** |
| Node subnet | 10.10.0.0/24 | Up to \~250 nodes |
| Pods (secondary) | 10.20.0.0/18 | 64 nodes × /24 at 110 pods/node |
| Services (secondary) | 10.30.0.0/22 | \~1,000 Services |
| Control plane | 172.16.0.0/28 | Private control plane range |

**Shared VPC IAM** (set in the project factory): the service project's GKE service agent needs Host Service Agent User on the host project and Compute Network User on the subnet. The GKE Gateway controller also requires the latter.
**APIs enabled in the service project:** container, compute, artifactregistry, secretmanager, certificatemanager, dns, gkebackup, binaryauthorization, logging, monitoring, cloudtrace, telemetry, iamcredentials.
### 6.2 Layer 2 — Cluster
infra/modules/gke-cluster wraps **CFT beta-private-cluster v47.2.0** and reproduces safer-cluster's hardening explicitly. Only variable names verified in v47.2.0 are listed.
|  |  |  |
| :- | :- | :- |
| **Setting** | **Value** | **Reason** |
| regional | true (false for dev) | 99.95% control-plane SLA |
| release\_channel | REGULAR | Recommended channel |
| datapath\_provider | ADVANCED\_DATAPATH | Dataplane V2: eBPF networking and NetworkPolicy enforcement |
| gateway\_api\_channel | CHANNEL\_STANDARD | GKE manages Gateway API CRDs (see R5) |
| enable\_private\_nodes | true | No public node IPs |
| enable\_private\_endpoint | true | No public IP endpoint |
| dns\_allow\_external\_traffic | true | IAM-gated access for CI and admins over the DNS-based endpoint |
| master\_authorized\_networks | \[\] | No IP allowlists. Access is governed by IAM. |
| master\_global\_access\_enabled | true | As in safer-cluster |
| issue\_client\_certificate | false | As in safer-cluster |
| remove\_default\_node\_pool | true | Explicit node pools only |
| enable\_shielded\_nodes | true | Secure boot and integrity monitoring |
| enable\_binary\_authorization | true | Project policy starts in dry-run (toggle) |
| monitoring\_enable\_managed\_prometheus | false | Avoid paying per sample for data VictoriaMetrics already stores |
| monitoring\_enabled\_components | \["SYSTEM\_COMPONENTS"\] | GKE system metrics for console pages |
| security\_posture\_mode | BASIC | Built-in posture findings |
| enable\_cost\_allocation | true | Per-namespace cost in billing export |
| gke\_backup\_agent\_config | true when backup is enabled | Required by Backup for GKE |
| enable\_secret\_manager\_addon | false (toggle) | ESO is the default secret path |
| enable\_cilium\_clusterwide\_network\_policy | false | Public beta. Namespaced NetworkPolicy is enough (R3). |
| deletion\_protection | true | — |
| Maintenance | Weekend window, plus an exclusion for **minor** upgrades | Keeps GKE inside Istio's supported Kubernetes range (R4) |
| Node pool | e2-standard-4, COS containerd, 1 node per zone, autoscale to 2 per zone, auto-repair and auto-upgrade, surge upgrades | ztunnel, istio-cni, OBI and node-exporter run on every node. Small nodes waste a larger share. |

**Artifact Registry remote repositories** act as pull-through caches for docker.io (Istio images live on Docker Hub since 1.31), ghcr.io, quay.io and registry.k8s.io. All Helm values rewrite image registries to these repositories. Binary Authorization's policy allowlists them plus GKE system images.
**Edge resources:** a global static IP, Cloud DNS A records (apex and wildcard), a Certificate Manager map with a Google-managed certificate (DNS authorization), and a Cloud Armor policy with preconfigured WAF rules in preview mode until tuned.
**Workload identities** (Workload Identity Federation for GKE, direct principal bindings, no service-account keys):
|  |  |
| :- | :- |
| **Kubernetes SA** | **Roles** |
| otel/otel-collector | Cloud Telemetry Traces Writer, Service Usage Consumer (quota project) |
| external-secrets/external-secrets | Secret Manager Secret Accessor, scoped to platform-\* secrets |

### 6.3 Layer 3 — Bootstrap
1.  Connect to the cluster over the **DNS-based endpoint** with a short-lived Google token.
2.  helm\_release installs **Argo CD v3.6.7** (argo-cd chart 10.20.12) in argocd. It runs non-HA at launch scale.
3.  Create the in-cluster **Argo CD cluster secret** with labels (platform: enabled, env: prod) and annotations carrying layer-2 outputs: project ID, region, cluster name, static IP name, cert map name, Cloud Armor policy name, and Artifact Registry URL. This is the GitOps Bridge pattern without the v0.1.0 module.
4.  Create one **root ApplicationSet**. A cluster generator selects platform: enabled and renders an Application for gitops/platform with values.yaml + values-\<env\>.yaml. Cluster annotations are passed as Helm parameters.
5.  **Hand-off:** the platform chart contains an argocd Application (same chart, release name and namespace) that adopts the install. The Terraform helm\_release uses lifecycle { ignore\_changes = all } and is never re-applied after bootstrap (R16).
### 6.4 Layer 4 — GitOps platform chart
Each component is one template rendering an Argo CD Application, wrapped in {{- if .Values.\<component\>.enabled }}. Chart versions are pinned in values.yaml.
|  |  |
| :- | :- |
| **Wave** | **Components** |
| −2 | Namespaces (PSA and ambient labels from §3.3) |
| −1 | Argo CD (self), Istio base, External Secrets, cert-manager, VictoriaMetrics operator |
| 0 | istiod, istio-cni, ztunnel, Kyverno |
| 1 | Kyverno policies, platform ExternalSecrets, metrics stack, OTel Collector, OBI |
| 2 | Istio ingress gateway, edge (GKE Gateway, HTTPRoutes, policies), mesh config (PeerAuthentication, Telemetry), baseline NetworkPolicies |
| 3 | Kiali (opt.), Sloth (opt.), apps ApplicationSet |

**Argo CD settings applied to every platform Application:**
  - ServerSideApply=true. This is required for Argo CD's own CRDs since 3.3 and for other large CRDs (VictoriaMetrics, Istio, Kyverno). In 3.6 it also switches diffing to server-side diff.
  - ignoreDifferences + RespectIgnoreDifferences=true for webhook configurations patched at runtime by istiod, Kyverno and the VictoriaMetrics operator.
  - VictoriaMetrics chart: set argocdReleaseOverride to the Application name (the chart documents this for Argo CD), and keep its Prometheus-operator object converter enabled.
  - CreateNamespace=false. Namespaces are managed explicitly in wave −2.
### 6.5 Service mesh — Istio ambient
  - **Install:** Helm charts base, istiod, cni, ztunnel at **1.32.2**, profile=ambient, global.platform=gke. GKE keeps CNI binaries in nonstandard paths. Images come from the Docker Hub remote repository.
  - **ResourceQuota:** istio-cni and ztunnel use the system-node-critical priority class. On GKE that requires a ResourceQuota in their namespace. The ambient profile creates one in istio-system; the chart includes a fallback manifest if per-component charts do not.
  - **Enrollment and mTLS** implement the model in §3.3:
      - The mesh-wide PeerAuthentication in istio-system takes its mode from mesh.defaultMtls (STRICT).
      - The namespace template labels tenant namespaces and monitoring-mesh istio.io/dataplane-mode=ambient, and every other platform namespace istio.io/dataplane-mode=none.
      - Tenant namespaces come from Git (apps.namespaces). Kyverno stops anyone but Argo CD from changing mesh labels, and anyone from creating a namespace that opts out (§6.7).
      - istio-cni's excludeNamespaces lists every managed namespace outside the mesh plus the system list, so a mislabeled namespace is still skipped.
      - Each namespace in mesh.meshPermissive gets one PeerAuthentication named default with mode: PERMISSIVE and no selector. Only namespaces in the mesh can be listed; the render fails otherwise.
      - DISABLE is not used: ambient mode does not support it.
  - **Onboarding** a tenant namespace that still has non-mesh callers: add it to mesh.meshPermissive, move the callers into the mesh, then remove it from the list. The global default stays STRICT throughout.
  - **Waypoints:** for each namespace listed in mesh.waypoints, render a Gateway (class istio-waypoint) and label the namespace istio.io/use-waypoint.
  - **Ingress (two layers of Gateway API):**
      - Istio Gateway (class istio) in istio-ingress, with Service type ClusterIP. App HTTPRoutes attach here.
      - GKE Gateway (class gke-l7-global-external-managed) with the static IP and the cert map annotation. One edge HTTPRoute forwards to the Istio gateway Service.
      - HealthCheckPolicy on the Istio gateway Service probes port 15021 at /healthz/ready.
      - GCPBackendPolicy attaches Cloud Armor, plus IAP when ui.exposure: iap.
      - The LB → gateway hop uses HTTPS (re-encryption), following Google's edge-to-mesh reference. It can be toggled to HTTP.
  - **Baseline NetworkPolicy** in every managed namespace: default-deny ingress, then allow the same namespace and the control plane (webhooks, konnectivity), plus:
      - **in the mesh:** TCP 15008 (HBONE) and 169.254.7.127/32 (ambient's SNAT address for kubelet probes);
      - **outside the mesh:** the platform scraper (monitoring) on network.metricsPorts, and the plaintext callers each namespace has, named explicitly: OTLP into otel from tenant namespaces, istio-ingress and node IPs (4317/4318); the tenant scraper's writes into VMSingle (8428); the ingress gateway to platform UI pods (IAP); istiod's ports; Google front ends to the gateway.
      - Charts' own NetworkPolicies are turned off: they allow only application ports, which breaks pods in the mesh (R3).
      - Inside the mesh, NetworkPolicy no longer separates namespaces: HBONE arrives from any mesh pod (R22).
  - **Access logs** are off by default (mesh.accessLogs).
### 6.6 Observability
#### Metrics and compute monitoring
victoria-metrics-k8s-stack **0.100.2** (VictoriaMetrics **v1.158.0**) deploys:
  - **VMSingle:** retention from values; PVC on a regional pd-balanced StorageClass; -dedup.minScrapeInterval equal to the scrape interval.
  - **vmagent ×2:** HA scraping. It buffers to disk while storage is briefly unavailable. This platform scraper is outside the mesh and selects only namespaces outside it.
  - **vmagent for tenant workloads** (VMAgent "tenants", namespace monitoring-mesh): the one platform component in the mesh, because tenant pods accept only mTLS. It selects only namespaces in the mesh and writes to VMSingle.
  - **vmalert** and **Alertmanager ×2**
  - **Grafana**
  - **kube-state-metrics** and **node-exporter** (namespaceOverride: monitoring-node)
**Scrape targets:** kubelet/cAdvisor, kube-state-metrics, node-exporter, ztunnel (:15020), waypoints, istiod (:15014), Istio ingress gateway, OBI, VictoriaMetrics components, Argo CD, Kyverno, ESO, and collector self-metrics.
**Cost and cardinality controls (values):**
  - Scrape interval (30s default; 60s halves samples)
  - Drop lists for unused histogram buckets
  - Per-target sample limits
#### API-level monitoring
|  |  |  |
| :- | :- | :- |
| **Source** | **Signal** | **Default** |
| ztunnel | TCP bytes and connections per workload pair | on |
| OBI DaemonSet | HTTP/gRPC request rate, errors and latency per service. Spans when tracing is enabled. | on |
| Waypoints (listed namespaces only) | Istio L7 metrics and spans | off (opt-in) |

OBI is configured with route grouping, so URL paths containing IDs do not create a new label value per ID. It exposes a Prometheus endpoint scraped by vmagent.
#### Traces
  - **Collector:** Google-built OpenTelemetry Collector **0.167.0**, deployed with the upstream opentelemetry-collector Helm chart **0.185.0** (image override), as a 2-replica Deployment in otel.
  - **Pipeline:**
      - otlp receiver
      - memory\_limiter
      - optional probabilistic\_sampler (the collector cut)
      - otlphttp exporter to https://telemetry.googleapis.com, authenticated by the googleclientauth extension
  - **Batching:** exporter-level batching (sending\_queue). The batch processor was deprecated on 2026-11-24.
  - **No tail sampling:** it is beta and stateful, and needs trace-aware load balancing across replicas.
  - **Istio:** meshConfig.extensionProviders points to the collector, and a Telemetry resource sets randomSamplingPercentage.
  - **App defaults:** a Kyverno mutate policy adds OTEL\_EXPORTER\_OTLP\_ENDPOINT, OTEL\_SERVICE\_NAME (from the app.kubernetes.io/name label) and the sampler variables to pods in enrolled namespaces, without overriding values an app already sets. This replaces the OTel Operator.
#### Logs
GKE system and workload logs go to Cloud Logging, which is the default. Terraform-managed exclusion filters (toggles) drop health-check and probe noise. Default retention is 30 days, which carries no retention charge.
#### Dashboards and alerting
  - **Grafana:** data sources and dashboards are provisioned from Git, so the pod holds no state worth keeping. The data source is VMSingle (Prometheus type).
  - **Dashboards:**
      - stack defaults (Kubernetes, nodes)
      - Istio control plane, ztunnel and waypoint
      - OBI RED
      - Argo CD, Kyverno
  - **Access:** kubectl port-forward by default. With ui.exposure: iap, a separate hostname is placed behind IAP.
  - **Alerting:**
      - vmalert evaluates the stack's default rules plus platform rules.
      - Alertmanager receivers come from Secret Manager via ESO.
      - Two independent outside checks:
          - an always-firing **Watchdog** alert routed to an external heartbeat service, which catches a dead alerting pipeline
          - a Cloud Monitoring **uptime check** on the public edge hostname, which catches a dead user path
  - **SLOs (optional):** Sloth generates PrometheusRule objects. The VictoriaMetrics operator converts them to VMRules.
### 6.7 Security and policy
  - **Pod Security Admission:** namespace labels per §3.3. Privileged only for istio-system and monitoring-node.
  - **Mesh guardrails** (Kyverno). These run in **enforce mode from day one**, regardless of policy.kyverno.mode, because each one blocks a silent mTLS downgrade:
      - **Namespaces:** only the Argo CD controller may add, change or remove mesh labels (istio.io/dataplane-mode, istio.io/use-waypoint, istio.io/rev). Nobody may create a namespace that opts out of the mesh. GKE system namespaces are exempt.
      - **PeerAuthentication:** deny any mode other than STRICT outside mesh.meshPermissive namespaces. Deny selector and portLevelMtls everywhere, which keeps exceptions namespace-level. Only the Argo CD controller's service account may create or change PeerAuthentications (Kyverno subject match plus RBAC).
      - **Pods:** in namespaces in the mesh, deny the istio.io/dataplane-mode: none opt-out label and the bypass-inbound-capture annotation.
  - **Argo CD never depends on Kyverno.** Argo CD repairs Kyverno, so Kyverno's webhooks skip the argocd namespace (and Kyverno's own), and the guardrails skip requests from the Argo CD controller, the one identity they allow. The general policies fail open in audit mode and fail closed in enforce mode.
  - **General Kyverno policies** (policy.kyverno.mode: audit → enforce):
      - Restrict images to the Artifact Registry repositories.
      - Disallow privileged pods and host namespaces outside the exempt list.
      - Require resource requests.
      - Disallow :latest.
      - Inject OTEL env (mutate).
  - **Binary Authorization:** the project policy starts in dry-run and moves to enforce once the allowlist is complete.
  - **Control-plane access:** DNS-based endpoint only, gated by IAM (container.clusters.connect plus RBAC). There are no IP allowlists.
  - **Secrets:** an ESO ClusterSecretStore backed by Secret Manager through Workload Identity. No secrets in Git.
### 6.8 Backup and disaster recovery
  - **Source of truth:** Git, plus Terraform state in FAST's versioned GCS buckets. The cluster itself is disposable.
  - **Stateful data:** the VMSingle volume (metrics history). Grafana is provisioned from Git. Alertmanager silences are minor.
  - **Backup for GKE:** a plan for the monitoring namespace (daily, 7-day retention). Pricing since March 2026 is **$9 per namespace-month + $0.045/GiB-month** (us-central1 list). Set backup\_for\_gke.enabled = false to drop it, and optionally switch to a VolumeSnapshot CronJob instead.
  - **Not used:** the operator's vmBackup field relies on vmbackupmanager, which is Enterprise-only.
  - **DR procedure:** re-apply layers 2–3; Argo CD re-syncs the platform; restore the monitoring backup. Time this in validation step S7 to set an RTO.
-----
## 7\. Configuration and feature toggles
### 7.1 Where settings live
|  |  |  |  |
| :- | :- | :- | :- |
| **File** | **Scope** | **Applied by** | **Effect time** |
| infra/envs/prod/clusters/\<key\>.tfvars | GCP resources | CI terraform apply | On merge |
| gitops/platform/values-\<key\>.yaml | In-cluster features | Argo CD auto-sync | Minutes after merge |

### 7.2 In-cluster toggles — gitops/platform/values-\<key\>.yaml
``` Unset
mesh:
  defaultMtls: STRICT           # mTLS mode for everything in the mesh
  # Tenant namespaces (apps-*, default) are always in the mesh; platform namespaces are not (one exception,
  # the tenant metrics scraper). That split is fixed in gitops/platform/values.yaml, not configurable here.
  # GKE system namespaces (kube-system, kube-public, kube-node-lease, gke-*, gmp-*) are always out.
  meshPermissive: []            # tenant namespaces that also accept plaintext, while onboarding them
  accessLogs: false
  waypoints: []                 # e.g. [apps-payments] → L7 metrics/policy for that namespace

observability:
  metrics:
    scrapeInterval: 30s         # 60s halves sample volume
    retention: 30d
    dropUnusedHistogramBuckets: true
  apiMetrics:
    obi:     { enabled: true }  # HTTP/gRPC RED for every service
    ztunnel: { enabled: true }  # L4 metrics (cheap; keep on)
  tracing:
    mode: sampled               # off | sampled | full
    samplePercent: 10           # head-sampling ratio used by SDKs, Istio and OBI
    sources:
      sdk: true                 # Kyverno injects OTEL_* env into enrolled namespaces
      istioWaypoints: true      # only matters where waypoints exist
      obi: false                # OBI spans (metrics stay on regardless)
    collectorSamplePercent: 100 # extra cut applied after head sampling (multiplies)
  kiali: { enabled: false }
  slo:   { enabled: false }     # Sloth (0.x)

alerting:
  enabled: true
  heartbeat: { enabled: true }

policy:
  kyverno:
    mode: audit                 # audit | enforce

secrets:
  secretManagerCsi: { enabled: false }   # GKE add-on for apps (also needs the infra flag)

ui:
  exposure: none                # none | iap
```
**What observability.tracing.mode does:**
|  |  |  |  |  |  |
| :- | :- | :- | :- | :- | :- |
| **Mode** | **Collector** | **Istio Telemetry** | **OBI spans** | **Injected SDK sampler** | **Cloud Trace cost** |
| off | Traces pipeline → nop exporter (**immediate**; apps don't log export errors) | 0% | disabled | always\_off (applies on next pod restart) | $0 |
| sampled | Pass-through (plus collectorSamplePercent) | samplePercent | samplePercent if sources.obi | parentbased\_traceidratio = samplePercent/100 | ≈ proportional |
| full | Pass-through | 100% | 100% if sources.obi | parentbased\_always\_on | Highest |

Head sampling is parent-based, so a trace is kept or dropped as a whole. collectorSamplePercent is a cost brake that multiplies with samplePercent.
### 7.3 Infrastructure toggles — infra/envs/prod/clusters/\<key\>.tfvars
These are the repo's own module variables. They are not CFT's.
``` Unset
cluster_location_type = "regional"         # "zonal" for dev (fee covered by free-tier credit)
node_pool = {
  machine_type = "e2-standard-4"
  min_per_zone = 1
  max_per_zone = 2
  spot         = false
}
binary_authorization_mode = "DRYRUN"       # DRYRUN | ENFORCE
cloud_armor_mode          = "preview"      # preview | enforce
backup_for_gke = {
  enabled     = true
  namespaces  = ["monitoring"]
  retain_days = 7
}
secret_manager_addon = false
log_exclusions = {
  health_checks = true
  probe_noise   = true
}
```
### 7.4 Toggle rules
1.  Optional features' GCP prerequisites (IAM bindings, APIs) are always created, so in-cluster toggles never need Terraform.
2.  Disabling a component prunes its Kubernetes resources. PVCs use Retain so re-enabling recovers data.
3.  Toggles are validated in CI by rendering the chart for every combination listed in ci/toggle-matrix.yaml and running kubeconform.
-----
## 8\. Version baseline and maturity review
Versions are the latest stable upstream tags on **2026-12-20**. Pin exact patches at build time and let Renovate move them.
|  |  |  |  |  |  |
| :- | :- | :- | :- | :- | :- |
| **Area** | **Component** | **Version** | **Packaging** | **0.x?** | **Notes** |
| IaC | Terraform | 1.17.3 | — | no | Fabric v61 requires ≥ 1.12.2 |
| IaC | OpenTofu (alt.) | 1.13.12 | — | no | Fabric ships .tofu version files |
| IaC | Google providers | 8.12.x | — | no | Fabric v61: \>= 8.12.0, \< 9. CFT v47.2: \>= 7.39.0, \< 9. |
| IaC | Kubernetes / Helm providers | 3.6.x / 3.3.x | — | no | CFT allows kubernetes \< 4 |
| Foundation | Fabric / FAST | v61.0.0 | git tag | no |  |
| Cluster | CFT GKE module | v47.2.0 | registry | no | beta-private-cluster |
| Cluster | GKE | REGULAR channel | managed | no | Channel offers 1.34–1.37 today |
| Mesh | Istio | 1.32.2 | Helm (same) | no | Supports Kubernetes 1.33–1.37. Confirm the pinned patch includes the Dec 2026 ambient PeerAuthentication fix (R21). |
| Mesh | Gateway API CRDs | GKE-managed | managed | no | Upstream latest is v1.7.1 |
| GitOps | Argo CD | 3.6.7 | argo-cd chart 10.20.12 | no |  |
| Policy | Kyverno | 1.20.0 | Helm | no |  |
| Secrets | External Secrets | 3.0.0 | Helm | no |  |
| Certificates | cert-manager | 1.22.0 | Helm | no | For applications only |
| Metrics | VictoriaMetrics | 1.158.0 | victoria-metrics-k8s-stack **0.100.2** | chart |  |
| Metrics | VictoriaMetrics operator | **0.76.0** (latest tag) | operator chart 0.69.x via the stack | **yes** | Runtime dependency; see below |
| Metrics | kube-state-metrics | 2.21.0 | chart 9.1.x | no |  |
| Metrics | node-exporter | 1.13.1 | chart 6.0.x | no |  |
| Metrics | Alertmanager | **0.35.1** | via operator | **yes** | Long-standing convention |
| Viz | Grafana | 13.4.0 | chart 14.5.x (grafana-community repo) | no | Chart now pulled from the community repo |
| Traces | OTel Collector (Google-built otelcol-google) | **0.167.0** | opentelemetry-collector chart **0.185.0** | **yes** | Long-standing convention. The distro manifest includes every component used below. |
| API metrics | OBI | 1.0.1 | chart **0.16.8** | chart | First stable OBI release was in 2026 |
| Optional | Kiali | 2.36.1 | Helm | no | Off by default |
| Optional | Sloth | **0.16.0** | Helm | **yes** | Off by default |

**OTel Collector component stability (v0.167.0):**
|  |  |  |
| :- | :- | :- |
| **Component** | **Stability** | **Use** |
| otlp receiver, otlphttp exporter | stable (traces, metrics, logs) | used |
| memory\_limiter | beta | used |
| probabilistic\_sampler | beta | used (optional cut) |
| googleclientauth extension | beta | used (required for the Telemetry API) |
| nop exporter | beta | used (mode: off) |
| tail\_sampling | beta, stateful, seeking maintainers | **avoided** |
| batch processor | **deprecated** 2026-11-24 | **avoided** |
| googlecloud exporter | beta | avoided (OTLP preferred) |

### 8.1 How to read the 0.x flags
|  |  |  |
| :- | :- | :- |
| **Category** | **Components** | **Assessment and mitigation** |
| 0.x by long-standing convention, production-proven | Alertmanager 0.35, OTel Collector 0.167 | Low risk. The core OTLP path is stable. Expect frequent config deprecations in the Collector (the batch processor is a current example): read changelogs on every bump. |
| **0.x runtime with real upgrade risk** | **VictoriaMetrics operator 0.76** (CRDs at v1beta1) | **Main maturity risk.** Pin exactly. Bump only after a test install in a sandbox env. Keep ServerSideApply. Fallback: plain victoria-metrics-single / -agent / -alert charts with no operator. |
| 0.x Helm chart wrapping ≥1.0 software | VM stack 0.100.2, OTel chart 0.185.0, OBI chart 0.16.8 | Chart values can break between minors. Pin charts, review helm template diffs in CI. |
| Young but stable | OBI 1.0.x | First stable release in 2026. Compatibility commitments now exist. Validate on GKE nodes (R9). |
| Avoided as immature | VictoriaTraces 0.13 (pre-GA), GitOps Bridge module 0.1.0, OTel Operator 0.165, external-dns 0.24, Managed OpenTelemetry for GKE (preview at Feb 2026 launch), Cilium clusterwide network policy on GKE (public beta), tail sampling (beta) | Not installed. Each has a documented replacement in this design. |

-----
## 9\. Compatibility and integration risks
Severity: **H** = can block launch, **M** = needs explicit handling, **L** = watch item. Spikes S0–S7 are defined in §12.
|  |  |  |  |  |
| :- | :- | :- | :- | :- |
| **ID** | **Risk** | **Sev** | **Mitigation** | **Check** |
| R1 | **STRICT mTLS rejects traffic that originates outside the mesh:** the GKE LB, the GKE control plane calling admission webhooks, non-mesh scrapers, host-network agents. | H | Only tenant namespaces are in the mesh (§3.3). The LB targets only the Istio ingress gateway, which is outside the mesh. Webhook namespaces are outside, so ztunnel is never on the API write path. The tenant scraper is in the mesh. The collector is outside. Host-network pods are never captured. | S3 |
| R2 | **Istio ambient on Dataplane V2** is not covered by Istio's own docs; the GKE section only covers CNI paths and ResourceQuota. A community walkthrough shows it working. Dataplane V2 cannot be disabled on an existing cluster. | H | Gate the production cluster on spike S1. Fallback: create the cluster with the legacy datapath plus Calico NetworkPolicy. Decide before creation. | S1 |
| R3 | **Default-deny NetworkPolicy breaks kubelet probes** after ambient enrollment: probes are SNAT'd from 169.254.7.127, and Cilium-based dataplanes stop exempting them. HBONE (15008) must also be allowed. | H | Baseline NetworkPolicy template (§6.5); charts' own NetworkPolicies are turned off, since they allow only application ports (tested) | S1 |
| R4 | **GKE auto-upgrades can outrun Istio's supported Kubernetes range** (Istio 1.32: 1.33–1.37; GKE 1.38 already exists in alpha). | M | Maintenance exclusion for minor upgrades. Upgrade Istio first, then lift the exclusion. Alert when cluster version approaches the end of Istio's range. | runbook |
| R5 | **Gateway API CRD ownership:** GKE manages the CRDs when the channel is enabled. Installing Istio's or upstream CRDs on top can conflict. Experimental-channel resources are unavailable (e.g. Istio 1.32's experimental AuthorizationPolicy → HTTPRoute targeting). | M | Do not install upstream Gateway API CRDs. Istio's docs say to install them when absent, but on GKE they are already managed. Confirm GKE's CRD version covers Istio's needs. | S2 |
| R6 | **Private control plane vs CI:** safer-cluster forces deployment through the private endpoint and has no DNS-endpoint input. | M | Use beta-private-cluster with dns\_allow\_external\_traffic = true (D2) | S0 |
| R7 | **Image sources:** Istio images moved to Docker Hub in 1.31, with anonymous pull limits. Private nodes egress via Cloud NAT. Binary Authorization in enforce mode blocks unlisted registries. | M | Artifact Registry remote repositories plus registry rewrites in all values. Binary Authorization dry-run until the allowlist is complete. | S5 |
| R8 | **Argo CD and controller-mutated or large objects:** Argo CD's ApplicationSet CRD exceeds the client-side apply limit since 3.3. istiod, Kyverno and the VictoriaMetrics operator patch webhook configurations at runtime. The VictoriaMetrics chart needs argocdReleaseOverride. | M | ServerSideApply=true everywhere, ignoreDifferences for webhook configs, and the chart override (§6.4) | S5 |
| R9 | **OBI next to Dataplane V2 (Cilium):** both attach traffic-control eBPF programs. TCX mode coexists cleanly. In netlink fallback, OBI refuses to start if Cilium uses priority 1, and GKE's Cilium settings are not user-configurable. | M | Verify TCX on GKE node kernels. Fallback: disable OBI's TC-based features (network metrics, context propagation) and keep app-level RED, or rely on waypoints for HTTP metrics. | S4 |
| R10 | **Privileged components vs Pod Security and Kyverno:** istio-cni, ztunnel, OBI and node-exporter need privileges. | M | Dedicated privileged namespaces (istio-system, monitoring-node) and explicit Kyverno exclusions | S5 |
| R11 | **OTel Collector churn and Telemetry API setup:** batch processor deprecated; tail sampling beta and stateful; the Telemetry API needs googleclientauth, a quota project and specific roles. | M | Exporter batching, probabilistic sampling, Google-built distro, roles in §6.2 | S6 |
| R12 | **Single-node VictoriaMetrics** is one replica, and its operator is 0.x. | M | Regional PD, vmagent disk buffering, Backup for GKE, pinned operator. Upgrade path: VMCluster. | S7 |
| R13 | **Cost traps:** GKE Managed Prometheus or Managed OpenTelemetry for GKE would bill metrics per sample; Istio histogram cardinality; Cloud Logging volume. | L | Module default kept off; neither managed feature enabled; drop rules; log exclusions | review |
| R14 | **FAST scope:** needs org admin and billing admin; ships no GKE stage today; its Minimal dataset is TBD. | M | Standalone mode (§4). Cluster lives in this repo's layer 2. | — |
| R15 | **Provider coupling between Fabric and CFT:** the ranges overlap today (8.12.x); Fabric raises its floor each release. | L | Separate root modules and state per layer, so each can move independently | CI |
| R16 | **Argo CD hand-off:** Terraform and Argo CD both describing Argo CD. | L | ignore\_changes = all on the bootstrap release; never re-applied (§6.3) | S5 |
| R17 | **Backup licensing:** the operator's built-in vmBackup needs Enterprise vmbackupmanager. | L | Backup for GKE or VolumeSnapshots | S7 |
| R18 | **Node agents on small nodes:** ztunnel and istio-cni run everywhere, and a ztunnel upgrade affects every pod on its node. | L | ≥ 4 vCPU nodes. Mesh data-plane upgrades only inside the maintenance window. | runbook |
| R19 | **Self-downgrade of mTLS:** a namespace owner could create a PERMISSIVE PeerAuthentication, remove the ambient label, or opt pods out. | M | Mesh guardrails in Kyverno, enforced from day one. Only Argo CD may write PeerAuthentications. (§6.7) | S3 |
| R20 | **Waypoint L7 policy doesn't apply to non-mesh callers:** they connect straight to the pod. This matters for namespaces in mesh.meshPermissive. | M | NetworkPolicy names the plaintext sources. Waypoint AuthorizationPolicies are not relied on in PERMISSIVE namespaces. | S3 |
| R22 | **Inside the mesh, NetworkPolicy no longer separates namespaces:** traffic arrives over HBONE (15008), which is allowed from any mesh pod, and no AuthorizationPolicies exist yet. A tenant pod can reach pods in another tenant namespace. | M | Follow-up: a default-deny L4 AuthorizationPolicy per tenant namespace (enforced by ztunnel), allowing the same namespace, the ingress gateway and the tenant scraper. | S3 |
| R21 | **Dec 2026 advisory:** ambient silently skipped a port-level STRICT setting under some workload-level PERMISSIVE policies. Fixed in 1.31.4 and 1.30.8. | L | selector and portLevelMtls are blocked by policy, so the pattern can't occur. Confirm the pinned 1.32.x patch includes the fix anyway. | pin review |

-----
## 10\. Sizing and cost at launch
Approximate us-central1 list prices before discounts. **Verify in the pricing calculator** before committing.
|  |  |  |
| :- | :- | :- |
| **Item** | **Basis** | **≈ Monthly** |
| GKE cluster management fee | $0.10/cluster-hour. The free-tier credit covers zonal and Autopilot clusters only, not regional. | \~$73 |
| Nodes | 3 × e2-standard-4 (one per zone) | \~$290 |
| Persistent disks | Node boot disks + 50 GiB regional pd-balanced for VMSingle | \~$30–50 |
| Edge and networking | Global ALB forwarding rule, Cloud NAT, Cloud DNS, Certificate Manager | \~$30–60 |
| Cloud Trace | $0.20/M spans after 2.5M free per billing account; 10% sampling at launch traffic | likely $0 |
| Cloud Logging | 50 GiB/project/month free, then $0.50/GiB | likely $0 |
| Backup for GKE | 1 namespace + small storage | \~$10 |
| **Total** |  | **≈ $430–490** |

The bill is dominated by nodes and the regional fee. For a **dev environment**, a zonal cluster (fee covered by the free-tier credit) with 1–2 spot nodes runs in the low hundreds of dollars or less.
The observability stack itself uses roughly 2–3 vCPU and 6–8 GiB inside these nodes. That is a rough estimate; measure after launch.
-----
## 11\. Upgrades and lifecycle
|  |  |
| :- | :- |
| **Component** | **Policy** |
| All pins | Renovate opens grouped PRs. CI runs terraform plan, helm template for the toggle matrix, and kubeconform. Merge to a sandbox env first (same repo, envs/sandbox). |
| GKE | REGULAR channel with a weekend maintenance window. The minor-upgrade exclusion is lifted only after Istio supports the target minor. |
| Istio | Upgrade within its support window and before each GKE minor. Canary istiod via revision tags. Follow the ambient upgrade guide for ztunnel and istio-cni. |
| Argo CD | Self-managed with ServerSideApply=true. Read the upgrade notes for every minor. |
| VictoriaMetrics operator | Treat every bump as potentially breaking (0.x). Check CRD changes in the changelog and test in sandbox. |
| OTel Collector | Read deprecations on each bump. Never use components marked deprecated. |
| FAST / Fabric | Bump the subtree deliberately. FAST changes org-level resources, so run plan review with the org admin. |

-----
## 12\. Validation plan
Run these spikes in a sandbox project before building the full repo. S1 gates the production cluster design.
|  |  |  |
| :- | :- | :- |
| **\#** | **Spike** | **Pass criteria** |
| S0 | Control-plane access | CI and admins reach the cluster via the DNS endpoint with IAM only. No IP authorized networks exist. |
| S1 | **Ambient on Dataplane V2** | Istio 1.32.2 ambient installs with platform=gke. A test namespace is enrolled with STRICT mTLS. Default-deny NetworkPolicy plus the probe allow keeps pods Ready. Cross-node calls succeed over HBONE. |
| S2 | Edge path | The GKE Gateway reports the Istio ingress gateway healthy (15021). HTTPS works end to end. Cloud Armor is attached. GKE-managed Gateway API CRDs satisfy Istio. |
| S3 | Enrollment model and outside-the-mesh paths | Webhooks outside the mesh (Kyverno, ESO, VictoriaMetrics operator, istiod) work with the STRICT default. The tenant scraper reads STRICT pods; the platform scraper reads every platform target. Tenants, gateways and OBI reach the collector in plaintext. Kyverno rejects: a non-STRICT PeerAuthentication outside mesh.meshPermissive, any selector or portLevelMtls, changing a mesh label, and the pod opt-out label. |
| S4 | OBI on GKE nodes | OBI starts in TCX mode beside Dataplane V2. RED metrics appear for a test service. No packet disruption. |
| S5 | GitOps idempotency | From an empty cluster, all Applications reach Synced/Healthy with no manual steps. A second sync shows no diff. Toggling each component off and on prunes and recreates cleanly. |
| S6 | Tracing toggles | off drops Cloud Trace ingestion to zero within minutes. sampled at 10% gives ≈10% of spans with complete traces. full gives 100%. |
| S7 | Disaster recovery | Destroy the cluster, re-apply layers 2–3, restore the monitoring backup. Record elapsed time as the RTO baseline. |

-----
## 13\. Open questions
1.  **Organization:** greenfield org for FAST, or an existing org (standalone mode)?
2.  **Region:** which region, and do any data-residency rules apply?
3.  **Domain:** which hostnames, and who owns the DNS zone?
4.  **Alert receivers:** email, Slack or PagerDuty, and which external heartbeat service?
5.  **Compliance:** CMEK or VPC-SC? If yes, enable FAST 2-security / 1-vpcsc and database encryption on the cluster.
6.  **Environments:** prod only at launch, or prod + sandbox from day one (recommended for upgrade testing)?
-----
## 14\. References
  - Cloud Foundation Fabric: <https://github.com/GoogleCloudPlatform/cloud-foundation-fabric> (FABRIC-AND-CFT.md, fast/stages/0-org-setup/README.md)
  - CFT GKE module: <https://github.com/terraform-google-modules/terraform-google-kubernetes-engine>
  - Istio ambient platform prerequisites: <https://istio.io/latest/docs/ambient/install/platform-prerequisites>
  - Istio ambient and NetworkPolicy: <https://istio.io/latest/docs/ambient/usage/networkpolicy/>
  - Istio PeerAuthentication reference (ambient notes): <https://istio.io/latest/docs/reference/config/security/peer_authentication/>
  - Istio ambient: add workloads to the mesh: <https://istio.io/latest/docs/ambient/usage/add-workloads/>
  - Istio ambient data plane (waypoint bypass by non-mesh clients): <https://istio.io/latest/docs/ambient/architecture/data-plane/>
  - Ambient PeerAuthentication advisory (CVE-2026-145364): <https://corgea.com/advisories/vulnerabilities/CVE-2026-145364>
  - Istio 1.32 announcement: <https://istio.io/latest/news/releases/1.32.x/announcing-1.32/>
  - Istio 1.31 announcement (artifact locations): <https://istio.io/news/releases/1.31.x/announcing-1.31/>
  - GKE release notes: <https://docs.cloud.google.com/kubernetes-engine/docs/release-notes>
  - GKE pricing: <https://cloud.google.com/kubernetes-engine/pricing>
  - Edge to mesh with GKE Gateway: <https://docs.cloud.google.com/architecture/exposing-service-mesh-apps-through-gke-ingress/deployment>
  - GKE Gateway policies: <https://docs.cloud.google.com/kubernetes-engine/docs/how-to/configure-gateway-resources>
  - GKE ambient networking: <https://docs.cloud.google.com/kubernetes-engine/docs/concepts/ambient-overview>
  - Cloud Service Mesh managed control plane: <https://docs.cloud.google.com/service-mesh/docs/supported-features-managed>
  - Linkerd release model: <https://linkerd.io/releases>
  - Argo CD 3.2→3.3 upgrade notes: <https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/3.2-3.3/>
  - Argo CD 3.5→3.6 upgrade notes: <https://argo-cd.readthedocs.io/en/stable/operator-manual/upgrading/3.5-3.6/>
  - VictoriaMetrics k8s stack chart: <https://docs.victoriametrics.com/helm/victoria-metrics-k8s-stack/>
  - vmbackupmanager (Enterprise): <https://docs.victoriametrics.com/victoriametrics/vmbackupmanager/>
  - VictoriaTraces roadmap: <https://docs.victoriametrics.com/victoriatraces/roadmap/>
  - OTel Collector batching migration: <https://opentelemetry.io/blog/2026/collector-batching-migration/>
  - Telemetry (OTLP) API: <https://docs.cloud.google.com/stackdriver/docs/reference/telemetry/overview>
  - Google-built Collector on GKE: <https://docs.cloud.google.com/stackdriver/docs/instrumentation/opentelemetry-collector-gke>
  - Managed OpenTelemetry for GKE: <https://docs.cloud.google.com/kubernetes-engine/docs/concepts/managed-otel-gke>
  - OBI: <https://opentelemetry.io/docs/zero-code/obi/> and <https://opentelemetry.io/docs/zero-code/obi/cilium-compatibility/>
  - Google Cloud Observability pricing: <https://cloud.google.com/products/observability/pricing>
  - Backup for GKE pricing changes: <https://cloud.google.com/products/backup-for-gke/pricing-changes>
