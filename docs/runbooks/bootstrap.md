# Bootstrap: from an empty organization to a running platform, and back

Two scripts do the work:

- `foundation/scripts/bootstrap.sh` builds everything from `config.toml`, or brings it back in line after a
  change: the foundation, then every cluster `config.toml` lists. Every step finds out what is already done,
  so it can always run again.
- `foundation/scripts/teardown.sh` takes one cluster down and keeps the rest, so that `bootstrap.sh` can
  build it again. With `--all`, it deletes every project the platform made, until the organization has none.

The organization can hold several clusters side by side, each in its own project with its own subnet and
address: see [Clusters](#clusters).

This page says what must exist before them, what you set, what they do, and what you have afterwards.

| | A new organization | A rebuild of one cluster | A rebuild from an empty organization |
| :- | :- | :- | :- |
| Before | [Once per organization](#once-per-organization), then [`config.toml`](#configtoml) | Nothing | A new `projects.prefix` in `config.toml` |
| Run | `bootstrap.sh` | `teardown.sh <key>`, then `bootstrap.sh --cluster <key>` | `teardown.sh --all`, then `bootstrap.sh` |
| You confirm | The commit and the push, each foundation plan, the deletion of FAST's temporary project | The commit and the push, if `config.toml` changed | As for a new organization |
| You do meanwhile | Add the NS records `bootstrap.sh` prints at your registrar | Nothing | Replace the NS records at your registrar; turn the [billing export](#billing-export) on again |

## Who does what

| Identity | Example | Does |
| :- | :- | :- |
| Billing account owner | your Gmail account | Owns the billing account, outside the organization. Lets the admin group use it, and turns on the [billing export](#billing-export). Never gets roles inside the organization: its policy refuses accounts outside the domain. |
| Super admin | `gcp-superadmin@<domain>` | Manages users and groups in Cloud Identity, and runs `grant-bootstrap-roles.sh` once. Never runs FAST: the first apply would take its organization roles away halfway. |
| Operators | `you@<domain>`, members of `organization.admin_group` | Run `bootstrap.sh` and `teardown.sh`. |
| CI | `iac-gke-cicd-rw` and `iac-gke-cicd-ro` | Apply and plan layers 2 and 3 from GitHub, through workload identity federation. Nothing else writes them. |
| Argo CD | in the cluster | Applies layer 4 from `main`, continuously. |

## Once per organization

1. **A domain.** It serves two purposes:
   - the organization's identity: Cloud Identity verifies it, and users are `<name>@<domain>`;
   - the edge: `edge.domain` is a subdomain of it, for example `infra.<domain>`, that the platform serves
     from a Cloud DNS zone in the network project. Each cluster has a subdomain of it, its key in
     `config.toml`: `prod.infra.<domain>`, with Argo CD at `argocd.prod.infra.<domain>`. The registrar keeps
     the parent domain, and gets NS records for `edge.domain`, once for all the clusters. If the parent domain
     has CAA records, they must allow `pki.goog`; `setup-dns.sh` checks.
2. **An organization.** Sign up for Cloud Identity Free with the domain. Verify the domain with the TXT
   record Google gives, at your registrar. The first user you create is the super admin. Once the domain is
   verified, Google creates the organization. As the super admin, `gcloud organizations list` shows its
   `ID` and `DIRECTORY_CUSTOMER_ID`.
3. **Operators and their group.** As the super admin, at admin.google.com: create a user for each operator,
   and the group of `organization.admin_group` (for example `gcp-organization-admins@<domain>`), with the
   operators as members. Optionally, create a group per UI ([ui-sign-in.md](ui-sign-in.md)).
4. **Billing.** As the billing account owner, in the Console: Billing > Account management > Add principal.
   Add the admin group with the role Billing Account Administrator. `gcloud billing accounts list`, run as the
   owner, shows the account's `ACCOUNT_ID`. Google limits how many projects an account may link, by its history
   and without saying the number: the platform needs 4, and one per cluster. Projects deleted in the last 30 days
   seem to count too, so each `teardown.sh --all` and rebuild takes about 6 more. If the account is new, has other
   projects, or is for testing rebuilds, [ask for
   more](https://support.google.com/code/contact/billing_quota_increase) beforehand.
5. **Your copy of this repository** on GitHub: a repository made from it as a template, or a clone pushed to a new
   repository. Make it private: it holds your `config.toml`, with your organization's and billing account's ids. A
   fork of a public repository cannot be private. CI deploys from its `main`,
   and Argo CD reads that branch; the workload identity federation trusts only repositories of its owner. An
   operator who administers the repository runs `bootstrap.sh`. To have deploys wait for approval, add
   required reviewers to its `production` environment.
6. **The organization roles for the first apply.** As the super admin:
   `foundation/scripts/grant-bootstrap-roles.sh --account <super admin>` (add `--dry-run` to see the
   commands first). See [foundation/README.md](../../foundation/README.md#before-the-first-apply).
7. **Tools** on the operator's machine: `gcloud`, `gh`, `git`, Python 3.11 or later, `curl`, `dig`, and
   Terraform or OpenTofu 1.12.2 or later.
8. **Quota.** A new project's default quota can be smaller than the cluster at its largest. `bootstrap.sh`
   warns before the deploy, naming each cluster's metrics that are short. Ask for more in the Console, IAM &
   Admin > Quotas, in that cluster's project.

## config.toml

[`config.toml`](../../config.toml) holds every decision: organization, billing account, project names,
repository, region and zones, network ranges, domain, cluster size, toggles and who may open each UI. Each
setting's comment says where its value comes from. Settings marked permanent cannot change once the
resource exists. `bootstrap.sh` runs `foundation/scripts/configure.py`, which checks the values and writes
them into the files that use them.

Its top-level tables are the organization's settings, and the defaults of every cluster. Each cluster has a
`[clusters.<key>]` table, with what is its own (its project, `cluster.name` and network ranges) and any
default it changes, such as `location.region` or `cluster.max_nodes_per_zone`. `configure.py` refuses
clusters that share a project, a name or a network range.

## Running bootstrap.sh

Sign in as an operator, then run the script:

```bash
gcloud auth login <you>@<domain>
gcloud auth application-default login    # Terraform's credentials: sign in as the same account
gh auth login
foundation/scripts/bootstrap.sh
```

| Step | What it does | What you do |
| :- | :- | :- |
| `configure` | Checks that `main` is checked out and has what GitHub has, and that nothing else is pending where `configure.py` writes. Writes `config.toml`'s values, commits `config.toml` and those folders alone, and pushes to `main`: CI and Argo CD see only what GitHub has. | Confirm the commit and the push. |
| `foundation` | `fast.sh all`. It first checks that no project id of `config.toml` was deleted (Google never gives one out again). The first time, it creates the temporary project and applies stage 0 three times: the IaC project alone, then the whole stage, both locally, then again from its bucket as FAST's service account; before the first two, it adopts what the organization already has of stage 0 (org policies Google preset, and what an earlier foundation left). It then applies 2-networking (the network, each cluster's subnet, the DNS zone of `edge.domain`) and 2-project-factory (each cluster's project), having deleted the temporary project after stage 0. Before a stage creates a project, it checks that the billing account has room for one. Later, it applies the three stages, which then usually have nothing to change. On a machine new to the foundation, it first fetches FAST's outputs from their bucket. | Read and confirm each plan. On the first run, an error about the workload identity provider or impersonating `iac-org-rw` means IAM is still propagating: wait a few minutes and run the script again. |
| `dns` | Checks that the parent domain delegates `edge.domain` to the zone. | The first time: add the printed NS records at the parent domain's registrar. The script carries on meanwhile. |
| `github` | `setup-github.sh`: the repository variables CI needs, and one read-only deploy key per cluster for its Argo CD, whose private half goes to Secret Manager in the cluster's project. | Nothing. |
| `delegation` | Waits until the parent domain's name server returns the records. | Nothing, once the records are in. |
| `deploy` | Warns if a cluster's quota is short. Runs `terraform-deploy` on `main`, which applies layers 2 and 3 of every cluster, one job each, and follows it. | Approve the run on GitHub, if `production` has required reviewers. |
| `platform` | For each cluster: waits until every Argo CD application is Synced and Healthy, until its edge serves HTTPS with its certificate, and, with `access.ui = "iap"`, until the UIs send visitors to Google sign-in. | Nothing. |

It ends with each cluster's URLs and where each password is. After a failure, fix the cause and run it
again. To skip what you know is done, `--from <step>` starts at a step, for example `--from platform` to
keep waiting. `--cluster <key>` limits the deploy and platform steps to one cluster.

### Afterwards, changing settings

Edit `config.toml` and run `bootstrap.sh` again: it commits and pushes the change, and applies whatever it
touches. Changes under `gitops/platform` alone need only the push: Argo CD applies them within minutes.

## Clusters

Each `[clusters.<key>]` table of `config.toml` is a cluster. The key, 1 to 10 lowercase letters and digits,
names its files (`infra/envs/prod/clusters/<key>.tfvars`, `gitops/platform/values-<key>.yaml`, its project's
and subnet's in `foundation/data`, which `configure.py` writes from `templates/cluster/`), its Terraform
state (`gke-platform/<key>/` in the state bucket) and its address (`<key>.<edge.domain>`). The clusters
share the organization, the network and its NAT, the DNS zone, CI's identities and the repository.

### Adding a cluster

1. Add a table to `config.toml`, for example:

   ```toml
   [clusters.staging]
   project = "prod-gke-1"
   cluster.name = "gke-staging"
   network = { nodes = "10.11.0.0/24", pods = "10.20.64.0/18", services = "10.30.4.0/22", control_plane = "172.16.0.16/28" }
   ```

   Its ranges must not overlap any other cluster's; `configure.py` says which do. Any other cluster setting
   can follow, such as `location.region = "europe-west4"`: a new region gets its own Cloud NAT.
2. Run `foundation/scripts/bootstrap.sh`. The foundation creates the cluster's project and subnet,
   `setup-github.sh` its deploy key, and the deploy builds it; the other clusters have nothing to change.
   `--cluster staging` deploys and waits for it alone.

Nothing changes at the registrar: its addresses are under `edge.domain`.

### Removing a cluster

1. `foundation/scripts/teardown.sh <key>` ([below](#one-cluster)).
2. Delete its table from `config.toml`, and run `bootstrap.sh`. `configure.py` deletes the cluster's files,
   and the foundation deletes its project and subnet. `bootstrap.sh` refuses while the cluster still runs.

A deleted project keeps its id: to add the cluster back later, give its table another `project`.

## What you have afterwards

Four projects, and one more per cluster, each separating what different people may change:

| Project | Where | Holds | Kept apart because |
| :- | :- | :- | :- |
| `<prefix>-prod-iac-core-0` | Organization | Terraform state buckets (FAST stages, layers 2 and 3 of every cluster) and FAST's outputs bucket; FAST's and CI's service accounts; the GitHub workload identity pool | Whoever controls state and the deploying identities controls everything, so as few people as possible may touch it. Nothing else runs there. |
| `<prefix>-prod-audit-logs-0` | Organization | Log buckets fed by organization sinks: audit, IAM, VPC Service Controls | The audit trail outlives the projects it records, and people who run workloads cannot delete it. |
| `<prefix>-prod-billing-exp-0` | Organization | The BigQuery dataset `billing_export` | Cost data can be shared, with finance for example, without access to anything else. |
| `<prefix>-prod-net-spoke-0` | Networking/Production | The Shared VPC host: network `prod-0`, each cluster's subnet and ranges, Cloud NAT, firewall rules; the DNS zone `platform-edge` of `edge.domain` | The network belongs to its own admins. Projects that use it attach to it, and cannot change it. |
| `<prefix>-<project>`, for example `<prefix>-prod-gke-0` | Teams/GKE Platform/Production | A cluster, its edge (address, certificate, Cloud Armor, IAP), Artifact Registry caches, Backup for GKE, Secret Manager | The workload. `teardown.sh <key>` deletes and rebuilds a cluster without touching anything else. |

Around them:

- **Organization:** FAST's org policies, custom roles, custom constraints, essential contacts, log sinks,
  folders and tags.
- **GitHub:** the repository variables `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_PLAN_SERVICE_ACCOUNT`,
  `GCP_APPLY_SERVICE_ACCOUNT` and `GCP_APPLY_ON_MERGE`, and a deploy key per cluster, `argocd (<project>)`.
- **Secret Manager**, in each cluster's project:
  - `argocd-repo-credentials`, from `setup-github.sh`;
  - `platform-grafana-admin`, `platform-alertmanager` and `platform-edge-tls`, from layer 2.
- **Each cluster:** Argo CD, and from it every platform component `config.toml` turns on.

### Done when

- `bootstrap.sh` ended with "The platform is up.";
- for each cluster, at `https://argocd.<key>.<edge.domain>`, after Google sign-in, Argo CD accepts `admin`
  with the password `foundation/scripts/argocd-password.sh --cluster <key>` prints, and shows every
  application Synced and Healthy;
- at `https://grafana.<key>.<edge.domain>`, Grafana accepts `admin` with the password in Secret Manager,
  in the cluster's project (for example `example-prod-gke-0`), secret `platform-grafana-admin`;
- the billing export is on.

Then:

- set the alert receivers ([toggles.md](toggles.md#alert-receivers));
- add team namespaces ([gitops/apps/README.md](../../gitops/apps/README.md));
- move Kyverno and Cloud Armor from audit and preview to enforce, once their reports are clean.

## Billing export

Turn it on once per billing account. It sends Cloud Billing data to BigQuery:

- cost per project, service and SKU;
- with GKE cost allocation, which this cluster has on, cost per namespace and per label.

Only the detailed export has the GKE labels. Data starts when it is turned on, with no backfill, so turn it
on early. Google offers it only in the Console:

1. Sign in as the billing account owner, or a Billing Account Administrator.
2. Billing > choose the account > Billing export > BigQuery export.
3. Under **Detailed usage cost**, Edit settings:
   - project: `projects.billing_export_id` (for example `example-prod-billing-exp-0`);
   - dataset: `billing_export`.

   Save.

The first rows arrive within hours, in the table `gcp_billing_export_resource_v1_<billing account id>`,
with underscores for its hyphens.

## Teardown and rebuild

`teardown.sh` needs the same sign-ins as `bootstrap.sh` (application-default credentials excepted). If it
stops, it says why; run it again: each step skips what is gone already.

### One cluster

```bash
foundation/scripts/teardown.sh <key>                          # asks you to type the cluster's name
foundation/scripts/bootstrap.sh --cluster <key> --from deploy # the steps before have nothing to change
```

The key is optional while `config.toml` has one cluster. In order, `teardown.sh`:

1. stops Argo CD, so that nothing it manages comes back;
2. deletes the edge's Gateway, and waits until GKE has deleted the load balancer it built for it;
3. deletes the Services behind network endpoint groups, and waits until those groups are gone;
4. deletes the Backup for GKE backups: a backup plan cannot be deleted while it has backups;
5. runs the `terraform-destroy` workflow on `main`. It turns off the cluster's deletion protection, destroys
   layer 2 and forgets layer 3, whose resources lived in the cluster;
6. deletes the disks the cluster's volumes left: the platform's storage class keeps them, on purpose.

Steps 2 and 3 matter because GKE deletes what it built only while the cluster runs. Otherwise the load
balancer would keep the edge's address, certificate and Cloud Armor policy in use, and Terraform could not
delete them.

| Deleted | Kept |
| :- | :- |
| The cluster and its nodes | Every project, the network and the organization's settings |
| The edge: address, certificate, Cloud Armor policy, IAP grants, the cluster's DNS records | The DNS zone and its delegation: no registrar step next time |
| Artifact Registry caches, Backup for GKE and its backups | The other clusters |
| `platform-grafana-admin`, `platform-alertmanager` and `platform-edge-tls`, and the metrics volume | The GitHub variables, the cluster's deploy key and `argocd-repo-credentials` |
| | State buckets, audit logs, the billing export |

After a rebuild, the URLs and who may open them are the same. Argo CD's and Grafana's passwords are new, and
the metrics history and backups of the old cluster are gone.

### Everything: back to an empty organization

```bash
foundation/scripts/teardown.sh --all   # asks you to type the organization's domain
# in config.toml: a new projects.prefix, for example example2
foundation/scripts/bootstrap.sh
```

`teardown.sh --all` deletes every project of `config.toml`, and everything in them, without Terraform: the
projects hold its state. In order, it:

1. deletes the GitHub variables, the provider's first, so no deploy starts, and the clusters' deploy keys;
   gives the admin group back the two organization roles stage 0 moved to its service account
   (`roles/logging.admin`, `roles/iam.organizationRoleAdmin`), which the next first apply needs;
2. takes each cluster down: steps 1 to 3 above, then deletes it, so that GKE removes what it made;
3. detaches the clusters' projects from the shared network, then deletes the projects, the IaC project
   last. A project outside the organization is never deleted;
4. deletes the organization's log sinks into those projects, and FAST's folders, unless a folder holds
   something else;
5. deletes the foundation's files on this machine: FAST's outputs (`~/fast-config/gke-platform-bootstrap`),
   the files `fast.sh` links into the stages, and local Terraform state and plans;
6. checks that no active project remains in the organization, and lists any that does.

| Deleted | Kept |
| :- | :- |
| Every project of `config.toml`, FAST's temporary one included: clusters, network, DNS zone, state, CI identities | The organization's IAM policy and org policies |
| The audit logs and the billing export's data, with their projects | Custom roles and constraints, tags, essential contacts |
| The organization's log sinks into those projects, and FAST's folders | Projects and folders the platform did not make |
| The GitHub variables and deploy keys | The repository, and `config.toml` |

The next `bootstrap.sh` builds as in a new organization, with three differences:

- **A new `projects.prefix`,** one nobody else on Google Cloud would take. Deleted projects stay restorable for 30 days (`gcloud projects undelete`),
  and Google never gives their ids out again. `fast.sh` stops on an id that was deleted.
- **What the organization kept is adopted.** Stage 0's first apply imports the roles, constraints, tags,
  contacts and org policies that are already there, instead of failing to create them.
- **The registrar and the billing export again.** The new zone can have other name servers: replace the NS
  records of `edge.domain` with those the `dns` step prints. Point the [billing export](#billing-export) at the new
  billing export project.

## When something fails

| Symptom | Where to look |
| :- | :- |
| A foundation apply fails on IAM or the workload identity provider | Propagation: wait a few minutes, run again ([foundation/README.md](../../foundation/README.md#order-of-operations)) |
| A foundation apply says a project "already exists" | Another Google Cloud customer has that id; Google does not say so beforehand. In stage 0, set a more distinctive `projects.prefix`; later, only the name of that project (`projects.network`, or `project` in the cluster's table). Then `bootstrap.sh` again: it goes on from there, with the same temporary project |
| `fast.sh` says the billing account links as many projects as Google allows | This is not the limit on creating projects, which the Console shows. Projects deleted in the last 30 days seem to count, so unlinking others may not help. As the account's owner, [ask for more](https://support.google.com/code/contact/billing_quota_increase) (Google answers in about two business days). Then `bootstrap.sh` again |
| `fast.sh` says a project was deleted | A rebuild after `teardown.sh --all`: set a new `projects.prefix`. For a cluster's project alone, a new `project` in its table |
| `bootstrap.sh` refuses to drop a cluster that still runs | Put its table back, run `teardown.sh <key>`, then remove it |
| `teardown.sh --all` says projects remain | They are not the platform's: delete them by hand if they should go, then run it again |
| The delegation step keeps waiting | The NS records at the registrar: the host is the subdomain's first label, the values the four `ns-cloud-*` servers printed |
| The deploy workflow fails | The run's log, linked by the script; then `bootstrap.sh --from deploy` |
| Applications stay Progressing, or the edge never serves its certificate | `bootstrap.sh --from platform`; [edge.md](edge.md) for the edge |
| `teardown.sh` waits for the load balancer | The Gateway's events (`kubectl describe gateway edge -n istio-ingress`) |
