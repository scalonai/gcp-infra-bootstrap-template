# 0003 — CI identity comes from FAST 0-org-setup

**Status:** Accepted (2026-12-20)

## Context

The design (§4, §6.1) expects `extras/0-cicd-github` to provision workload identity federation for GitHub
Actions. In FAST v61, that extra stage only creates and populates GitHub repositories. Workload identity
pools are defined in 0-org-setup's IaC project (`workload_identity_pools`). The CI service accounts and
their `roles/iam.workloadIdentityUser` bindings come from `cicd.yaml`.

## Decision

- In `foundation/data/0-org-setup`, enable the GitHub pool limited to the repository owner.
- Add two service accounts, `iac-gke-cicd-rw` (apply) and `iac-gke-cicd-ro` (plan), and a `cicd.yaml` entry
  for this repository. FAST binds the plan identity to the whole repository and the apply identity to `main`.
- In `foundation/data/2-project-factory`, grant them roles on the cluster project:
  - apply: `roles/owner`;
  - plan: viewer, security reviewer and Secret Manager accessor;
  - apply also gets `compute.networkUser` on the Shared VPC host.
- Keep the state of layers 2 and 3 in the stage-state bucket, under a `gke-platform/` managed folder those
  identities own.

`extras/0-cicd-github` is not used.

## Consequences

- No long-lived keys. Pull requests can plan but never apply, and applies run only from `main`, in the
  `production` GitHub environment.
- `roles/owner` is broad. Layer 2 manages IAM, the cluster, Artifact Registry, Secret Manager, Certificate
  Manager and DNS, and a narrower custom role would have to track all of them. Revisit once the resource set
  is stable.
- The read-only identity cannot refresh layer 3's Kubernetes secrets, so pull requests plan layer 2 only.
