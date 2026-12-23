# Layer 1 — Foundation (Cloud Foundation Fabric FAST v61.0.0)

Run once, by an organization admin, as the `foundation` step of
[`bootstrap.sh`](../docs/runbooks/bootstrap.md). It creates the organization policies, folders and IAM, the
Terraform state buckets, the Shared VPC host with a GKE subnet per cluster, the public DNS zone of
`edge.domain`, a (service) project per cluster and the GitHub workload identity federation that CI uses for
layers 2 and 3.

**Skip this layer** if an organization and folder structure already exist and you only need a project:
use [`infra/envs/prod/1-project`](../infra/envs/prod/1-project) (standalone mode, design §4). Layers 2–4
only consume the project id, network, subnetwork and secondary range names.

## Layout

| Path | What it is |
| :- | :- |
| `fabric/` | Google's Cloud Foundation Fabric, a Git submodule at the release `.gitmodules` names. Do not edit: changes there cannot be committed here. `fast.sh` and `make` fetch it when needed; `scripts/fabric.sh` fetches, moves or checks it (CI runs `--check`). |
| `data/0-org-setup/` | FAST's **Classic** dataset, trimmed (see below). |
| `data/2-networking/` | One Shared VPC host for prod: VPC `prod-0`, a subnet `<key>-gke` per cluster with `pods`/`services` ranges, Cloud NAT in each cluster region, firewall rules for control-plane webhooks and Google load balancers; the DNS zone `platform-edge` of `edge.domain`, where CI writes each cluster's records. |
| `data/2-project-factory/` | Folder `GKE Platform/Production` and each cluster's project, `prod-gke-0` for the first (APIs, Shared VPC attachment and service-agent grants, CI roles). |
| `tfvars/<stage>.tfvars` | Points each stage at its dataset (paths relative to the stage folder). |

Every dataset file names its FAST schema in its first line (`yaml-language-server`), so editors validate
it as you type. `tests/test_foundation.py` validates every file against that schema. It also checks the
values the layers share: region, network plan and firewall ports, APIs, CI repository and state folder.

### Changes from the upstream Classic dataset

- `defaults.yaml` and the project names: values from [`config.toml`](../config.toml), marked `# config: <setting>`.
- `folders/{networking,security}/dev` removed: one environment. The `development` tag value is kept, so a dev
  environment needs only folders and data.
- `folders/networking/.config.yaml`: the project factory may also grant `roles/compute.securityAdmin` on host
  projects. Fabric grants it to the GKE service agent (`service_iam_grants: container.googleapis.com`) so that
  GKE, including the Gateway controller, can manage load balancer firewall rules in the Shared VPC.
- `projects/core/iac-0.yaml`:
  - the GitHub workload identity pool is enabled, limited to the repository owner;
  - two CI service accounts, `iac-gke-cicd-rw` and `iac-gke-cicd-ro`;
  - a `gke-platform/` managed folder in the stage-state bucket for the state of layers 2 and 3.
- `cicd.yaml`: one workflow entry for this repository. FAST binds `roles/iam.workloadIdentityUser` for the
  `plan` service account to the whole repository, and for the `apply` service account to `main` only.

Stages not used (design §6.1): 1-vpcsc and 2-security (enable them for VPC-SC or CMEK), 3-secops-dev.
`extras/0-cicd-github` is not used either: in FAST v61 it only creates and populates GitHub repositories,
while workload identity federation lives in 0-org-setup (`workload_identity_pools`, `cicd.yaml`).

## Before the first apply

1. Fill in [`config.toml`](../config.toml). `bootstrap.sh` writes its values, commits and pushes them, then
   runs `fast.sh all`.
