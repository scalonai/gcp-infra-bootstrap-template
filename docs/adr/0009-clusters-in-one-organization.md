# 0009 — Several clusters in one organization, and a teardown back to an empty one

**Status:** Accepted (2026-12-21). Changes the design's one cluster per environment folder (§4, §7.1).

## Context

The design builds one cluster per `infra/envs/<env>` folder, with its own `terraform.tfvars` and
`values-<env>.yaml`. Two needs came with the first rebuild:

- more than one GKE cluster side by side in the same organization;
- a test of the whole stack from the ground up: delete every project, then build them all again from an
  empty organization, repeatably.

A second cluster that is a copied folder drifts from the first, and every script, workflow and state prefix
would need to know about it. A teardown back to an empty organization runs into what Google keeps: a
deleted project's id is held for 30 days and never given out again, a deleted custom role's id is held for
weeks, and the organization's own settings (policies, tags, contacts) outlive every project.

## Decision

Clusters are tables of `config.toml`:

1. Each `[clusters.<key>]` table is a cluster. It names its project, `cluster.name` and network ranges, and
   may change any other cluster default. `configure.py` writes its files from `templates/cluster/`: the
   project (2-project-factory) and subnet (2-networking) in FAST's data, `infra/envs/prod/clusters/<key>.tfvars`
   and `gitops/platform/values-<key>.yaml`. It deletes the files of a table that is gone.
2. The clusters share the foundation: network and NAT (one per region in use), CI identities, state bucket
   (prefix `gke-platform/<key>/`), repository.
3. Each cluster has its own subdomain, `<key>.<edge.domain>`, in one public zone of `edge.domain` that FAST's
   2-networking creates in the network project. The registrar delegates `edge.domain` once; adding,
   rebuilding or removing a cluster never touches it.
4. The deploy workflow runs one job per cluster; a destroy and a deploy of the same cluster share a
   concurrency group. Each cluster's Argo CD reads the repository with its own deploy key.

`teardown.sh <key>` takes one cluster down. `teardown.sh --all` deletes every project of `config.toml` with
gcloud, not Terraform (the projects hold the state), then FAST's folders and the organization's log sinks
into those projects, and checks that no active project remains. It keeps the organization's IAM policy, org
policies, custom roles and constraints, tags and essential contacts. The next `fast.sh` checks that no
project id of `config.toml` was deleted, so a rebuild takes a new `projects.prefix`; its first stage-0 apply
adopts what the organization kept, through import blocks `scripts/adopt.py` writes from a plan.

## Consequences

- Adding a cluster is a table in `config.toml` and a run of `bootstrap.sh`. Ranges, projects and names are
  checked against every other cluster before anything is written.
- `values.yaml` holds what all clusters share; what differs per cluster (node and control-plane ranges)
  moved to `values-<key>.yaml`.
- A full rebuild needs a new prefix, new NS records at the registrar (the new zone can have other name
  servers) and the billing export again. The audit logs go with their project.
- Org-level resources are never deleted by the platform, so a rebuild does not wait for Google to release
  role ids; adoption is limited to the resource types stage 0 creates at the organization's level.