2. Meet FAST's prerequisites
   ([`0-org-setup/README.md`](fabric/fast/stages/0-org-setup/README.md#prerequisites)):
   - an organization (Cloud Identity Free is enough), and the `gcp-organization-admins` group with the
     user who will run FAST as a member;
   - Billing Account Administrator for that group on the billing account. The dataset uses an account
     managed outside the organization, so whoever owns the account grants it there;
   - the organization roles for the first apply. As the Cloud Identity super admin, the only identity
     allowed to change organization IAM at this point, run
     `foundation/scripts/grant-bootstrap-roles.sh --account <super admin>` (add `--dry-run` to see the
     commands first). It reads the organization and group from `config.toml`, grants FAST's list
     except `roles/billing.admin` (only for billing accounts the organization owns), and checks the
     result. Then run FAST as a group member, not as the super admin. The first apply takes over the
     group's organization roles (`organization/.config.yaml` is authoritative per role): it moves
     Logging Admin and Organization Role Admin to the `iac-org-rw` service account, and removes the super
     admin's own Organization Administrator grant. The super admin can still manage group membership.
3. The first apply takes over the org policies Google presets on a new organization by itself (below). An
   organization that already has some of the dataset's custom roles or contacts needs the matching
   `*_imports` variables in `tfvars/0-org-setup.tfvars` for the first apply (see the 0-org-setup README).

## Order of operations

`foundation/scripts/fast.sh all` runs every step still needed, in order; `bootstrap.sh` runs it. Each step
can also run alone: `--help` describes them, and `--dry-run` prints what a step would change. Sign in
first, both times as the same member of `gcp-organization-admins` and not as the super admin (the only
manual commands):

```bash
gcloud auth login <you>@<domain>
gcloud auth application-default login     # Terraform uses these credentials
```

Every step checks this before it changes anything. gcloud and Terraform keep separate credentials, so a
leftover application-default login as another account would otherwise make Terraform act as someone else.
The account must also hold its organization roles through the group alone; an account with roles of its
own, like the super admin, would lose them halfway through stage 0's first apply.

Then, in order:

| Step | What it does |
| :- | :- |
| `foundation/scripts/fast.sh bootstrap-project` | Creates `<prefix>-fast-bootstrap` in the organization, links billing, enables the APIs FAST's first apply needs for quota, and points gcloud and ADC at it. |
| `foundation/scripts/fast.sh apply 0-org-setup` | First run: creates the IaC project, allows GitHub's identity provider on it, then applies the whole stage with your credentials and local state, billing quota to the temporary project (`USER_PROJECT_OVERRIDE`, `GOOGLE_BILLING_PROJECT`: the Google provider ignores the ADC quota project), links the provider file FAST wrote, points gcloud and ADC at `<prefix>-prod-iac-core-0`, moves the state to its bucket and applies again as `iac-org-rw`. Later runs apply from the bucket. |
| `foundation/scripts/fast.sh apply 2-networking` | Links the provider and stage-0 output files (as FAST's `fast-links.sh` suggests), then applies. |
| `foundation/scripts/fast.sh apply 2-project-factory` | Same, and requires the networking outputs: the cluster project attaches to its Shared VPC host. |
| `foundation/scripts/fast.sh cleanup` | Points gcloud and ADC at `<prefix>-prod-iac-core-0` and deletes the temporary project. `fast.sh all` does it right after stage 0, to free its place on the billing account. |

Each apply shows its plan and waits for confirmation. The script picks `terraform`, or `tofu` when
Terraform is not installed (`TF=tofu` forces it); FAST supports both.

Every step can be run again. An apply that reaches one of Google's per-minute limits (stage 0 creates more
service accounts than a project may in a minute) goes on by itself after a minute, with a new plan to confirm. If the first full apply fails to create the GitHub workload identity provider,
Google was not enforcing the project's exception yet; if the second fails to impersonate `iac-org-rw`, its IAM
grant has not propagated. Wait a few minutes and run the step again.

The organization's `iam.workloadIdentityPoolProviders` policy denies every identity provider, and FAST creates
the IaC project's exception for GitHub only after the provider that needs it. That passes only while a new
organization's policy is not enforced yet, never after `teardown.sh --all`, which keeps the policy. So the first
run applies twice before the state moves: first the IaC project alone (Terraform warns that the plan is
partial), then, once `adopt.py` has set the exception, the whole stage.

Google presets some org policies on a new organization, and `teardown.sh --all` leaves stage 0's
organization-level resources in place (tags, custom roles and constraints, essential contacts, org
policies): a deleted custom role keeps its id for weeks. A first apply would fail to create any of them with
`409 Conflict`. So before it, `fast.sh` plans the stage, and `scripts/adopt.py` lists which of the planned
creations the organization already has. It writes an import block for each into the stage
(`local-adopted-imports.tf`), which the apply imports instead, then deletes the file. That is
why `tfvars/0-org-setup.tfvars` sets none of FAST's `*_imports` variables: they would import the same
resources twice.

Every step first checks that no project id of `config.toml` was deleted: a deleted project keeps its id
for 30 days, and Google never gives it out again. After `teardown.sh --all`, set a new `projects.prefix`.

A machine that has not applied stage 0 itself (a new clone, another operator, a lost `~/fast-config`)
fetches FAST's outputs from `<prefix>-prod-iac-core-0-iac-outputs` before any step, and links stage 0 to its
bucket. Without them, an existing organization would look new. As a further guard, stage 0 refuses a first
apply while the IaC project exists and there is no local state.

`.gitmodules` has Git ignore the linked files and local state, which `fabric.sh --check` ignores too.

## Hand-off to layers 2 and 3

`configure.py` has already written the project ids and the state bucket into layers 2 and 3. The rest are
GitHub repository variables, which `foundation/scripts/setup-github.sh` sets:

| Value | Where it goes |
| :- | :- |
| Workload identity provider (`terraform output -json` in 0-org-setup, `workload_identity_providers`) | GitHub repository variable `GCP_WORKLOAD_IDENTITY_PROVIDER` |
| `iac-gke-cicd-rw@<prefix>-prod-iac-core-0.iam.gserviceaccount.com` | GitHub repository variable `GCP_APPLY_SERVICE_ACCOUNT` |
| `iac-gke-cicd-ro@<prefix>-prod-iac-core-0.iam.gserviceaccount.com` | GitHub repository variable `GCP_PLAN_SERVICE_ACCOUNT` |

`bootstrap.sh` carries on from there: the delegation of the DNS zone (`setup-dns.sh`), these variables and
each cluster's deploy key, then the deploy.

## Upgrades

FAST changes organization-level resources, so upgrades are deliberate and reviewed with the org admin. See
[docs/runbooks/upgrades.md](../docs/runbooks/upgrades.md#fast--fabric).
